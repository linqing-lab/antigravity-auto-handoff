#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Antigravity 自动交接与建新窗执行器（scripts/handoff_create.py）v1.2.2
通过官方本地 ConversationService HTTP+JSON 接口：
1. 读取当前旧窗口元数据（标题、所属项目、环境、分组、当前模型）；
2. 自动从旧窗 transcript_full.jsonl 提取交接前最后一条实质 AI 回复原文（防切窗/归档前未看清）；
3. 将交接包备份至持久化 archives/ 目录；
4. 创建继承同项目/同模型/递增接力标题的干净新窗口，直塞完整交接包与上次回复原文（1 步极速接棒）；
5. 支持两种自动归档策略：
   - deferred（默认，零打断打字）：先登记待归档队列与新窗父指针，等用户切入新窗首聊时自动静默归档旧窗；
   - immediate（或 --archive-now）：当场立即归档旧窗；
6. 支持 --archive-pending 静默清理待归档队列中的旧窗口。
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

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import (  # noqa: E402
    enqueue_pending_archive,
    find_transcript_path,
    get_archive_dir,
    get_now_utc,
    load_config,
    load_pending_archives,
    load_state,
    parse_iso_timestamp,
    read_last_substantive_reply,
    read_latest_user_input_step,
    read_tail_planner_responses,
    remove_pending_archive,
    save_state,
    strip_cold_prefix,
)


def call_rpc(addr: str, csrf: str, method: str, body: dict) -> dict:
    url = f"http://{addr}/product.v1.ConversationService/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def detect_latest_model(conv_id: str) -> str:
    """从旧会话 transcript.jsonl 尾部提取当前实际使用的模型 ID。"""
    tp = find_transcript_path(conv_id)
    records = read_tail_planner_responses(tp)
    for rec in reversed(records):
        if rec.get("model"):
            return str(rec["model"])
    return ""


def build_next_title(old_title: str, old_summary: str) -> str:
    """根据旧窗口标题自动生成清晰的接力递增标题（自动剥离旧窗的 🧊 冷窗前缀）。"""
    base = strip_cold_prefix(old_title or "")
    if not base:
        first_line = (old_summary or "").strip().splitlines()[0] if (old_summary or "").strip() else ""
        base = strip_cold_prefix(first_line)[:24].strip() if first_line else f"接力会话 {datetime.datetime.now().strftime('%m-%d %H:%M')}"

    base = re.sub(r"\s*\[已交接\]\s*$", "", base).strip()
    m = re.search(r"^(.*?)\s*·\s*接力\s*#(\d+)$", base)
    if m:
        stem, num = m.group(1).strip(), int(m.group(2))
        return f"{stem} · 接力 #{num + 1}"
    return f"{base} · 接力 #2"


def wrap_handoff_prompt(
    raw_payload: str,
    old_conv_id: str,
    old_title: str,
    archive_file: str,
    last_reply: str = "",
) -> str:
    """为投喂给新窗口的交接包加上标准接棒头尾指令，自动带入上一窗口最后一条实质回复原文，实现 1 步无损接棒。"""
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    link_part = f"[旧窗口回溯链接](conversation://{old_conv_id})" if old_conv_id else "手动交接"
    header = (
        f"这是由 `auto-handoff` 自动从上一窗口「{old_title or (old_conv_id[:8] if old_conv_id else '上一会话')}」"
        f"（{link_part}，交接时间：{now_str}"
        + (f"，本地交接归档：`{archive_file}`" if archive_file else "")
        + "）交接过来的完整上下文。\n\n---\n\n"
    )
    body = raw_payload.strip()
    clean_last = (last_reply or "").strip()
    has_last_section = "上一窗口最后一次完整回复原文" in body
    if clean_last and not has_last_section:
        body = (
            body
            + "\n\n---\n\n"
            + "## 📎 上一窗口最后一次完整回复原文（防切窗或归档前未看清）\n\n"
            + "> 以下为旧窗口交接前最后一条实质答复的完整原文（自动提取自旧窗本地日志）：\n\n"
            + clean_last
        )
        has_last_section = True

    if has_last_section:
        footer = (
            "\n\n---\n\n"
            "**接棒指令**：请完整吸收以上交接内容，**先不要擅自重复执行已完成的操作或大范围扫描**；"
            "先用 **2~3 行**简体中文简短确认已接棒（写明当前角色/核心目标与关键红线），"
            "随后紧接着输出「**📌 承接上一窗口最后一次完整回复**」板块，"
            "**将上方「上一窗口最后一次完整回复原文」完整无损地呈现给用户（保留全部关键数据、源码行号、方案细节与待拍板选项，切勿过度压缩成一两句导致用户还要翻旧窗）**，"
            "最后静候用户指示（或按交接包中明确授权的待办继续）。"
        )
    else:
        footer = (
            "\n\n---\n\n"
            "**接棒指令**：请完整吸收以上交接内容，**先不要擅自重复执行已完成的操作或大范围扫描**；"
            "用 4~6 行简体中文简短确认已接棒（列出核心目标、关键红线与下一步待办），然后静候用户指示（或按交接包中明确授权的待办继续）。"
        )

    if "接棒指令" in raw_payload:
        return header + body
    return header + body + footer


