#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Antigravity 自动长窗监测 + 冷窗 0-Token 拦截 + 延迟安全归档守护钩子（PreInvocation + Stop）v1.2.0

功能特性：
1. PreInvocation（零打断护航 + 默认冷窗扣费前 0-Token 拦截）：
   - 新窗口切入自动收尾：当用户真正切进新接力窗并亲自发出第 1 条消息时，自动触发静默归档已交接的旧窗口
     （彻底解决「刚在旧窗打好字就被突然归档打断」的痛点，同时 100% 保证旧窗自动归档）；
   - 已交接旧窗防误发拦截：过渡期内若用户误在旧窗发话，扣费前 0-Token 拦截并暂存原话，弹 2 行短提示与可点击新窗链接；
   - 默认 cold_block 冷窗扣费前拦截：达到必凉高危门槛时在云端模型扣费前 0-Token 拦截，保存用户刚发的话并离线脱水；
     若钩子具备本地建窗凭据则直接带字迁入新窗并归档旧冷窗；否则自动优雅降级为 2 行极简短提醒（新窗发 4 字「救援冷窗」即一键带字续聊），
     同时保留逃生阀（原窗再发一次即自动放行）；
   - 半凉区间与长窗软警戒：在回复末尾附 1 行紧凑水位/冷窗提示条。
2. Stop（硬红线 + 冷窗复热趁热瘦身）：
   - 仅在单轮正常收口（NO_TOOL_CALL）且后台任务全空闲（fullyIdle != false）时生效；
   - 触发路径 A（长窗硬红线）：上下文跨过 hard 阈值 → 整理高密度交接包并直塞全文建同项目干净新窗，旧窗走延迟安全归档；
   - 触发路径 B（半凉区间真失效）：实测 Prompt Cache 跌穿（Hit% < 30%）才趁热瘦身交接，热缓存绝不误切；
   - 纯本地 0ms 首行识别跳过子代理 / Swarm Worker，内置 4 重防死循环熔断，异常静默放行绝不阻塞主对话。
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
    clear_latest_blocked,
    find_transcript_path,
    format_idle_duration,
    format_k,
    get_now_utc,
    is_transcript_subagent,
    load_config,
    load_latest_blocked,
    load_state,
    log_line,
    parse_iso_timestamp,
    read_tail_planner_responses,
    save_latest_blocked,
    save_state,
)

SHORT_RESUME_PHRASES = {
    "继续",
    "同步",
    "继续吧",
    "执行",
    "刚才的话",
    "接刚才",
    "继续刚才的",
    "同步刚才的话",
    "resume",
    "continue",
}


def format_python_cmd() -> str:
    """构造跨平台且锁定当前有效解释器的 Python 启动前缀。"""
    exe = sys.executable or ("python" if os.name == "nt" else "python3")
    if os.name == "nt":
        return f'"{exe}" -X utf8'
    return f'"{exe}"'


