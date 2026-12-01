#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Antigravity 自动长窗监测 + 冷窗防烧额守护钩子（PreInvocation + Stop）v1.1.0

功能特性：
1. PreInvocation（软警戒 + 冷窗预告 + 可选 cold_block 防暴击拦截）：
   - 上下文跨过软警戒线时，在回复末尾附带一行水位提示条（每涨 soft_repeat_step 最多提示一次）；
   - 检测到窗口闲置超时且体积已较胖时，记录本轮起跑点并在末尾展示「🧊 冷窗提醒」；
   - 当 idle_handoff.mode == "cold_block" 且达到必凉高危门槛时，在云端模型扣费前 0 Token 拦截，
     纯本地离线榨汁提取 ~10K 精华文档，并留出逃生阀（用户再发一次即自动放行）。
2. Stop（硬红线 + 冷窗复热趁热瘦身）：
   - 仅在单轮正常收口（NO_TOOL_CALL）且后台任务全空闲（fullyIdle != false）时生效；
   - 触发路径 A（长窗硬红线）：上下文跨过 hard 阈值 → 自动整理交接包并建同项目干净新窗、归档旧窗；
   - 触发路径 B（冷窗防烧额）：闲置超时 + 体积达标 + 本轮首步实测 Prompt Cache 确实跌穿（默认 Hit% < 30%）
     → 趁刚重新捂热的 99% 热缓存低成本自动交接开新窗；若缓存依然命中则静默放行、绝不误切；
   - 纯本地 0ms 首行识别并跳过子代理 / Swarm Worker，内置 4 重防死循环熔断，任何异常静默放行绝不阻塞主对话。
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import urllib.request

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import (  # noqa: E402
    PLUGIN_ROOT,
    classify_model_family,
    find_transcript_path,
    format_idle_duration,
    format_k,
    get_now_utc,
    is_transcript_subagent,
    load_config,
    load_state,
    log_line,
    parse_iso_timestamp,
    read_tail_planner_responses,
    save_state,
)


def format_python_cmd() -> str:
    """构造跨平台且锁定当前有效解释器的 Python 启动前缀。"""
    exe = sys.executable or ("python" if os.name == "nt" else "python3")
    if os.name == "nt":
        return f'"{exe}" -X utf8'
    return f'"{exe}"'


