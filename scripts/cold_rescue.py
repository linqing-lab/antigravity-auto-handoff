#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Auto-Handoff 冷窗雷达与纯本地 0 Token 离线榨汁救援引擎（scripts/cold_rescue.py）v1.2.0

核心能力：
1. scan（冷窗雷达，0 Token）：
   扫描本机全部未归档的长窗口，实时识别哪些窗口已闲置变冷、直接点入将触发全价冷启动暴击；
2. distill（0 Token 离线榨汁）：
   直接从旧窗 transcript.jsonl 剥离 90%+ 工具输出/思考链噪音，纯本地无损提取
   「用户核心诉求时间线 + 改动文件清单 + 最近 4 轮完整进展 + 待处理新请求」，
   将 250K~400K 胖冷窗压减为 ~8K~15K 精华文档并落盘至 rescues/；
3. rescue（一键离线搬家，支持 --latest 免输 ID 自动带走被拦原话）：
   先 0 Token 榨汁，再调用官方本地 ConversationService 继承原项目/分组/模型创建干净新窗口，
   直塞精华与用户刚打好的原话立即开干，并自动归档旧冷窗（单次最高可省 90%~95% 冷启动额度）；
4. latest（查看最近一次冷窗拦截记录，0 Token）。
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import re
import sys
import urllib.error
import urllib.request
from typing import Any

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import (  # noqa: E402
    classify_model_family,
    clear_latest_blocked,
    find_transcript_path,
    format_idle_duration,
    format_k,
    get_brain_roots,
    get_now_utc,
    get_rescue_dir,
    is_transcript_subagent,
    load_config,
    load_latest_blocked,
    load_pending_archives,
    load_state,
    load_tag_sync_meta,
    parse_iso_timestamp,
    read_tail_planner_responses,
    remove_pending_archive,
    save_state,
    save_tag_sync_meta,
    strip_cold_prefix,
)
from handoff_create import archive_conversation, build_next_title, call_rpc  # noqa: E402


def list_active_conversations_via_rpc(timeout: float = 5.0) -> dict[str, dict[str, Any]]:
    """若处于 Antigravity Agent 终端环境，拉取未归档主会话元数据（标题/项目/分组）。"""
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "")
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")
    if not (addr and csrf):
        return {}
    result: dict[str, dict[str, Any]] = {}
    page_token = ""
    for _ in range(5):
        body: dict[str, Any] = {"pageSize": 100, "includeArchived": False}
        if page_token:
            body["pageToken"] = page_token
        try:
            resp = call_rpc(addr, csrf, "ListConversations", body, timeout=timeout)
        except Exception:
            break
        for conv in resp.get("conversations") or []:
            cid = str(conv.get("id") or "")
            if cid:
                result[cid] = conv
        page_token = str(resp.get("nextPageToken") or "")
        if not page_token:
            break
    return result


