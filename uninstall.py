#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Auto-Handoff 插件一键卸载程序（uninstall.py）
默认移除 ~/.gemini/config/plugins/auto-handoff/ 插件本体，保留历史交接归档与配置；
传入 --purge 时一并清理持久化数据目录 ~/.gemini/config/auto-handoff-data/。
"""

from __future__ import annotations

import argparse
import pathlib
import shutil
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description="卸载 Antigravity Auto-Handoff 插件")
    parser.add_argument("--config-root", default="", help="可选：自定义 ~/.gemini/config 根目录")
    parser.add_argument("--data-dir", default="", help="可选：自定义持久化数据目录")
    parser.add_argument("--purge", action="store_true", help="一并删除配置文件、状态与历史交接归档")
    args = parser.parse_args()

    config_root = (
        pathlib.Path(args.config_root).expanduser().resolve()
        if args.config_root
        else (pathlib.Path.home() / ".gemini" / "config").resolve()
    )
    plugin_dir = config_root / "plugins" / "auto-handoff"
    data_dir = (
        pathlib.Path(args.data_dir).expanduser().resolve()
        if args.data_dir
        else (config_root / "auto-handoff-data").resolve()
    )

    removed_any = False
    if plugin_dir.exists():
        shutil.rmtree(plugin_dir)
        print(f"[✓] 已卸载插件目录: {plugin_dir}")
        removed_any = True
    else:
        print(f"[i] 未发现已安装插件目录: {plugin_dir}")

    if args.purge:
        if data_dir.exists():
            shutil.rmtree(data_dir)
            print(f"[✓] 已彻底清理配置与归档数据: {data_dir}")
            removed_any = True
    else:
        if data_dir.exists():
            print(f"[i] 已保留你的配置与历史交接归档: {data_dir}")
            print("    （如需彻底清空，请追加 --purge 参数重新运行）")

    if removed_any:
        print("\n卸载完成，下次新对话将不再加载 Auto-Handoff 插件。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
