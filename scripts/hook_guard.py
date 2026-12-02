#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Antigravity 自动长窗监测 + 冷窗 0-Token 拦截 + 延迟安全归档 + 🧊 侧边栏打标守护钩子（PreInvocation + Stop）v1.2.5

功能特性：
1. PreInvocation（零打断护航 + 官方标准 0-Token 扣费前拦截）：
   - 新窗口切入自动收尾：当用户真正切进新接力窗并亲自发出第 1 条消息时，自动触发静默归档已交接的旧窗口
     （彻底解决「刚在旧窗打好字就被突然归档打断」的痛点，同时 100% 保证旧窗自动归档）；
   - 已交接旧窗防误发拦截：精确比对最后一条真实 USER_INPUT 步号（绝不误拦交接汇报尾步），
     仅当用户交接后再次在旧窗发话时 0-Token 秒拦并暂存原话；
   - 默认 cold_block 冷窗扣费前 0-Token 拦截：使用官方标准 errorMessage + terminate 协议（零 protojson 兼容风险），
     秒拦必凉高危冷窗并存好用户刚发的话，仅弹 2 行极简短提醒（新窗发 4 字「救援冷窗」一键带字续聊并归档旧窗），
     同时保留逃生阀（原窗再发一次自动放行）；
   - 自动 🧊 侧边栏冷窗打标派发：定期检测新变冷的高危旧窗，顺手在活跃窗静默触发 `cold_rescue.py tag` 给冷窗标题加 `🧊 ` 前缀；
   - 半凉区间与长窗软警戒：在回复末尾附 1 行紧凑提示条（正在执行交接时自动静默不重复打条）。
2. Stop（硬红线 + 半凉区间缓存失效趁热瘦身）：
   - 仅在单轮正常收口（NO_TOOL_CALL）且后台任务全空闲（fullyIdle != false）时生效；
   - 4 重防死循环熔断，纯本地 0ms 首行跳过子代理 / Swarm Worker，纯 UTF-8 字节流读写防编码异常。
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
    call_local_rpc,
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
    load_tag_sync_meta,
    log_line,
    parse_iso_timestamp,
    read_latest_user_input_step,
    read_tail_planner_responses,
    save_latest_blocked,
    save_state,
    save_tag_sync_meta,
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

# 逃生阀最小冷却秒数：防止客户端重启或 SDK 同秒连续重试击穿 0-Token 拦截
BYPASS_COOLDOWN_SECONDS = 5.0


def format_python_cmd() -> str:
    """构造跨平台且锁定当前有效解释器的 Python 启动前缀。"""
    exe = sys.executable or ("python" if os.name == "nt" else "python3")
    if os.name == "nt":
        return f'"{exe}" -X utf8'
    return f'"{exe}"'