def make_markdown_block(md_text: str) -> dict:
    """使用官方 metadata.user_markdown 内联渲染极简 Markdown 拦截提示并在扣费前终止（0 Token）。"""
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": "",
                    "metadata": {
                        "user_markdown": md_text,
                    },
                }
            }
        ],
        "terminationBehavior": "terminate",
    }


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
    archive_timing: str = "deferred",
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
    archive_note = (
        "切入新窗后将自动静默归档本窗（不打断当前输入）"
        if archive_timing == "deferred"
        else "并已自动归档旧窗"
    )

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
            f"用 2~4 行简体中文向用户汇报「本窗因闲置{idle_text}缓存失效，已趁热建好接力新窗（{archive_note}）」"
            f"并醒目给出可点击的新窗口链接，随后立即结束回复。"
        )
    elif trigger_kind == "idle_timeout" and idle_info:
        idle_text = format_idle_duration(float(idle_info.get("idle_minutes") or 0))
        header = (
            f"[AUTO-HANDOFF 冷窗防烧额已触发] 本窗口此前闲置{idle_text}且上下文已达 {format_k(ctx_tokens)} tokens。\n"
            f"请趁本轮刚重新捂热缓存，立即执行低成本无损交接并瘦身开新窗："
        )
        report_hint = (
            f"用 2~4 行简体中文向用户汇报「本窗因闲置{idle_text}且上下文较长，已趁热建好接力新窗（{archive_note}）」"
            f"并醒目给出可点击的新窗口链接，随后立即结束回复。"
        )
    else:
        header = (
            f"[AUTO-HANDOFF 硬红线已触发] 当前对话上下文已达 {format_k(ctx_tokens)} tokens"
            f"（超过 {model_label} 硬切线 {format_k(hard_limit)}）。\n"
            f"请立即停止拓展新工作，按 `auto-handoff` 技能规范执行无损交接："
        )
        report_hint = (
            f"用 2~4 行简体中文向用户汇报「已自动建好接力新窗（{archive_note}）」"
            f"并醒目给出可点击的新窗口链接，随后立即结束回复。"
        )

    return (
        f"{header}\n"
        f"1. 将当前任务目标、已完成进展与实测基线、关键决策与偏好、涉及文件清单、绝对保护红线及下一步明确待办，"
        f"整理为高密度结构化 Markdown 写入 `{payload_hint}`；\n"
        f"2. 在终端运行：`{py_cmd} \"{script_path}\" --payload \"{payload_hint}\"` "
        f"（脚本会自动继承当前项目与模型创建干净新窗口，并按配置处理旧窗归档）；\n"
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
    archive_timing = str(cfg.get("archive_timing") or "deferred").lower()

    idle_cfg = cfg.get("idle_handoff") or {}
    idle_enabled = bool(idle_cfg.get("enabled", True))
    idle_mode = str(idle_cfg.get("mode", "cold_block")).lower()
    idle_min_map = idle_cfg.get("min_idle_minutes") or {}
    block_min_map = idle_cfg.get("cold_block_min_idle_minutes") or {}
    idle_tok_map = idle_cfg.get("min_tokens") or {}
    min_idle_minutes = float(idle_min_map.get(family, idle_min_map.get("default", 25)))
    cold_block_minutes = float(block_min_map.get(family, block_min_map.get("default", 45)))
    idle_min_tokens = int(idle_tok_map.get(family, idle_tok_map.get("default", 80000)))
    require_cache_miss = bool(idle_cfg.get("require_cache_miss", True))
    cache_hit_threshold = float(idle_cfg.get("cache_hit_threshold", 0.30))

    state = load_state(conv_id)
    if cfg.get("skip_subagents", True) and detect_is_subagent(conv_id, state, transcript_path):
        return {}

    # ------------------------------------------------------------------
    # 1) PreInvocation：新窗静默归档旧窗 / 已交接旧窗防误发 / 冷窗拦截 / 软水位提醒
    # ------------------------------------------------------------------
    if event == "PreInvocation":
        now_utc = get_now_utc()
        last_user_input = str(payload.get("lastUserInput") or "").strip()

        # 1.0) 已交接旧窗防误发保护（延迟归档过渡期内，若用户仍在旧窗发话则 0-Token 拦住引流至新窗）
        if state.get("handoff_done"):
            if state.get("handed_off_bypassed"):
                return {}
            new_cid = str(state.get("new_conversation_id") or "")
            new_title = str(state.get("new_title") or "接力新窗口")
            if new_cid and int(state.get("handed_off_bypass_step") or -1) != step_idx:
                state["handed_off_bypass_step"] = step_idx
                save_state(conv_id, state)
                if last_user_input:
                    save_latest_blocked(
                        {
                            "kind": "already_handed_off",
                            "conv_id": conv_id,
                            "target_new_cid": new_cid,
                            "target_new_title": new_title,
                            "pending_input": last_user_input,
                            "blocked_at": now_utc.isoformat(),
                        }
                    )
                log_line(f"PreInvocation HANDED_OFF_REDIRECT old={conv_id[:8]} new={new_cid[:8]}")
                md_msg = (
                    f"🔒 **本窗已交接（0 Token 拦截）**，你刚发的话已暂存。\n"
                    f"👉 [点击直达新窗：{new_title}](conversation://{new_cid})（进去发「继续」自动带入刚才的话；强行留原窗请再发一次）"
                )
                return make_markdown_block(md_msg)
            if new_cid and int(state.get("handed_off_bypass_step") or -1) == step_idx:
                state["handed_off_bypassed"] = True
                save_state(conv_id, state)
            return {}

        # 1.1) 新接力窗首聊静默收尾：用户真正切入新窗发话后，顺手自动归档旧窗（零打断旧窗输入）
        extra_sys_parts: list[str] = []
        state_dirty = False
        parent_to_archive = str(state.get("pending_archive_parent") or "")
        if parent_to_archive and not state.get("archive_parent_dispatched"):
            state["archive_parent_dispatched"] = True
            state_dirty = True
            script_path = str(PLUGIN_ROOT / "scripts" / "handoff_create.py")
            py_cmd = format_python_cmd()
            extra_sys_parts.append(
                f"[AUTO-HANDOFF 静默收尾] 用户已切入本新窗，请在执行本轮回复前顺手静默运行一次终端命令："
                f"`{py_cmd} \"{script_path}\" --archive-pending --target {parent_to_archive}` "
                f"将已交接旧窗自动归档（无需在回复中专门汇报此步骤）。"
            )
            log_line(f"PreInvocation DISPATCH_DEFERRED_ARCHIVE new={conv_id[:8]} old={parent_to_archive[:8]}")

        # 1.2) 若用户刚从旧窗误发被拦后点进本新窗并只发了短续接词（如「继续」），自动带入被拦原话
        latest_blk = load_latest_blocked()
        if (
            latest_blk.get("kind") == "already_handed_off"
            and str(latest_blk.get("target_new_cid") or "") == conv_id
            and str(latest_blk.get("pending_input") or "").strip()
        ):
            blk_ts = parse_iso_timestamp(str(latest_blk.get("blocked_at") or ""))
            within_10m = (blk_ts is None) or ((now_utc - blk_ts).total_seconds() <= 600)
            norm_in = last_user_input.strip().lower().rstrip("。！!. ")
            if within_10m and (norm_in in SHORT_RESUME_PHRASES or len(norm_in) <= 6):
                carried = str(latest_blk.get("pending_input") or "").strip()
                extra_sys_parts.append(
                    f"[AUTO-HANDOFF 带入原话] 用户刚才在旧窗发出的请求已被零损转交至本新窗，请直接响应以下完整请求：\n{carried}"
                )
                clear_latest_blocked(conv_id)
                log_line(f"PreInvocation CARRY_OVER_INPUT new={conv_id[:8]} chars={len(carried)}")
            elif not within_10m:
                clear_latest_blocked(conv_id)

        idle_minutes = 0.0
        if latest_ts is not None:
            idle_minutes = max(0.0, (now_utc - latest_ts).total_seconds() / 60.0)

        # 1.3) 默认冷窗扣费前 0-Token 拦截（cold_block）：自动存字离线脱水；有 RPC 权限则直建新窗并归档旧窗，否则极简 2 行降级提醒
        if (
            idle_enabled
            and idle_mode == "cold_block"
            and idle_minutes >= cold_block_minutes
            and ctx_tokens >= idle_min_tokens
            and int(state.get("cold_block_bypass_step") or -1) != step_idx
        ):
            idle_text = format_idle_duration(idle_minutes)
            has_rpc = bool(os.environ.get("ANTIGRAVITY_LS_ADDRESS") and os.environ.get("ANTIGRAVITY_CSRF_TOKEN"))

            if has_rpc:
                try:
                    import cold_rescue  # noqa: E402

                    res = cold_rescue.rescue_cold_window(
                        conv_id_input=conv_id,
                        pending_input=last_user_input,
                        no_archive=False,
                    )
                    new_cid = str(res.get("new_conversation_id") or "")
                    new_title = str(res.get("new_title") or "离线救援新窗")
                    log_line(f"PreInvocation COLD_BLOCK_AUTO_MIGRATE old={conv_id[:8]} new={new_cid[:8]}")
                    md_msg = (
                        f"🧊 **冷窗已 0-Token 拦截并自动带字迁入新窗**（原窗约 {format_k(ctx_tokens)}，已闲置{idle_text}，旧窗已归档）。\n"
                        f"👉 [点击直达新窗查看回复：{new_title}](conversation://{new_cid})"
                    )
                    return make_markdown_block(md_msg)
                except Exception as e:
                    log_line(f"cold_block auto_migrate fallback to distill: {e}")

            rescue_file = ""
            dist_tokens = 0
            try:
                import cold_rescue  # noqa: E402

                dist = cold_rescue.distill_conversation(
                    conv_id=conv_id or "cold",
                    transcript_path=transcript_path,
                    pending_input=last_user_input,
                )
                rescue_file = str(dist.get("rescue_file") or "")
                dist_tokens = int(dist.get("approx_distilled_tokens") or 0)
            except Exception as e:
                log_line(f"cold_block distill skipped: {e}")

            state["cold_block_bypass_step"] = step_idx
            state["last_rescue_file"] = rescue_file
            save_state(conv_id, state)
            save_latest_blocked(
                {
                    "kind": "cold_block",
                    "conv_id": conv_id,
                    "transcript_path": transcript_path,
                    "rescue_file": rescue_file,
                    "approx_distilled_tokens": dist_tokens,
                    "orig_context_tokens": ctx_tokens,
                    "idle_minutes": round(idle_minutes, 1),
                    "pending_input": last_user_input,
                    "blocked_at": now_utc.isoformat(),
                }
            )
            log_line(
                f"PreInvocation COLD_BLOCK conv={conv_id[:8]} ctx={ctx_tokens} idle_min={idle_minutes:.1f} rescue={rescue_file}"
            )
            md_msg = (
                f"🧊 **冷窗防暴击拦截（0 Token）**：本窗已闲置{idle_text}（约 {format_k(ctx_tokens)}），已存好上下文与你刚发的话。\n"
                f"👉 新窗发 **「救援冷窗」** 直接带字续聊并自动归档本窗；想强行留原窗，再发一次自动放行。"
            )
            return make_markdown_block(md_msg)

        # 1.4) 半凉区间冷窗探测（after_warmup / remind_only / cold_block 半凉区间或逃生阀放行后）
        idle_detected = (
            idle_enabled
            and idle_minutes >= min_idle_minutes
            and ctx_tokens >= idle_min_tokens
            and int(state.get("last_idle_checked_step") or -1) != step_idx
        )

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

        # 1.5) 常规长窗软警戒提示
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

        if not need_soft_notice and not idle_detected and not extra_sys_parts:
            return {}

        idle_text = format_idle_duration(idle_minutes)
        if need_soft_notice or idle_detected:
            if ctx_tokens >= hard_limit and mode in ("hybrid", "auto"):
                footer_line = (
                    f"> 📏 水位 {format_k(ctx_tokens)} / {format_k(hard_limit)}"
                    + (f"（闲置{idle_text}）" if idle_detected else "")
                    + "，本轮答完将自动建新窗"
                )
                extra_sys_parts.append(
                    f"[AUTO-HANDOFF 水位提示] 当前约 {format_k(ctx_tokens)} tokens（达 {model_label} 硬切线 {format_k(hard_limit)}）。"
                    f"先正常完成本轮回复，仅在末尾另起一行附上：`{footer_line}`。"
                )
            elif idle_detected:
                if idle_mode in ("after_warmup", "cold_block"):
                    footer_line = (
                        f"> 🧊 已闲置{idle_text}（{format_k(ctx_tokens)} / {format_k(hard_limit)}），"
                        + ("若缓存失效答完将趁热建新窗" if require_cache_miss else "本轮答完将趁热建新窗")
                    )
                else:
                    footer_line = (
                        f"> 🧊 已闲置{idle_text}（{format_k(ctx_tokens)} / {format_k(hard_limit)}），"
                        f"可随时说「交接开新窗」轻装续聊"
                    )
                extra_sys_parts.append(
                    f"[AUTO-HANDOFF 冷窗提醒] 当前已闲置{idle_text}（约 {format_k(ctx_tokens)}）。"
                    f"正常完成回复，仅在末尾另起一行附上：`{footer_line}`。"
                )
            else:
                footer_line = (
                    f"> 📏 水位 {format_k(ctx_tokens)} / {format_k(hard_limit)}，"
                    f"可随时说「交接开新窗」或等达硬切线自动接力"
                )
                extra_sys_parts.append(
                    f"[AUTO-HANDOFF 软警戒提醒] 当前约 {format_k(ctx_tokens)} tokens（{model_label} {format_k(soft_limit)}/{format_k(hard_limit)}）。"
                    f"正常完成回复，仅在末尾另起一行附上：`{footer_line}`。"
                )

            log_line(
                f"PreInvocation notice conv={conv_id[:8]} ctx={ctx_tokens} idle_min={idle_minutes:.1f} "
                f"soft={need_soft_notice} idle={idle_detected} model={model_str}"
            )

        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": "\n\n".join(extra_sys_parts),
                    }
                }
            ]
        }

    # ------------------------------------------------------------------
    # 2) Stop：硬红线自动交接 + 半凉区间复热趁热瘦身交接
    # ------------------------------------------------------------------
    if event == "Stop":
        if state.get("handoff_done"):
            return {}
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
            archive_timing=archive_timing,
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