def scan_cold_windows(limit: int = 20, include_all_idle: bool = False, rpc_timeout: float = 5.0) -> dict[str, Any]:
    """
    0 Token 扫描本机所有未归档且达到冷窗风险门槛的长对话窗口。
    优先结合 ConversationService 过滤已归档窗口并补全人类可读标题；离线环境自动降级纯本地扫描。
    """
    cfg = load_config()
    idle_cfg = cfg.get("idle_handoff") or {}
    min_idle_map = idle_cfg.get("min_idle_minutes") or {}
    block_idle_map = idle_cfg.get("cold_block_min_idle_minutes") or {}
    min_tok_map = idle_cfg.get("min_tokens") or {}
    now_utc = get_now_utc()
    current_cid = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "")
    pending_archives = load_pending_archives()

    rpc_map = list_active_conversations_via_rpc(timeout=rpc_timeout)
    use_rpc_filter = bool(rpc_map)

    candidates: dict[str, pathlib.Path] = {}
    if use_rpc_filter:
        for cid in rpc_map:
            tp = find_transcript_path(cid)
            if tp:
                candidates[cid] = pathlib.Path(tp)
    else:
        for root in get_brain_roots():
            for tp in root.glob("*/.system_generated/logs/transcript.jsonl"):
                cid = tp.parents[2].name
                candidates[cid] = tp

    findings: list[dict[str, Any]] = []
    min_block_all = min([float(v) for v in block_idle_map.values()] or [12.0])
    min_idle_all = min([float(v) for v in min_idle_map.values()] or [6.0])
    for cid, tp in candidates.items():
        if cid == current_cid or cid in pending_archives:
            continue
        state = load_state(cid)
        if state.get("handoff_done"):
            continue
        # 无 RPC 的纯本地快扫时，用文件 mtime 提前剪枝过热或过旧（>14天古早归档）目录，毫秒级完成
        if not use_rpc_filter and not include_all_idle and not os.environ.get("AUTO_HANDOFF_NOW_ISO"):
            try:
                mtime_utc = datetime.datetime.fromtimestamp(tp.stat().st_mtime, tz=datetime.timezone.utc)
                approx_idle = (now_utc - mtime_utc).total_seconds() / 60.0
                if approx_idle < max(min_idle_all - 1.0, 0.0) and approx_idle < min_block_all:
                    continue
                if approx_idle > 14 * 24 * 60:
                    continue
            except Exception:
                pass
        if is_transcript_subagent(str(tp)) is True:
            continue

        records = read_tail_planner_responses(str(tp))
        if not records:
            continue
        latest = records[-1]
        ctx_tokens = int(latest["context_tokens"])
        model_str = str(latest["model"] or "")
        latest_ts = parse_iso_timestamp(str(latest.get("timestamp") or ""))
        if not latest_ts:
            continue

        idle_min = max(0.0, (now_utc - latest_ts).total_seconds() / 60.0)
        family, model_label = classify_model_family(model_str)
        min_idle = float(min_idle_map.get(family, min_idle_map.get("default", 25)))
        block_idle = float(block_idle_map.get(family, block_idle_map.get("default", 45)))
        min_tok = int(min_tok_map.get(family, min_tok_map.get("default", 80000)))

        if not include_all_idle and (ctx_tokens < min_tok or idle_min < min_idle):
            continue
        if include_all_idle and ctx_tokens < 40000:
            continue

        conv_obj = rpc_map.get(cid) or {}
        ann = conv_obj.get("annotations") or {}
        meta = conv_obj.get("metadata") or {}
        st = conv_obj.get("state") or {}
        if ann.get("archived"):
            continue

        title = str(ann.get("title") or st.get("summary") or f"会话 {cid[:8]}").strip().splitlines()[0][:50]
        project_id = str(meta.get("projectId") or "")
        if idle_min >= block_idle:
            risk = "HIGH"
            risk_label = "🔴 必凉高危（直点必吃全价冷启动）"
        elif idle_min >= min_idle:
            risk = "MEDIUM"
            risk_label = "🟡 临界易凉（近半概率已过期）"
        else:
            risk = "LOW"
            risk_label = "🟢 仍处热窗"

        findings.append(
            {
                "conversation_id": cid,
                "short_id": cid[:8],
                "title": title,
                "project_id": project_id,
                "model": model_str,
                "model_label": model_label,
                "context_tokens": ctx_tokens,
                "context_label": format_k(ctx_tokens),
                "idle_minutes": round(idle_min, 1),
                "idle_label": format_idle_duration(idle_min),
                "risk": risk,
                "risk_label": risk_label,
                "estimated_cold_cost": format_k(ctx_tokens),
                "estimated_rescue_cost": "~30K",
                "transcript_path": str(tp),
            }
        )

    risk_rank = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
    findings.sort(key=lambda x: (risk_rank.get(x["risk"], 9), -x["context_tokens"], -x["idle_minutes"]))
    findings = findings[:limit]
    return {
        "ok": True,
        "scanned_at": now_utc.isoformat(),
        "source": "ConversationService + local transcript" if use_rpc_filter else "local transcript only",
        "preset": cfg.get("preset", "5x"),
        "count": len(findings),
        "cold_windows": findings,
    }