def archive_conversation(addr: str, csrf: str, cid: str, existing_tags: list | None = None) -> tuple[bool, str]:
    """将指定会话归档并附加 auto-handed-off 标签（幂等安全）。"""
    if not cid:
        return False, "empty cid"
    tags = list(existing_tags) if existing_tags is not None else []
    if existing_tags is None:
        try:
            conv = call_rpc(addr, csrf, "GetConversation", {"conversationId": cid})
            tags = list((conv.get("annotations") or {}).get("tags") or [])
        except Exception:
            tags = []
    if "auto-handed-off" not in tags:
        tags.append("auto-handed-off")
    try:
        call_rpc(
            addr,
            csrf,
            "UpdateConversation",
            {
                "conversationId": cid,
                "annotations": {
                    "archived": True,
                    "tags": tags,
                },
            },
        )
        st = load_state(cid)
        st["archived_done"] = True
        st["archived_at"] = datetime.datetime.now().isoformat()
        save_state(cid, st)
        remove_pending_archive(cid)
        return True, ""
    except Exception as e:
        return False, str(e)


def flush_pending_archives(
    addr: str,
    csrf: str,
    target_cid: str = "",
    skip_cid: str = "",
    min_age_seconds: int = 0,
) -> dict:
    """清理待延迟归档队列：精准归档目标旧窗，并顺手清掉超时残留的历史旧窗。"""
    queue = load_pending_archives()
    now_utc = get_now_utc()
    archived_ids: list[str] = []
    errors: dict[str, str] = {}

    candidates: list[str] = []
    if target_cid and target_cid != skip_cid:
        candidates.append(target_cid)

    for cid, item in list(queue.items()):
        if cid == skip_cid or cid in candidates:
            continue
        queued_ts = parse_iso_timestamp(str((item or {}).get("queued_at") or ""))
        age_sec = (now_utc - queued_ts).total_seconds() if queued_ts else 999999
        threshold = max(min_age_seconds, 300 if target_cid else 0)
        if age_sec >= threshold:
            candidates.append(cid)

    for cid in candidates:
        ok, err = archive_conversation(addr, csrf, cid)
        if ok:
            archived_ids.append(cid)
        else:
            errors[cid] = err

    return {
        "ok": True,
        "archived_count": len(archived_ids),
        "archived_ids": archived_ids,
        "errors": errors,
        "remaining_count": len(load_pending_archives()),
    }


def mark_state_done(
    old_conv_id: str,
    new_conv_id: str,
    new_title: str,
    old_title: str = "",
    archived_done: bool = False,
    last_user_step: int | None = None,
) -> None:
    """更新防重入状态文件，锁定旧窗口不再重复触发交接，并记录新窗指向与最后用户步号。"""
    if not old_conv_id:
        return
    state = load_state(old_conv_id)
    state["handoff_triggered"] = True
    state["handoff_done"] = True
    state["archived_done"] = archived_done
    state["new_conversation_id"] = new_conv_id
    state["new_title"] = new_title
    if old_title:
        state["old_title"] = strip_cold_prefix(old_title)
    if last_user_step is None:
        last_user_step = read_latest_user_input_step(find_transcript_path(old_conv_id))
    state["handoff_last_user_step"] = int(last_user_step or 0)
    state["handed_off_at"] = datetime.datetime.now().isoformat()
    state.pop("pending_idle_check", None)
    save_state(old_conv_id, state)


