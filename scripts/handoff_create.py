#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Antigravity 自动交接与建新窗执行器（scripts/handoff_create.py）
通过官方本地 ConversationService HTTP+JSON 接口：
1. 读取当前旧窗口元数据（标题、所属项目、环境、分组、当前模型）；
2. 将交接包备份至持久化 archives/ 目录；
3. 创建继承同项目/同模型/递增接力标题的干净新窗口，并投喂结构化交接包；
4. 按配置自动归档（archived=true）当前旧窗口并写入防重入锁定状态；
5. 输出结构化 JSON 与可点击的新窗口 conversation:// 直达链接。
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
    find_transcript_path,
    get_archive_dir,
    load_config,
    load_state,
    read_tail_planner_responses,
    save_state,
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
    """根据旧窗口标题自动生成清晰的接力递增标题。"""
    base = (old_title or "").strip()
    if not base:
        first_line = (old_summary or "").strip().splitlines()[0] if (old_summary or "").strip() else ""
        base = first_line[:24].strip() if first_line else f"接力会话 {datetime.datetime.now().strftime('%m-%d %H:%M')}"

    base = re.sub(r"\s*\[已交接\]\s*$", "", base).strip()
    m = re.search(r"^(.*?)\s*·\s*接力\s*#(\d+)$", base)
    if m:
        stem, num = m.group(1).strip(), int(m.group(2))
        return f"{stem} · 接力 #{num + 1}"
    return f"{base} · 接力 #2"


def wrap_handoff_prompt(raw_payload: str, old_conv_id: str, old_title: str, archive_file: str) -> str:
    """为投喂给新窗口的交接包加上标准接棒头尾指令，防止新窗口盲目重复执行已完成操作。"""
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    link_part = f"[旧窗口回溯链接](conversation://{old_conv_id})" if old_conv_id else "手动交接"
    header = (
        f"这是由 `auto-handoff` 自动从上一窗口「{old_title or (old_conv_id[:8] if old_conv_id else '上一会话')}」"
        f"（{link_part}，交接时间：{now_str}"
        + (f"，本地交接归档：`{archive_file}`" if archive_file else "")
        + "）交接过来的完整上下文。\n\n---\n\n"
    )
    footer = (
        "\n\n---\n\n"
        "**接棒指令**：请完整吸收以上交接内容，**先不要擅自重复执行已完成的操作或大范围扫描**；"
        "用 4~6 行简体中文简短确认已接棒（列出核心目标、关键红线与下一步待办），然后静候用户指示（或按交接包中明确授权的待办继续）。"
    )
    body = raw_payload.strip()
    if "接棒指令" in body:
        return header + body
    return header + body + footer


def mark_state_done(old_conv_id: str, new_conv_id: str, new_title: str) -> None:
    """更新防重入状态文件，锁定旧窗口不再重复触发交接。"""
    if not old_conv_id:
        return
    state = load_state(old_conv_id)
    state["handoff_triggered"] = True
    state["handoff_done"] = True
    state["new_conversation_id"] = new_conv_id
    state["new_title"] = new_title
    state["handed_off_at"] = datetime.datetime.now().isoformat()
    state.pop("pending_idle_check", None)
    save_state(old_conv_id, state)


def main() -> int:
    parser = argparse.ArgumentParser(description="Antigravity 自动创建接力新窗口并归档旧窗口")
    parser.add_argument("--payload", required=True, help="交接包 Markdown 文件路径")
    parser.add_argument("--title", default="", help="可选：自定义新窗口标题")
    parser.add_argument("--model", default="", help="可选：指定新窗口模型 ID 或档位别名")
    parser.add_argument("--no-archive", action="store_true", help="本次不归档旧窗口")
    parser.add_argument("--dry-run", action="store_true", help="仅演练参数组装，不实际建窗或归档")
    args = parser.parse_args()

    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "")
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")
    old_cid = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "")
    env_pid = os.environ.get("ANTIGRAVITY_PROJECT_ID", "")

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

    # 1. 读取旧窗口信息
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

    # 2. 持久化归档一份交接包到本地 archives/
    archive_file_str = ""
    if cfg.get("keep_handoff_archives", True) and not args.dry_run:
        arch_dir = get_archive_dir()
        arch_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        arch_path = arch_dir / f"handoff_{ts}_{(old_cid or 'manual')[:8]}.md"
        arch_path.write_text(raw_payload, encoding="utf-8")
        archive_file_str = str(arch_path)

    full_prompt = wrap_handoff_prompt(raw_payload, old_cid, old_title, archive_file_str)

    # 3. 组装 CreateConversation 请求体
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
                    "prompt_chars": len(full_prompt),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    # 4. 调用 CreateConversation（若精确模型 ID 不被服务端接受，平滑回退到 "pro"）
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

    # 同步分组（如果旧窗口在自定义分组中）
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

    # 5. 按配置自动归档旧窗口
    archived_old = False
    archive_error = ""
    should_archive = bool(cfg.get("archive_old_conversation", True) and not args.no_archive and old_cid)
    if should_archive:
        old_tags = list(old_ann.get("tags") or [])
        if "auto-handed-off" not in old_tags:
            old_tags.append("auto-handed-off")
        try:
            call_rpc(
                addr,
                csrf,
                "UpdateConversation",
                {
                    "conversationId": old_cid,
                    "annotations": {
                        "archived": True,
                        "tags": old_tags,
                    },
                },
            )
            archived_old = True
        except Exception as e:
            archive_error = str(e)

    # 6. 写入防重入完成标记
    mark_state_done(old_cid, new_cid, new_title)

    out = {
        "ok": True,
        "old_conversation_id": old_cid,
        "new_conversation_id": new_cid,
        "new_title": new_title,
        "used_model": used_model,
        "archived_old": archived_old,
        "archive_error": archive_error,
        "archive_file": archive_file_str,
        "markdown_link": f"[👉 点击进入新接力窗口：{new_title}](conversation://{new_cid})",
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