def sync_cold_title_prefixes(clean_all: bool = False, dry_run: bool = False) -> dict[str, Any]:
    """
    0 Token 自动维护侧边栏冷窗标题前缀（默认 `🧊 `）：
    - 必凉高危（HIGH）且未归档的旧窗：自动在标题前加上 `🧊 `，侧边栏一眼可辨；
    - 之前被贴标但已恢复热聊的窗口（或 clean_all=True）：自动剥离 `🧊 ` 还原干净标题；
    - 跳过当前活跃窗口与排队待归档窗口，绝不打断正在聊天的界面。
    """
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "")
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")
    if not dry_run and not (addr and csrf):
        return {"ok": False, "error": "缺少 ANTIGRAVITY_LS_ADDRESS 或 ANTIGRAVITY_CSRF_TOKEN"}

    cfg = load_config()
    idle_cfg = cfg.get("idle_handoff") or {}
    prefix = str(idle_cfg.get("cold_title_prefix") or "🧊 ")
    min_idle_map = idle_cfg.get("min_idle_minutes") or {}
    block_idle_map = idle_cfg.get("cold_block_min_idle_minutes") or {}
    min_tok_map = idle_cfg.get("min_tokens") or {}
    now_utc = get_now_utc()
    current_cid = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "")
    pending_archives = load_pending_archives()

    rpc_map = list_active_conversations_via_rpc()
    tagged: list[dict[str, str]] = []
    untagged: list[dict[str, str]] = []
    already_tagged_ids: list[str] = []
    errors: dict[str, str] = {}

    for cid, conv_obj in rpc_map.items():
        ann = conv_obj.get("annotations") or {}
        st_obj = conv_obj.get("state") or {}
        if ann.get("archived"):
            continue
        raw_title = str(ann.get("title") or st_obj.get("summary") or "").strip().splitlines()[0] if (ann.get("title") or st_obj.get("summary")) else ""
        if not raw_title:
            continue
        has_prefix = raw_title.startswith(prefix) or raw_title.startswith("🧊")
        clean_title = strip_cold_prefix(raw_title, prefix)

        if clean_all:
            if has_prefix and clean_title:
                if not dry_run:
                    try:
                        call_rpc(addr, csrf, "UpdateConversation", {"conversationId": cid, "annotations": {"title": clean_title}})
                        untagged.append({"conversation_id": cid, "old_title": raw_title, "new_title": clean_title})
                    except Exception as e:
                        errors[cid] = str(e)
                else:
                    untagged.append({"conversation_id": cid, "old_title": raw_title, "new_title": clean_title})
            continue

        if cid == current_cid or cid in pending_archives:
            continue
        state = load_state(cid)
        if state.get("handoff_done"):
            continue

        tp = find_transcript_path(cid)
        if not tp or is_transcript_subagent(tp) is True:
            continue
        records = read_tail_planner_responses(tp)
        if not records:
            continue
        latest = records[-1]
        ctx_tokens = int(latest["context_tokens"])
        model_str = str(latest["model"] or "")
        latest_ts = parse_iso_timestamp(str(latest.get("timestamp") or ""))
        if not latest_ts:
            continue

        idle_min = max(0.0, (now_utc - latest_ts).total_seconds() / 60.0)
        family, _ = classify_model_family(model_str)
        min_idle = float(min_idle_map.get(family, min_idle_map.get("default", 25)))
        block_idle = float(block_idle_map.get(family, block_idle_map.get("default", 45)))
        min_tok = int(min_tok_map.get(family, min_tok_map.get("default", 80000)))

        is_high_cold = (ctx_tokens >= min_tok and idle_min >= block_idle)
        is_warm_again = (idle_min < min_idle)

        if is_high_cold:
            if has_prefix:
                already_tagged_ids.append(cid)
            else:
                new_title = f"{prefix}{clean_title}"
                if not dry_run:
                    try:
                        call_rpc(addr, csrf, "UpdateConversation", {"conversationId": cid, "annotations": {"title": new_title}})
                        tagged.append({"conversation_id": cid, "old_title": raw_title, "new_title": new_title})
                        already_tagged_ids.append(cid)
                    except Exception as e:
                        errors[cid] = str(e)
                else:
                    tagged.append({"conversation_id": cid, "old_title": raw_title, "new_title": new_title})
                    already_tagged_ids.append(cid)
        elif is_warm_again and has_prefix and clean_title:
            if not dry_run:
                try:
                    call_rpc(addr, csrf, "UpdateConversation", {"conversationId": cid, "annotations": {"title": clean_title}})
                    untagged.append({"conversation_id": cid, "old_title": raw_title, "new_title": clean_title})
                except Exception as e:
                    errors[cid] = str(e)
            else:
                untagged.append({"conversation_id": cid, "old_title": raw_title, "new_title": clean_title})

    if not dry_run:
        save_tag_sync_meta(
            {
                "last_synced_at": now_utc.isoformat(),
                "tagged_ids": sorted(set(already_tagged_ids)),
            }
        )

    return {
        "ok": True,
        "dry_run": dry_run,
        "clean_all": clean_all,
        "prefix": prefix,
        "tagged_count": len(tagged),
        "tagged": tagged,
        "untagged_count": len(untagged),
        "untagged": untagged,
        "already_tagged_count": len(already_tagged_ids),
        "errors": errors,
    }