def make_block_response(msg: str) -> dict:
    """使用官方标准 errorMessage + terminationBehavior=terminate 在模型扣费前 0-Token 秒拦。"""
    return {
        "injectSteps": [
            {
                "errorMessage": {
                    "userMessage": msg,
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
        data = call_local_rpc(addr, csrf, "GetConversation", {"conversationId": conv_id}, timeout=1.5)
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


def maybe_build_tag_sync_instruction(conv_id: str, idle_cfg: dict, now_utc) -> str:
    """检查是否到了定期同步冷窗 🧊 标题前缀的时机（本地 0ms 快速判定，仅在有新冷窗时派发）。"""
    if not idle_cfg.get("tag_cold_titles", True):
        return ""
    interval_min = float(idle_cfg.get("tag_sync_interval_minutes") or 30)
    meta = load_tag_sync_meta()
    last_ts = parse_iso_timestamp(str(meta.get("last_dispatched_at") or meta.get("last_synced_at") or ""))
    if last_ts is not None and (now_utc - last_ts).total_seconds() < interval_min * 60.0:
        return ""

    try:
        import cold_rescue  # noqa: E402

        scan = cold_rescue.scan_cold_windows(limit=20, include_all_idle=False, rpc_timeout=1.5)
        high_ids = [
            str(w["conversation_id"])
            for w in (scan.get("cold_windows") or [])
            if w.get("risk") == "HIGH" and str(w.get("conversation_id") or "") != conv_id
        ]
    except Exception as e:
        log_line(f"tag_sync local scan skipped: {e}")
        return ""

    already = set(meta.get("tagged_ids") or [])
    new_high = [cid for cid in high_ids if cid not in already]
    if not new_high:
        # 没有新增未贴标冷窗，刷新探测时间戳避免每步重复扫盘
        meta["last_dispatched_at"] = now_utc.isoformat()
        save_tag_sync_meta(meta)
        return ""

    meta["last_dispatched_at"] = now_utc.isoformat()
    save_tag_sync_meta(meta)
    script_path = str(PLUGIN_ROOT / "scripts" / "cold_rescue.py")
    py_cmd = format_python_cmd()
    log_line(f"PreInvocation DISPATCH_COLD_TAG_SYNC new_high={len(new_high)} via={conv_id[:8]}")
    return (
        f"[AUTO-HANDOFF 静默冷窗打标] 检测到 {len(new_high)} 个新变冷的高危旧窗尚未加 `🧊 ` 标题前缀，"
        f"请顺手静默运行一次终端命令：`{py_cmd} \"{script_path}\" tag` 为它们补标（耗时 <0.5 秒，无需向用户专门汇报）。"
    )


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
        "切入新窗后将自动静默归档本窗，不打断当前输入"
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
    # 1) PreInvocation：已交接旧窗保护 / 新窗静默收尾 / 冷窗 0-Token 秒拦 / 软提醒
    # ------------------------------------------------------------------
    if event == "PreInvocation":
        now_utc = get_now_utc()
        last_user_input = str(payload.get("lastUserInput") or "").strip()

        # 1.0) 已交接旧窗防误发保护（仅在交接后出现更新的真实 USER_INPUT 时才拦，绝不误拦汇报尾步）
        if state.get("handoff_done"):
            if state.get("handed_off_bypassed"):
                return {}
            raw_handoff_step = state.get("handoff_last_user_step")
            handoff_user_step = int(raw_handoff_step) if raw_handoff_step is not None else -1
            latest_user_step = read_latest_user_input_step(transcript_path)
            if handoff_user_step >= 0 and latest_user_step >= 0 and latest_user_step <= handoff_user_step:
                return {}

            new_cid = str(state.get("new_conversation_id") or "")
            new_title = str(state.get("new_title") or "接力新窗口")
            if new_cid:
                prev_ho_step = int(state.get("handed_off_bypass_step") or -1)
                prev_ho_ts = parse_iso_timestamp(str(state.get("handed_off_blocked_at") or ""))
                ho_cooldown_ok = (
                    prev_ho_ts is None
                    or (now_utc - prev_ho_ts).total_seconds() >= BYPASS_COOLDOWN_SECONDS
                )
                if prev_ho_step != step_idx or not ho_cooldown_ok:
                    if prev_ho_step != step_idx:
                        state["handed_off_bypass_step"] = step_idx
                        state["handed_off_blocked_at"] = now_utc.isoformat()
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
                    else:
                        log_line(f"PreInvocation HANDED_OFF_REDIRECT_COOLDOWN old={conv_id[:8]} new={new_cid[:8]}")
                    msg = (
                        f"🔒 本窗已交接至「{new_title}」（0 Token 拦截，刚发的话已暂存）。\n"
                        f"👉 请切到新窗发「继续」自动带入刚才的话；如确需强行留原窗，再发一次放行。"
                    )
                    return make_block_response(msg)
                state["handed_off_bypassed"] = True
                save_state(conv_id, state)
                clear_latest_blocked(conv_id)
            return {}

        # 若本窗正在执行 Stop 触发的交接写包/建窗流程，不再弹出冷窗拦截或多余水位条
        if state.get("handoff_triggered"):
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
                f"[AUTO-HANDOFF 静默收尾] 用户已切入本新窗，请顺手静默运行一次终端命令："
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

        # 1.3) 默认冷窗扣费前 0-Token 拦截（cold_block）：秒拦 + 存字脱水 + 极简 2 行提醒
        # v1.2.4 防击穿加固：
        #   - 若最后一条真实 USER_INPUT 步号 <= 最新 PLANNER_RESPONSE 步号，说明本次由系统重启/Cron/后台任务唤醒，
        #     绝不把陈年旧话当成刚发的话存入 latest_blocked.json，也绝不允许系统自动重试击穿逃生阀；
        #   - 即便由用户触发，距首次拦截不足 BYPASS_COOLDOWN_SECONDS 秒的同秒连发也绝不放行。
        if (
            idle_enabled
            and idle_mode == "cold_block"
            and idle_minutes >= cold_block_minutes
            and ctx_tokens >= idle_min_tokens
        ):
            latest_user_step = read_latest_user_input_step(transcript_path)
            is_system_wakeup = latest_user_step >= 0 and latest_user_step <= step_idx
            prev_bypass_step = int(state.get("cold_block_bypass_step") or -1)
            prev_blocked_ts = parse_iso_timestamp(str(state.get("cold_block_blocked_at") or ""))
            cooldown_elapsed = (
                prev_blocked_ts is None
                or (now_utc - prev_blocked_ts).total_seconds() >= BYPASS_COOLDOWN_SECONDS
            )
            allow_cold_bypass = (
                prev_bypass_step == step_idx
                and cooldown_elapsed
                and not is_system_wakeup
            )

            if allow_cold_bypass:
                clear_latest_blocked(conv_id)
                log_line(
                    f"PreInvocation COLD_BLOCK_BYPASS conv={conv_id[:8]} step={step_idx} user_step={latest_user_step}"
                )
            else:
                idle_text = format_idle_duration(idle_minutes)
                effective_pending_input = "" if is_system_wakeup else last_user_input
                is_repeat_block = prev_bypass_step == step_idx
                has_rpc = bool(os.environ.get("ANTIGRAVITY_LS_ADDRESS") and os.environ.get("ANTIGRAVITY_CSRF_TOKEN"))

                if has_rpc and not is_repeat_block:
                    try:
                        import cold_rescue  # noqa: E402

                        res = cold_rescue.rescue_cold_window(
                            conv_id_input=conv_id,
                            pending_input=effective_pending_input,
                            no_archive=False,
                        )
                        new_cid = str(res.get("new_conversation_id") or "")
                        new_title = str(res.get("new_title") or "离线救援新窗")
                        log_line(f"PreInvocation COLD_BLOCK_AUTO_MIGRATE old={conv_id[:8]} new={new_cid[:8]}")
                        msg = (
                            f"🧊 冷窗已 0-Token 拦截并自动带字迁入新窗「{new_title}」（原窗约 {format_k(ctx_tokens)}，已闲置{idle_text}，旧窗已归档）。\n"
                            f"👉 请在侧边栏直接点进新窗查看回复。"
                        )
                        return make_block_response(msg)
                    except Exception as e:
                        log_line(f"cold_block auto_migrate fallback to distill: {e}")

                # 首次拦截才落盘脱水与刷新时间戳；同秒/系统重复挡回直接复用上次脱水结果，不重置冷却计时
                if not is_repeat_block:
                    rescue_file = ""
                    dist_tokens = 0
                    try:
                        import cold_rescue  # noqa: E402

                        dist = cold_rescue.distill_conversation(
                            conv_id=conv_id or "cold",
                            transcript_path=transcript_path,
                            pending_input=effective_pending_input,
                        )
                        rescue_file = str(dist.get("rescue_file") or "")
                        dist_tokens = int(dist.get("approx_distilled_tokens") or 0)
                    except Exception as e:
                        log_line(f"cold_block distill skipped: {e}")

                    state["cold_block_bypass_step"] = step_idx
                    state["cold_block_blocked_at"] = now_utc.isoformat()
                    state["cold_block_user_step"] = latest_user_step
                    state["cold_block_is_system"] = is_system_wakeup
                    state["last_rescue_file"] = rescue_file
                    save_state(conv_id, state)
                    save_latest_blocked(
                        {
                            "kind": "cold_block",
                            "trigger_source": "system_wakeup" if is_system_wakeup else "user_input",
                            "conv_id": conv_id,
                            "transcript_path": transcript_path,
                            "rescue_file": rescue_file,
                            "approx_distilled_tokens": dist_tokens,
                            "orig_context_tokens": ctx_tokens,
                            "idle_minutes": round(idle_minutes, 1),
                            "pending_input": effective_pending_input,
                            "blocked_at": now_utc.isoformat(),
                        }
                    )
                    log_line(
                        f"PreInvocation COLD_BLOCK conv={conv_id[:8]} src={'sys' if is_system_wakeup else 'user'} "
                        f"ctx={ctx_tokens} idle_min={idle_minutes:.1f} rescue={rescue_file}"
                    )
                else:
                    log_line(
                        f"PreInvocation COLD_BLOCK_REPEAT conv={conv_id[:8]} src={'sys' if is_system_wakeup else 'user'} "
                        f"ctx={ctx_tokens} idle_min={idle_minutes:.1f} cooldown_ok={cooldown_elapsed}"
                    )

                if is_system_wakeup:
                    msg = (
                        f"🧊 冷窗拦截（0 Token）：系统/后台唤醒触发了闲置{idle_text}的大窗（约 {format_k(ctx_tokens)}），已拦住防自动空烧额度。\n"
                        f"👉 新窗发「救援冷窗」无损接续并自动归档本窗；如确需留原窗执行，请手动发一句话放行。"
                    )
                else:
                    msg = (
                        f"🧊 冷窗拦截（0 Token）：本窗已闲置{idle_text}（约 {format_k(ctx_tokens)}），已存好上下文与你刚发的话。\n"
                        f"👉 新窗发「救援冷窗」直接带字续聊并自动归档本窗；想强行留原窗，再发一次自动放行。"
                    )
                return make_block_response(msg)

        # 1.4) 定期顺手给其他新变凉的高危旧窗派发 🧊 标题前缀静默打标（仅当本窗未同时派发归档时）
        if not parent_to_archive and idle_enabled:
            tag_inst = maybe_build_tag_sync_instruction(conv_id, idle_cfg, now_utc)
            if tag_inst:
                extra_sys_parts.append(tag_inst)

        # 1.5) 半凉区间冷窗探测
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

        # 1.6) 常规长窗软警戒提示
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
        raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
        payload = json.loads(raw) if raw.strip() else {}
        result = handle_hook(payload)
        out_bytes = json.dumps(result, ensure_ascii=False).encode("utf-8")
        sys.stdout.buffer.write(out_bytes)
        sys.stdout.buffer.flush()
    except Exception as e:
        log_line(f"fatal unhandled error: {e}")
        sys.stdout.buffer.write(b"{}")
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