def detect_is_subagent(conv_id: str, state: dict, transcript_path: str = "") -> bool:
    """判断当前会话是否为子代理或 Swarm Worker（纯本地 0ms 首行优先）。"""
    if "is_subagent" in state:
        return bool(state["is_subagent"])

    local_res = is_transcript_subagent(transcript_path)
    if local_res is not None:
        state["is_subagent"] = local_res
        save_state(conv_id, state)
        return local_res

    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "")
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")
    if not (addr and csrf and conv_id):
        return False
    try:
        req = urllib.request.Request(
            f"http://{addr}/product.v1.ConversationService/GetConversation",
            data=json.dumps({"conversationId": conv_id}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": csrf,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        meta = data.get("metadata") or {}
        parent_id = meta.get("parentConversationId") or ""
        root_id = meta.get("rootConversationId") or ""
        is_sub = bool(parent_id) or (bool(root_id) and root_id != conv_id)
        state["is_subagent"] = is_sub
        save_state(conv_id, state)
        return is_sub
    except Exception as e:
        log_line(f"detect_is_subagent http fallback skipped: {e}")
        return False


def build_handoff_instruction(
    trigger_kind: str,
    ctx_tokens: int,
    model_label: str,
    hard_limit: int,
    payload: dict,
    conv_id: str,
    idle_info: dict | None = None,
) -> str:
    """组装 Stop 硬触发或冷窗复热触发的标准化交接指令。"""
    artifact_dir = (payload.get("artifactDirectoryPath") or "").strip()
    if artifact_dir:
        payload_hint = str(pathlib.Path(artifact_dir) / "scratch" / "handoff_payload.md")
    else:
        payload_hint = str(
            pathlib.Path.home() / ".gemini" / "antigravity" / "brain" / (conv_id or "current") / "scratch" / "handoff_payload.md"
        )
    script_path = str(PLUGIN_ROOT / "scripts" / "handoff_create.py")
    py_cmd = format_python_cmd()

    if trigger_kind == "idle_cache_miss" and idle_info:
        idle_text = format_idle_duration(float(idle_info.get("idle_minutes") or 0))
        hit_pct = float(idle_info.get("hit_rate") or 0.0) * 100.0
        uncached_k = format_k(int(idle_info.get("uncached_tokens") or ctx_tokens))
        header = (
            f"[AUTO-HANDOFF 冷窗防烧额已触发] 本窗口此前闲置{idle_text}，"
            f"本轮首步实测 Prompt Cache 失效（命中率 {hit_pct:.0f}%，未缓存输入约 {uncached_k}）。\n"
            f"本轮回答已重新捂热云端缓存，请趁热立即执行低成本无损交接并瘦身开新窗："
        )
        report_hint = (
            f"用 3~5 行简体中文向用户汇报「本窗因闲置{idle_text}导致缓存失效，已趁热自动完成瘦身交接并归档旧窗」"
            f"并醒目给出可点击的新窗口链接，随后立即结束回复。"
        )
    elif trigger_kind == "idle_timeout" and idle_info:
        idle_text = format_idle_duration(float(idle_info.get("idle_minutes") or 0))
        header = (
            f"[AUTO-HANDOFF 冷窗防烧额已触发] 本窗口此前闲置{idle_text}且上下文已达 {format_k(ctx_tokens)} tokens。\n"
            f"请趁本轮刚重新捂热缓存，立即执行低成本无损交接并瘦身开新窗："
        )
        report_hint = (
            f"用 3~5 行简体中文向用户汇报「本窗因闲置{idle_text}且上下文较长，已趁热自动完成瘦身交接并归档旧窗」"
            f"并醒目给出可点击的新窗口链接，随后立即结束回复。"
        )
    else:
        header = (
            f"[AUTO-HANDOFF 硬红线已触发] 当前对话上下文已达 {format_k(ctx_tokens)} tokens"
            f"（超过 {model_label} 硬切线 {format_k(hard_limit)}）。\n"
            f"请立即停止拓展新工作，按 `auto-handoff` 技能规范执行无损交接："
        )
        report_hint = (
            "用 3~5 行简体中文向用户汇报「已自动完成无损交接并归档旧窗」"
            "并醒目给出可点击的新窗口链接，随后立即结束回复。"
        )

    return (
        f"{header}\n"
        f"1. 将当前任务目标、已完成进展与实测基线、关键决策与偏好、涉及文件清单、绝对保护红线及下一步明确待办，"
        f"整理为高密度结构化 Markdown 写入 `{payload_hint}`；\n"
        f"2. 在终端运行：`{py_cmd} \"{script_path}\" --payload \"{payload_hint}\"` "
        f"（脚本会自动继承当前项目与模型创建干净新窗口、投喂交接包并归档旧窗口）；\n"
        f"3. 收到脚本返回的新窗口直达链接后，{report_hint}"
    )


def handle_hook(payload: dict) -> dict:
    """核心分发逻辑：处理 PreInvocation 与 Stop 两个钩子事件。"""
    cfg = load_config()
    if not cfg.get("enabled", True):
        return {}

    event = str(payload.get("hookEventName") or "")
    conv_id = str(payload.get("conversationId") or os.environ.get("ANTIGRAVITY_CONVERSATION_ID", ""))
    transcript_path = find_transcript_path(conv_id, str(payload.get("transcriptPath") or ""))

    records = read_tail_planner_responses(transcript_path)
    if not records:
        return {}

    latest = records[-1]
    ctx_tokens = int(latest["context_tokens"])
    detected_model = str(latest["model"] or "")
    step_idx = int(latest["step_index"])
    latest_ts = parse_iso_timestamp(str(latest.get("timestamp") or ""))

    model_str = detected_model or str(payload.get("modelName") or "")
    family, model_label = classify_model_family(model_str)
    thresholds = cfg.get("thresholds") or {}
    th = thresholds.get(family) or thresholds.get("default") or {"soft": 150000, "hard": 200000}
    soft_limit = int(th.get("soft", 150000))
    hard_limit = int(th.get("hard", 200000))
    mode = str(cfg.get("mode", "hybrid")).lower()

    idle_cfg = cfg.get("idle_handoff") or {}
    idle_enabled = bool(idle_cfg.get("enabled", True))
    idle_mode = str(idle_cfg.get("mode", "after_warmup")).lower()
    idle_min_map = idle_cfg.get("min_idle_minutes") or {}
    block_min_map = idle_cfg.get("cold_block_min_idle_minutes") or {}
    idle_tok_map = idle_cfg.get("min_tokens") or {}
    min_idle_minutes = float(idle_min_map.get(family, idle_min_map.get("default", 25)))
    cold_block_minutes = float(block_min_map.get(family, block_min_map.get("default", 45)))
    idle_min_tokens = int(idle_tok_map.get(family, idle_tok_map.get("default", 80000)))
    require_cache_miss = bool(idle_cfg.get("require_cache_miss", True))
    cache_hit_threshold = float(idle_cfg.get("cache_hit_threshold", 0.30))

    state = load_state(conv_id)
    if state.get("handoff_done"):
        return {}

    if cfg.get("skip_subagents", True) and detect_is_subagent(conv_id, state, transcript_path):
        return {}

    # ------------------------------------------------------------------
    # 1) PreInvocation：冷窗防暴击拦截（可选）/ 软水位提示 / 冷窗复聊探测
    # ------------------------------------------------------------------
    if event == "PreInvocation":
        now_utc = get_now_utc()
        idle_minutes = 0.0
        if latest_ts is not None:
            idle_minutes = max(0.0, (now_utc - latest_ts).total_seconds() / 60.0)

        # 1A) 可选极致省额模式 cold_block：达到必凉高危门槛时，在云端模型扣费前 0 Token 拦截并本地榨汁
        if (
            idle_enabled
            and idle_mode == "cold_block"
            and idle_minutes >= cold_block_minutes
            and ctx_tokens >= idle_min_tokens
            and int(state.get("cold_block_bypass_step") or -1) != step_idx
        ):
            rescue_file = ""
            dist_tokens = 0
            try:
                import cold_rescue  # noqa: E402

                dist = cold_rescue.distill_conversation(
                    conv_id=conv_id or "cold",
                    transcript_path=transcript_path,
                    pending_input=str(payload.get("lastUserInput") or ""),
                )
                rescue_file = str(dist.get("rescue_file") or "")
                dist_tokens = int(dist.get("approx_distilled_tokens") or 0)
            except Exception as e:
                log_line(f"cold_block distill skipped: {e}")

            state["cold_block_bypass_step"] = step_idx
            state["last_rescue_file"] = rescue_file
            save_state(conv_id, state)

            idle_text = format_idle_duration(idle_minutes)
            log_line(
                f"PreInvocation COLD_BLOCK conv={conv_id[:8]} ctx={ctx_tokens} idle_min={idle_minutes:.1f} rescue={rescue_file}"
            )
            block_msg = (
                f"🛡️ [AUTO-HANDOFF 冷窗防暴击拦截] 本窗已闲置{idle_text}，当前体积约 {format_k(ctx_tokens)} tokens"
                f"（此时直接继续极易触发全价冷启动扣费）。本次调用已在扣费前拦截（0 Token 消耗）"
                + (
                    f"，并已纯本地 0 Token 榨汁生成约 {format_k(dist_tokens)} 精华：`{rescue_file}`。"
                    if rescue_file
                    else "。"
                )
                + f"\n👉 省 90%+ 额度做法：切到任意新窗口对 AI 说「离线救援冷窗 {conv_id[:8]}」，即可只花约 30K 建新窗续接并自动归档本窗。"
                + "\n👉 如仍需强行在原窗继续：直接再发送一次消息即可自动放行（本轮答完后仍会趁热瘦身交接）。"
            )
            return {
                "injectSteps": [
                    {
                        "errorMessage": {
                            "userMessage": block_msg,
                        }
                    }
                ],
                "terminationBehavior": "terminate",
            }

        # 1B) 常规冷窗探测（after_warmup / remind_only / cold_block逃生阀放行后）
        idle_detected = (
            idle_enabled
            and idle_minutes >= min_idle_minutes
            and ctx_tokens >= idle_min_tokens
            and int(state.get("last_idle_checked_step") or -1) != step_idx
        )

        state_dirty = False
        if idle_detected:
            state["last_idle_checked_step"] = step_idx
            if idle_mode in ("after_warmup", "cold_block"):
                state["pending_idle_check"] = {
                    "since_step": step_idx,
                    "idle_minutes": round(idle_minutes, 1),
                    "prev_ctx_tokens": ctx_tokens,
                    "recorded_at": now_utc.isoformat(),
                }
            state_dirty = True

        # 1C) 常规长窗软警戒提示
        need_soft_notice = False
        if ctx_tokens >= soft_limit:
            last_soft = int(state.get("last_soft_tokens") or 0)
            repeat_step = int(cfg.get("soft_repeat_step") or 50000)
            if last_soft <= 0 or (ctx_tokens - last_soft) >= repeat_step:
                need_soft_notice = True
                state["last_soft_tokens"] = ctx_tokens
                state["last_model"] = model_str
                state_dirty = True

        if state_dirty:
            save_state(conv_id, state)

        if not need_soft_notice and not idle_detected:
            return {}

        idle_text = format_idle_duration(idle_minutes)
        if ctx_tokens >= hard_limit and mode in ("hybrid", "auto"):
            footer_line = (
                f"> 📏 上下文水位提醒：当前约 {format_k(ctx_tokens)} / {format_k(hard_limit)}"
                + (f"（已闲置{idle_text}）" if idle_detected else "")
                + "，本轮收口后将自动整理交接并开新窗"
            )
            sys_msg = (
                f"[AUTO-HANDOFF 水位提示] 当前窗口约 {format_k(ctx_tokens)} tokens"
                f"（已达 {model_label} 硬切线 {format_k(hard_limit)}）。"
                f"请先正常完成本轮核心回应，仅在回复最末尾另起一行附上：`{footer_line}`。"
            )
        elif idle_detected:
            if idle_mode in ("after_warmup", "cold_block"):
                if require_cache_miss:
                    footer_line = (
                        f"> 🧊 冷窗提醒：本窗已闲置{idle_text}（当前约 {format_k(ctx_tokens)} / {format_k(hard_limit)}），"
                        f"若本轮实测缓存已失效，答完后将趁热自动交接开新窗；若缓存仍命中则继续沿用"
                    )
                else:
                    footer_line = (
                        f"> 🧊 冷窗提醒：本窗已闲置{idle_text}（当前约 {format_k(ctx_tokens)} / {format_k(hard_limit)}），"
                        f"本轮答完后将趁热自动交接开新窗"
                    )
            else:
                footer_line = (
                    f"> 🧊 冷窗提醒：本窗已闲置{idle_text}（当前约 {format_k(ctx_tokens)} / {format_k(hard_limit)}），"
                    f"云端缓存大概率已过期，建议趁本轮刚捂热缓存说一句「交接开新窗」轻装继续"
                )
            sys_msg = (
                f"[AUTO-HANDOFF 冷窗提醒] 当前窗口已闲置{idle_text}且体积约 {format_k(ctx_tokens)} tokens。"
                f"请先正常回答用户的问题，不要打断主任务，仅在回复最末尾另起一行附上：`{footer_line}`。"
            )
        else:
            footer_line = (
                f"> 📏 上下文水位提醒：当前约 {format_k(ctx_tokens)} / {format_k(hard_limit)}，"
                f"可随时说「交接开新窗」轻装继续，或等达到硬切线后自动交接"
            )
            sys_msg = (
                f"[AUTO-HANDOFF 软警戒提醒] 当前窗口约 {format_k(ctx_tokens)} tokens"
                f"（{model_label} 软警 {format_k(soft_limit)} / 硬切 {format_k(hard_limit)}）。"
                f"请先正常回答用户的问题，不要打断主任务，仅在回复最末尾另起一行附上：`{footer_line}`。"
            )

        log_line(
            f"PreInvocation notice conv={conv_id[:8]} ctx={ctx_tokens} idle_min={idle_minutes:.1f} "
            f"soft={need_soft_notice} idle={idle_detected} model={model_str}"
        )
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": sys_msg,
                    }
                }
            ]
        }

    # ------------------------------------------------------------------
    # 2) Stop：硬红线自动交接 + 冷窗复热趁热瘦身交接
    # ------------------------------------------------------------------
    if event == "Stop":
        if payload.get("terminationReason") != "NO_TOOL_CALL":
            return {}
        if payload.get("fullyIdle") is False:
            return {}
        if payload.get("continuationActive"):
            return {}
        if state.get("handoff_triggered"):
            return {}

        trigger_kind = ""
        idle_detail: dict | None = None

        if mode in ("hybrid", "auto") and ctx_tokens >= hard_limit:
            trigger_kind = "hard_limit"
            state.pop("pending_idle_check", None)
        elif idle_enabled and idle_mode in ("after_warmup", "cold_block") and state.get("pending_idle_check"):
            pending = state.pop("pending_idle_check", None) or {}
            since_step = int(pending.get("since_step") or 0)
            turn_recs = [r for r in records if int(r["step_index"]) > since_step]
            first_rec = turn_recs[0] if turn_recs else latest
            tot_in = int(first_rec["total_in"])
            inp_tok = int(first_rec["input_tokens"])
            cr_tok = int(first_rec["cache_read_tokens"])
            hit_rate = (cr_tok / tot_in) if tot_in > 0 else 0.0

            if require_cache_miss:
                if tot_in > 0 and hit_rate < cache_hit_threshold and inp_tok >= idle_min_tokens:
                    trigger_kind = "idle_cache_miss"
                    idle_detail = {
                        "idle_minutes": pending.get("idle_minutes", 0),
                        "hit_rate": hit_rate,
                        "uncached_tokens": inp_tok,
                    }
                else:
                    log_line(
                        f"Stop idle_check PASSED (cache still warm) conv={conv_id[:8]} "
                        f"idle_min={pending.get('idle_minutes')} hit={hit_rate*100:.1f}% uncached={inp_tok}"
                    )
                    save_state(conv_id, state)
                    return {}
            else:
                if ctx_tokens >= idle_min_tokens:
                    trigger_kind = "idle_timeout"
                    idle_detail = {
                        "idle_minutes": pending.get("idle_minutes", 0),
                        "hit_rate": hit_rate,
                        "uncached_tokens": inp_tok,
                    }
                else:
                    save_state(conv_id, state)
                    return {}

        if not trigger_kind:
            return {}

        state["handoff_triggered"] = True
        state["trigger_kind"] = trigger_kind
        state["triggered_at"] = get_now_utc().isoformat()
        state["triggered_ctx_tokens"] = ctx_tokens
        state["triggered_step_idx"] = step_idx
        save_state(conv_id, state)

        log_line(
            f"Stop TRIGGER kind={trigger_kind} conv={conv_id[:8]} ctx={ctx_tokens} "
            f"hard={hard_limit} model={model_str}"
        )
        reason = build_handoff_instruction(
            trigger_kind=trigger_kind,
            ctx_tokens=ctx_tokens,
            model_label=model_label,
            hard_limit=hard_limit,
            payload=payload,
            conv_id=conv_id,
            idle_info=idle_detail,
        )
        return {"decision": "continue", "reason": reason}

    return {}


def main() -> None:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        result = handle_hook(payload)
        sys.stdout.write(json.dumps(result, ensure_ascii=False))
        sys.stdout.flush()
    except Exception as e:
        log_line(f"fatal unhandled error: {e}")
        sys.stdout.write("{}")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