def _clean_user_text(raw_text: str) -> str:
    """清理 USER_INPUT 中可能混入的包装标签或冗余空行。"""
    txt = (raw_text or "").strip()
    if "<USER_REQUEST>" in txt:
        parts = re.findall(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", txt, re.S)
        if parts:
            txt = "\n".join(p.strip() for p in parts if p.strip())
    txt = re.sub(r"<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>", "", txt, flags=re.S)
    txt = re.sub(r"<SYSTEM_MESSAGE>.*?</SYSTEM_MESSAGE>", "", txt, flags=re.S)
    txt = re.sub(r"\n{3,}", "\n\n", txt).strip()
    return txt


def _clip_text(txt: str, max_chars: int) -> str:
    if len(txt) <= max_chars:
        return txt
    head = int(max_chars * 0.65)
    tail = max_chars - head - 28
    return txt[:head].rstrip() + "\n...（中段已脱水省略）...\n" + txt[-max(tail, 80):].lstrip()


def distill_conversation(
    conv_id: str,
    transcript_path: str = "",
    title: str = "",
    pending_input: str = "",
    max_total_chars: int = 24000,
) -> dict[str, Any]:
    """
    纯本地 0 Token 从旧会话 transcript.jsonl 提取高密度脱水精华 Markdown。
    剥离 thinking 思考链、冗长工具输出与重复日志，保留：
    1. 全部真实用户指令时间线；
    2. 修改/创建过的核心文件清单；
    3. 最近 4 轮完整问答与核心结论；
    4. 用户刚发出的最新请求（若有）。
    """
    tp_str = find_transcript_path(conv_id, transcript_path)
    if not tp_str:
        raise FileNotFoundError(f"未找到会话 {conv_id} 对应的 transcript.jsonl")
    tp = pathlib.Path(tp_str)

    user_turns: list[tuple[int, str, str]] = []
    assistant_replies: list[tuple[int, str, str]] = []
    touched_files: list[str] = []
    touched_seen: set[str] = set()
    latest_ctx = 0
    latest_model = ""
    latest_ts = ""

    with tp.open("r", encoding="utf-8", errors="ignore") as f:
        for raw in f:
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue

            typ = str(obj.get("type") or "")
            src = str(obj.get("source") or "")
            step = int(obj.get("step_index") or 0)
            ts = str(obj.get("created_at") or obj.get("timestamp") or "")

            if typ == "USER_INPUT" and src != "SYSTEM":
                raw_u = obj.get("content") or obj.get("text") or obj.get("user_input") or ""
                if isinstance(raw_u, list):
                    raw_u = "\n".join(str(x.get("text") if isinstance(x, dict) else x) for x in raw_u)
                cleaned = _clean_user_text(str(raw_u))
                if cleaned:
                    user_turns.append((step, ts, cleaned))

            elif typ == "PLANNER_RESPONSE":
                inp = int(obj.get("input_tokens") or 0)
                cr = int(obj.get("cache_read_tokens") or 0)
                out = int(obj.get("output_tokens") or 0)
                if inp + cr + out > 0:
                    latest_ctx = inp + cr + out
                    latest_model = str(obj.get("model") or latest_model)
                    latest_ts = ts or latest_ts

                for tc in obj.get("tool_calls") or []:
                    tname = str(tc.get("name") or "")
                    targs = tc.get("args") or {}
                    if isinstance(targs, dict) and tname in ("write_file", "edit_file", "multi_replace_file_content", "replace_file_content"):
                        fp = str(targs.get("Path") or targs.get("TargetFile") or "").strip()
                        if fp and fp not in touched_seen:
                            touched_seen.add(fp)
                            touched_files.append(fp)

                content = str(obj.get("content") or "").strip()
                if content:
                    assistant_replies.append((step, ts, content))

    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    _, model_label = classify_model_family(latest_model)
    lines: list[str] = [
        f"# 🧊 冷窗 0-Token 离线榨汁交接包（原窗 `{conv_id[:8]}`）",
        "",
        f"- **来源旧窗**：「{title or conv_id[:8]}」（[旧窗回溯链接](conversation://{conv_id})）",
        f"- **离线提取时间**：{now_str}",
        f"- **原窗体积 / 模型**：约 **{format_k(latest_ctx)} tokens**（{model_label}）→ 已纯本地 0 Token 剥离工具噪音与思考链，跳过全价冷启动暴击",
        f"- **统计**：共收录 {len(user_turns)} 条用户指令、{len(assistant_replies)} 段关键助手答复、{len(touched_files)} 个改动文件",
        "",
        "## 1. 用户核心诉求与任务演进时间线",
    ]

    if user_turns:
        if len(user_turns) <= 10:
            selected_u = user_turns
        else:
            selected_u = [user_turns[0]] + user_turns[-9:]
            lines.append(f"*(共 {len(user_turns)} 条指令，已保留首条核心设定及最近 9 条指令)*")
        for idx, (step, ts, txt) in enumerate(selected_u, 1):
            ts_short = ts[11:16] if len(ts) >= 16 else ""
            cap = 1600 if idx == 1 else 900
            lines.append(f"- **[Step {step}{(' ' + ts_short) if ts_short else ''}]**：{_clip_text(txt, cap)}")
    else:
        lines.append("- （未在日志中解析到用户原文指令，请参考下方助手回复记录）")

    lines.extend(["", "## 2. 本会话新建或修改过的核心文件清单"])
    if touched_files:
        for fp in touched_files[-30:]:
            lines.append(f"- `{fp}`")
    else:
        lines.append("- 无直接文件写入记录（或以只读排查/命令行操作为主）")

    lines.extend(["", "## 3. 最近关键进展与助手核心结论（最近 4 段）"])
    recent_replies = assistant_replies[-4:]
    if recent_replies:
        per_reply_budget = max(1800, int((max_total_chars * 0.52) / max(len(recent_replies), 1)))
        for step, ts, content in recent_replies:
            ts_short = ts[:16].replace("T", " ") if len(ts) >= 16 else ""
            lines.append(f"### Step {step} ({ts_short})")
            lines.append(_clip_text(content, per_reply_budget))
            lines.append("")
    else:
        lines.append("- （无助手可见回复记录）")

    body_md = "\n".join(lines).strip()
    clean_pending = _clean_user_text(pending_input)
    pending_block = ""
    if clean_pending:
        pending_cap = min(max(int(max_total_chars * 0.25), 2000), 6000)
        pending_block = (
            "\n\n## 4. 用户刚发出的最新待办请求（请接棒后直接响应此请求！）\n"
            + _clip_text(clean_pending, pending_cap)
        )

    trunc_note = "\n\n...（超出字符预算的历史摘要尾部已截断，完整原记录可点顶部旧窗回溯链接查阅）"
    if len(body_md) + len(pending_block) > max_total_chars:
        # 优先保底第 4 节用户刚发出的最新请求，仅裁切前 1~3 节历史摘要
        body_budget = max(max_total_chars - len(pending_block) - len(trunc_note), 1000)
        body_md = body_md[:body_budget].rstrip() + trunc_note

    md_text = (body_md + pending_block).strip()

    rescue_dir = get_rescue_dir()
    rescue_dir.mkdir(parents=True, exist_ok=True)
    ts_tag = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_file = rescue_dir / f"rescue_{ts_tag}_{conv_id[:8]}.md"
    out_file.write_text(md_text + "\n", encoding="utf-8")

    approx_new_tokens = max(1000, int(len(md_text) / 2.2))
    saving_pct = max(0.0, (1.0 - approx_new_tokens / max(latest_ctx, 1)) * 100.0) if latest_ctx > 0 else 0.0
    return {
        "ok": True,
        "conversation_id": conv_id,
        "rescue_file": str(out_file),
        "orig_context_tokens": latest_ctx,
        "orig_model": latest_model,
        "distilled_chars": len(md_text),
        "approx_distilled_tokens": approx_new_tokens,
        "approx_reduction_pct": round(saving_pct, 1),
        "user_turns_count": len(user_turns),
        "touched_files_count": len(touched_files),
        "pending_input_included": bool(clean_pending),
        "markdown_preview": md_text[:500],
    }


def resolve_conv_id(prefix_or_id: str) -> str:
    """支持用户输入完整 UUID 或 8 位短前缀匹配会话 ID。"""
    key = prefix_or_id.strip()
    if len(key) >= 32 and find_transcript_path(key):
        return key
    for root in get_brain_roots():
        for d in root.iterdir():
            if d.is_dir() and d.name.startswith(key):
                if (d / ".system_generated" / "logs" / "transcript.jsonl").exists():
                    return d.name
    return key


def rescue_cold_window(
    conv_id_input: str = "",
    model_override: str = "",
    custom_title: str = "",
    pending_input: str = "",
    no_archive: bool = False,
    dry_run: bool = False,
    use_latest: bool = False,
) -> dict[str, Any]:
    """一键离线榨汁 + 自动建同项目干净新窗（直塞全文带走原话）+ 自动归档旧冷窗。"""
    latest_rec: dict[str, Any] = {}
    if use_latest or conv_id_input.strip().lower() == "latest" or not conv_id_input.strip():
        latest_rec = load_latest_blocked()
        if not latest_rec or not latest_rec.get("conv_id"):
            raise ValueError("当前没有待救援的冷窗拦截记录（你可以先说「扫一下我的冷窗」查看全部高危冷窗）")
        conv_id_input = str(latest_rec["conv_id"])
        if not pending_input.strip():
            pending_input = str(latest_rec.get("pending_input") or "")

    conv_id = resolve_conv_id(conv_id_input)
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "")
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")
    cfg = load_config()

    old_conv: dict[str, Any] = {}
    if addr and csrf:
        try:
            old_conv = call_rpc(addr, csrf, "GetConversation", {"conversationId": conv_id})
        except Exception as e:
            old_conv = {"_get_error": str(e)}

    old_meta = old_conv.get("metadata") or {}
    old_ann = old_conv.get("annotations") or {}
    old_state = old_conv.get("state") or {}
    old_title = str(old_ann.get("title") or "")
    old_summary = str(old_state.get("summary") or "")

    distilled = distill_conversation(
        conv_id=conv_id,
        transcript_path=str(latest_rec.get("transcript_path") or ""),
        title=old_title or old_summary[:32],
        pending_input=pending_input,
    )
    rescue_file = distilled["rescue_file"]
    raw_md = pathlib.Path(rescue_file).read_text(encoding="utf-8")

    footer = (
        "\n\n---\n\n"
        "**接棒指令**：以上是从已闲置变冷的旧窗口中 **0 Token 离线脱水提取** 的高纯度上下文（已为你省去旧窗全价冷启动暴击）。"
        + (
            "请完整吸收背景后，**直接开始处理第 4 节中用户刚发出的最新待办请求**。"
            if pending_input.strip()
            else "**先不要擅自重复执行已完成的操作或全盘扫描**；请先用 2~3 行简体中文简短确认已接棒，随后完整保留并呈现旧窗最后一条实质答复的核心结论、数据与待拍板选项（防用户切窗前没看清），然后静候用户指示。"
        )
    )
    full_prompt = raw_md + footer

    new_title = custom_title.strip() or build_next_title(old_title, old_summary)
    project_id = str(old_meta.get("projectId") or "").strip()
    env_id = str(old_meta.get("environmentId") or "").strip()
    model_id = model_override.strip() or distilled["orig_model"] or "pro"

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "old_conversation_id": conv_id,
            "new_title": new_title,
            "project_id": project_id,
            "model_selected": model_id,
            "rescue_file": rescue_file,
            "pending_input_carried": bool(pending_input.strip()),
            "orig_context_tokens": distilled["orig_context_tokens"],
            "approx_distilled_tokens": distilled["approx_distilled_tokens"],
            "approx_reduction_pct": distilled["approx_reduction_pct"],
            "will_archive_old": bool(cfg.get("archive_old_conversation", True) and not no_archive),
        }

    if not (addr and csrf):
        raise RuntimeError("缺少 ANTIGRAVITY_LS_ADDRESS 或 ANTIGRAVITY_CSRF_TOKEN 环境变量（请在 Antigravity 对话的终端工具中运行）")

    create_body: dict[str, Any] = {
        "title": new_title,
        "model": model_id,
        "tags": ["auto-handoff", "cold-rescue"],
        "prompt": [{"text": full_prompt}],
    }
    if project_id and project_id != "outside-of-project":
        create_body["projectId"] = project_id
        if env_id:
            create_body["environmentId"] = env_id

    used_model = model_id
    try:
        created = call_rpc(addr, csrf, "CreateConversation", create_body)
    except urllib.error.HTTPError:
        if model_id not in ("pro", "flash", "flash_lite"):
            create_body["model"] = "pro"
            used_model = "pro (fallback)"
            created = call_rpc(addr, csrf, "CreateConversation", create_body)
        else:
            raise

    new_conv = created.get("conversation") or created
    new_cid = str(new_conv.get("id") or "")
    if not new_cid:
        raise RuntimeError(f"CreateConversation 未返回有效 id: {created}")

    group_id = str(old_ann.get("conversationGroupId") or "").strip()
    if group_id:
        try:
            call_rpc(addr, csrf, "UpdateConversation", {"conversationId": new_cid, "annotations": {"conversationGroupId": group_id}})
        except Exception:
            pass

    archived_old = False
    if cfg.get("archive_old_conversation", True) and not no_archive:
        archived_old, _ = archive_conversation(addr, csrf, conv_id, list(old_ann.get("tags") or []))

    remove_pending_archive(conv_id)
    clear_latest_blocked(conv_id)

    st = load_state(conv_id)
    st["handoff_triggered"] = True
    st["handoff_done"] = True
    st["archived_done"] = archived_old
    st["rescued_offline"] = True
    st["new_conversation_id"] = new_cid
    st["new_title"] = new_title
    st["handed_off_at"] = datetime.datetime.now().isoformat()
    save_state(conv_id, st)

    return {
        "ok": True,
        "old_conversation_id": conv_id,
        "new_conversation_id": new_cid,
        "new_title": new_title,
        "used_model": used_model,
        "archived_old": archived_old,
        "pending_input_carried": bool(pending_input.strip()),
        "rescue_file": rescue_file,
        "orig_context_tokens": distilled["orig_context_tokens"],
        "approx_distilled_tokens": distilled["approx_distilled_tokens"],
        "approx_reduction_pct": distilled["approx_reduction_pct"],
        "markdown_link": f"[👉 点击进入离线救援新窗口：{new_title}](conversation://{new_cid})",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Auto-Handoff 冷窗雷达与 0-Token 离线榨汁救援工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan", help="0 Token 扫描本机全部未归档冷窗（并按配置自动补标 🧊 前缀）")
    p_scan.add_argument("--limit", type=int, default=20)
    p_scan.add_argument("--all", action="store_true", help="列出全部 >=40K 的未归档窗口（含未超闲置线的热窗）")
    p_scan.add_argument("--no-tag", action="store_true", help="本次扫描不修改冷窗标题前缀")

    p_tag = sub.add_parser("tag", help="给所有必凉高危冷窗自动加 🧊 标题前缀（恢复活跃自动摘标）")
    p_tag.add_argument("--clean", action="store_true", help="一键摘除所有窗口的 🧊 冷窗前缀")
    p_tag.add_argument("--dry-run", action="store_true", help="仅预览将要加标/摘标的窗口，不实际改名")

    sub.add_parser("latest", help="查看最近一次被拦截的冷窗与暂存的用户原话")

    p_distill = sub.add_parser("distill", help="仅做纯本地 0 Token 榨汁，生成精华 Markdown")
    p_distill.add_argument("--conv", default="", help="旧窗完整 ID 或 8 位前缀")
    p_distill.add_argument("--latest", action="store_true", help="直接读取最近一次被拦冷窗")
    p_distill.add_argument("--pending-input", default="", help="可选：附带用户新请求")

    p_rescue = sub.add_parser("rescue", help="一键离线榨汁并自动创建同项目干净新窗、归档旧冷窗")
    p_rescue.add_argument("--conv", default="", help="旧窗完整 ID 或 8 位前缀（可省略并改用 --latest）")
    p_rescue.add_argument("--latest", action="store_true", help="自动救援最近一次被拦冷窗并带走用户刚发的话")
    p_rescue.add_argument("--model", default="", help="可选：指定新窗口模型")
    p_rescue.add_argument("--title", default="", help="可选：自定义新窗口标题")
    p_rescue.add_argument("--pending-input", default="", help="可选：用户刚发出的新请求（默认自动沿用被拦原话）")
    p_rescue.add_argument("--no-archive", action="store_true", help="本次不归档旧冷窗")
    p_rescue.add_argument("--dry-run", action="store_true", help="仅演练不实际建窗")

    args = parser.parse_args()
    try:
        if args.cmd == "scan":
            res = scan_cold_windows(limit=args.limit, include_all_idle=args.all)
            cfg = load_config()
            if (
                not args.no_tag
                and (cfg.get("idle_handoff") or {}).get("tag_cold_titles", True)
                and os.environ.get("ANTIGRAVITY_LS_ADDRESS")
                and os.environ.get("ANTIGRAVITY_CSRF_TOKEN")
            ):
                res["tag_sync"] = sync_cold_title_prefixes()
        elif args.cmd == "tag":
            res = sync_cold_title_prefixes(clean_all=args.clean, dry_run=args.dry_run)
        elif args.cmd == "latest":
            rec = load_latest_blocked()
            res = {"ok": True, "has_latest": bool(rec), "latest": rec}
        elif args.cmd == "distill":
            pending = args.pending_input
            conv_key = args.conv
            tp_hint = ""
            if args.latest or not conv_key:
                rec = load_latest_blocked()
                if not rec or not rec.get("conv_id"):
                    raise ValueError("当前没有最近被拦冷窗记录")
                conv_key = str(rec["conv_id"])
                tp_hint = str(rec.get("transcript_path") or "")
                if not pending:
                    pending = str(rec.get("pending_input") or "")
            cid = resolve_conv_id(conv_key)
            res = distill_conversation(conv_id=cid, transcript_path=tp_hint, pending_input=pending)
        elif args.cmd == "rescue":
            res = rescue_cold_window(
                conv_id_input=args.conv,
                model_override=args.model,
                custom_title=args.title,
                pending_input=args.pending_input,
                no_archive=args.no_archive,
                dry_run=args.dry_run,
                use_latest=args.latest,
            )
        else:
            return 1
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