def mark_new_window_parent(new_conv_id: str, old_conv_id: str, old_title: str) -> None:
    """在新窗口状态中写入待静默归档的旧窗 ID，等用户切进新窗首聊时自动归档旧窗。"""
    if not (new_conv_id and old_conv_id):
        return
    st = load_state(new_conv_id)
    st["pending_archive_parent"] = old_conv_id
    if old_title:
        st["parent_title"] = old_title
    st["handoff_created_at"] = get_now_utc().isoformat()
    save_state(new_conv_id, st)


def main() -> int:
    parser = argparse.ArgumentParser(description="Antigravity 自动创建接力新窗口并安全归档旧窗口")
    parser.add_argument("--payload", default="", help="交接包 Markdown 文件路径")
    parser.add_argument("--title", default="", help="可选：自定义新窗口标题")
    parser.add_argument("--model", default="", help="可选：指定新窗口模型 ID 或档位别名")
    parser.add_argument("--no-archive", action="store_true", help="本次不归档旧窗口")
    parser.add_argument("--no-last-reply", action="store_true", help="本次不自动附带旧窗口最后一条完整回复")
    parser.add_argument("--archive-now", action="store_true", help="立即归档旧窗口（覆盖 deferred 延迟策略）")
    parser.add_argument("--archive-pending", action="store_true", help="仅静默归档待归档队列中的旧窗口")
    parser.add_argument("--target", default="", help="配合 --archive-pending 指定优先归档的旧窗 ID")
    parser.add_argument("--dry-run", action="store_true", help="仅演练参数组装，不实际建窗或归档")
    args = parser.parse_args()

    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "")
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")
    old_cid = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "")
    env_pid = os.environ.get("ANTIGRAVITY_PROJECT_ID", "")

    if args.archive_pending:
        if not addr or not csrf:
            print(json.dumps({"ok": False, "error": "缺少 ANTIGRAVITY_LS_ADDRESS 或 ANTIGRAVITY_CSRF_TOKEN"}, ensure_ascii=False))
            return 1
        res = flush_pending_archives(addr, csrf, target_cid=args.target.strip(), skip_cid=old_cid)
        # 顺手同步一次高危冷窗 🧊 标题前缀（仅操作未打标的新冷窗，0.2 秒内静默完成）
        try:
            cfg_now = load_config()
            if (cfg_now.get("idle_handoff") or {}).get("tag_cold_titles", True):
                import cold_rescue  # noqa: E402

                res["tag_sync"] = cold_rescue.sync_cold_title_prefixes()
        except Exception:
            pass
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if not args.payload:
        print(json.dumps({"ok": False, "error": "缺少必填参数 --payload"}, ensure_ascii=False))
        return 1

    payload_path = pathlib.Path(args.payload)
    if not payload_path.exists():
        print(json.dumps({"ok": False, "error": f"交接包文件不存在: {payload_path}"}, ensure_ascii=False))
        return 1
    raw_payload = payload_path.read_text(encoding="utf-8")

    if not args.dry_run and (not addr or not csrf):
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "缺少 ANTIGRAVITY_LS_ADDRESS 或 ANTIGRAVITY_CSRF_TOKEN 环境变量（请在 Antigravity 对话的终端工具内运行）",
                },
                ensure_ascii=False,
            )
        )
        return 1

    cfg = load_config()
    want_archive = bool(cfg.get("archive_old_conversation", True) and not args.no_archive and old_cid)
    archive_timing = "immediate" if args.archive_now else str(cfg.get("archive_timing") or "deferred").lower()
    if archive_timing not in ("deferred", "immediate"):
        archive_timing = "deferred"

    old_conv: dict = {}
    if old_cid and addr and csrf:
        try:
            old_conv = call_rpc(addr, csrf, "GetConversation", {"conversationId": old_cid})
        except Exception as e:
            old_conv = {"_get_error": str(e)}

    old_meta = old_conv.get("metadata") or {}
    old_ann = old_conv.get("annotations") or {}
    old_state = old_conv.get("state") or {}

    old_title = str(old_ann.get("title") or "")
    old_summary = str(old_state.get("summary") or "")
    new_title = args.title.strip() or build_next_title(old_title, old_summary)

    project_id = str(old_meta.get("projectId") or env_pid or "").strip()
    env_id = str(old_meta.get("environmentId") or "").strip()
    model_id = args.model.strip() or detect_latest_model(old_cid) or "pro"

    last_reply_text = ""
    if cfg.get("include_last_reply", True) and not args.no_last_reply and old_cid:
        max_reply_chars = int(cfg.get("last_reply_max_chars") or 6000)
        reply_info = read_last_substantive_reply(old_cid, max_chars=max_reply_chars)
        last_reply_text = str(reply_info.get("text") or "").strip()

    archive_file_str = ""
    if cfg.get("keep_handoff_archives", True) and not args.dry_run:
        arch_dir = get_archive_dir()
        arch_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        arch_path = arch_dir / f"handoff_{ts}_{(old_cid or 'manual')[:8]}.md"
        arch_content = raw_payload.rstrip()
        if last_reply_text and "上一窗口最后一次完整回复原文" not in arch_content:
            arch_content += (
                "\n\n---\n\n## 📎 上一窗口最后一次完整回复原文\n\n"
                + last_reply_text
                + "\n"
            )
        arch_path.write_text(arch_content, encoding="utf-8")
        archive_file_str = str(arch_path)

    full_prompt = wrap_handoff_prompt(
        raw_payload,
        old_cid,
        old_title,
        archive_file_str,
        last_reply=last_reply_text,
    )

    create_body: dict = {
        "title": new_title,
        "model": model_id,
        "tags": ["auto-handoff"],
        "prompt": [{"text": full_prompt}],
    }
    if project_id and project_id != "outside-of-project":
        create_body["projectId"] = project_id
        if env_id:
            create_body["environmentId"] = env_id

    if args.dry_run:
        print(
            json.dumps(
                {
                    "ok": True,
                    "dry_run": True,
                    "old_conversation_id": old_cid,
                    "new_title": new_title,
                    "model_selected": model_id,
                    "project_id": project_id,
                    "will_archive_old": bool(cfg.get("archive_old_conversation", True) and not args.no_archive),
                    "archive_timing": archive_timing,
                    "last_reply_included": bool(last_reply_text),
                    "last_reply_chars": len(last_reply_text),
                    "prompt_chars": len(full_prompt),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    used_model = model_id
    try:
        created = call_rpc(addr, csrf, "CreateConversation", create_body)
    except urllib.error.HTTPError as e:
        err_txt = e.read().decode("utf-8", errors="ignore")
        if model_id not in ("pro", "flash", "flash_lite"):
            create_body["model"] = "pro"
            used_model = "pro (fallback)"
            created = call_rpc(addr, csrf, "CreateConversation", create_body)
        else:
            print(json.dumps({"ok": False, "error": f"CreateConversation 失败 ({e.code}): {err_txt}"}, ensure_ascii=False))
            return 1

    new_conv = created.get("conversation") or created
    new_cid = str(new_conv.get("id") or "")
    if not new_cid:
        print(json.dumps({"ok": False, "error": "CreateConversation 未返回有效 id", "raw": created}, ensure_ascii=False))
        return 1

    group_id = str(old_ann.get("conversationGroupId") or "").strip()
    if group_id:
        try:
            call_rpc(
                addr,
                csrf,
                "UpdateConversation",
                {
                    "conversationId": new_cid,
                    "annotations": {"conversationGroupId": group_id},
                },
            )
        except Exception:
            pass

    archived_old = False
    archive_error = ""
    pending_archive_queued = False
    if want_archive:
        if archive_timing == "immediate":
            archived_old, archive_error = archive_conversation(addr, csrf, old_cid, list(old_ann.get("tags") or []))
        else:
            enqueue_pending_archive(old_cid, new_cid, new_title)
            mark_new_window_parent(new_cid, old_cid, old_title)
            pending_archive_queued = True
            try:
                flush_pending_archives(addr, csrf, skip_cid=old_cid, min_age_seconds=180)
            except Exception:
                pass

    mark_state_done(old_cid, new_cid, new_title, old_title=old_title, archived_done=archived_old)

    out = {
        "ok": True,
        "old_conversation_id": old_cid,
        "new_conversation_id": new_cid,
        "new_title": new_title,
        "used_model": used_model,
        "archive_mode": archive_timing if want_archive else "disabled",
        "archived_old": archived_old,
        "pending_archive_queued": pending_archive_queued,
        "archive_error": archive_error,
        "archive_file": archive_file_str,
        "last_reply_included": bool(last_reply_text),
        "last_reply_chars": len(last_reply_text),
        "markdown_link": f"[👉 点击进入新接力窗口：{new_title}](conversation://{new_cid})",
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
