#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Auto-Handoff 配置管理命令行（scripts/manage_config.py）
供用户或 Agent 通过自然语言指令实时查看状态、切换 Pro/5x/20x 预设、开关冷窗防烧额或微调阈值。
修改后下一次对话立即生效，无需重启 Antigravity。
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import (  # noqa: E402
    PRESETS,
    build_config_from_preset,
    get_config_path,
    get_data_dir,
    load_config,
    save_config,
)


def cmd_show() -> int:
    cfg = load_config()
    out = {
        "ok": True,
        "config_path": str(get_config_path()),
        "data_dir": str(get_data_dir()),
        "config": cfg,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_preset(name: str) -> int:
    key = name.strip().lower()
    if key not in PRESETS:
        print(json.dumps({"ok": False, "error": f"不支持的预设: {name}，可选: pro / 5x / 20x"}, ensure_ascii=False))
        return 1
    old_cfg = load_config()
    new_cfg = build_config_from_preset(key)
    # 保留用户之前的总开关和归档偏好
    new_cfg["enabled"] = old_cfg.get("enabled", True)
    new_cfg["archive_old_conversation"] = old_cfg.get("archive_old_conversation", True)
    new_cfg["archive_timing"] = old_cfg.get("archive_timing", "deferred")
    new_cfg["mode"] = old_cfg.get("mode", "hybrid")
    if "include_last_reply" in old_cfg:
        new_cfg["include_last_reply"] = old_cfg["include_last_reply"]
    if "last_reply_max_chars" in old_cfg:
        new_cfg["last_reply_max_chars"] = old_cfg["last_reply_max_chars"]
    if isinstance(old_cfg.get("idle_handoff"), dict) and "tag_cold_titles" in old_cfg["idle_handoff"]:
        new_cfg["idle_handoff"]["tag_cold_titles"] = old_cfg["idle_handoff"]["tag_cold_titles"]
    path = save_config(new_cfg)
    print(
        json.dumps(
            {
                "ok": True,
                "preset": key,
                "label": PRESETS[key]["label"],
                "config_path": str(path),
                "config": new_cfg,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_set(args: argparse.Namespace) -> int:
    cfg = load_config()
    changed: list[str] = []

    if args.enabled is not None:
        cfg["enabled"] = args.enabled == "true"
        changed.append(f"enabled={cfg['enabled']}")
    if args.mode:
        cfg["mode"] = args.mode
        changed.append(f"mode={args.mode}")
    if args.archive_old is not None:
        cfg["archive_old_conversation"] = args.archive_old == "true"
        changed.append(f"archive_old_conversation={cfg['archive_old_conversation']}")
    if args.archive_timing:
        cfg["archive_timing"] = args.archive_timing
        changed.append(f"archive_timing={args.archive_timing}")
    if args.gemini_soft:
        cfg["thresholds"]["gemini"]["soft"] = int(args.gemini_soft)
        cfg["preset"] = "custom"
        changed.append(f"gemini.soft={args.gemini_soft}")
    if args.gemini_hard:
        cfg["thresholds"]["gemini"]["hard"] = int(args.gemini_hard)
        cfg["preset"] = "custom"
        changed.append(f"gemini.hard={args.gemini_hard}")
    if args.claude_soft:
        cfg["thresholds"]["claude"]["soft"] = int(args.claude_soft)
        cfg["preset"] = "custom"
        changed.append(f"claude.soft={args.claude_soft}")
    if args.claude_hard:
        cfg["thresholds"]["claude"]["hard"] = int(args.claude_hard)
        cfg["preset"] = "custom"
        changed.append(f"claude.hard={args.claude_hard}")
    if args.idle_enabled is not None:
        cfg["idle_handoff"]["enabled"] = args.idle_enabled == "true"
        changed.append(f"idle_handoff.enabled={cfg['idle_handoff']['enabled']}")
    if args.idle_mode:
        cfg["idle_handoff"]["mode"] = args.idle_mode
        changed.append(f"idle_handoff.mode={args.idle_mode}")
    if args.idle_require_miss is not None:
        cfg["idle_handoff"]["require_cache_miss"] = args.idle_require_miss == "true"
        changed.append(f"idle_handoff.require_cache_miss={cfg['idle_handoff']['require_cache_miss']}")
    if args.tag_cold_titles is not None:
        cfg["idle_handoff"]["tag_cold_titles"] = args.tag_cold_titles == "true"
        changed.append(f"idle_handoff.tag_cold_titles={cfg['idle_handoff']['tag_cold_titles']}")
    if args.include_last_reply is not None:
        cfg["include_last_reply"] = args.include_last_reply == "true"
        changed.append(f"include_last_reply={cfg['include_last_reply']}")
    if args.idle_gemini_min:
        cfg["idle_handoff"]["min_idle_minutes"]["gemini"] = int(args.idle_gemini_min)
        cfg["preset"] = "custom"
        changed.append(f"idle.gemini_min={args.idle_gemini_min}")
    if args.idle_claude_min:
        cfg["idle_handoff"]["min_idle_minutes"]["claude"] = int(args.idle_claude_min)
        cfg["preset"] = "custom"
        changed.append(f"idle.claude_min={args.idle_claude_min}")
    if args.cold_block_gemini_min:
        cfg["idle_handoff"]["cold_block_min_idle_minutes"]["gemini"] = int(args.cold_block_gemini_min)
        cfg["preset"] = "custom"
        changed.append(f"cold_block.gemini_min={args.cold_block_gemini_min}")
    if args.cold_block_claude_min:
        cfg["idle_handoff"]["cold_block_min_idle_minutes"]["claude"] = int(args.cold_block_claude_min)
        cfg["preset"] = "custom"
        changed.append(f"cold_block.claude_min={args.cold_block_claude_min}")

    path = save_config(cfg)
    print(
        json.dumps(
            {
                "ok": True,
                "changed": changed,
                "config_path": str(path),
                "config": cfg,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="管理 Auto-Handoff 插件配置")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("show", help="查看当前配置与数据路径")

    p_pre = sub.add_parser("preset", help="一键切换订阅档位预设")
    p_pre.add_argument("name", choices=["pro", "5x", "20x"], help="预设名称")

    p_set = sub.add_parser("set", help="按项修改具体参数")
    p_set.add_argument("--enabled", choices=["true", "false"])
    p_set.add_argument("--mode", choices=["hybrid", "remind", "auto"])
    p_set.add_argument("--archive-old", choices=["true", "false"])
    p_set.add_argument("--archive-timing", choices=["deferred", "immediate"])
    p_set.add_argument("--gemini-soft", type=int)
    p_set.add_argument("--gemini-hard", type=int)
    p_set.add_argument("--claude-soft", type=int)
    p_set.add_argument("--claude-hard", type=int)
    p_set.add_argument("--idle-enabled", choices=["true", "false"])
    p_set.add_argument("--idle-mode", choices=["after_warmup", "remind_only", "cold_block"])
    p_set.add_argument("--idle-require-miss", choices=["true", "false"])
    p_set.add_argument("--tag-cold-titles", choices=["true", "false"])
    p_set.add_argument("--include-last-reply", choices=["true", "false"])
    p_set.add_argument("--idle-gemini-min", type=int)
    p_set.add_argument("--idle-claude-min", type=int)
    p_set.add_argument("--cold-block-gemini-min", type=int)
    p_set.add_argument("--cold-block-claude-min", type=int)

    args = parser.parse_args()
    if args.cmd == "show":
        return cmd_show()
    if args.cmd == "preset":
        return cmd_preset(args.name)
    if args.cmd == "set":
        return cmd_set(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
