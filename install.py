#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Auto-Handoff 插件跨平台一键安装与自检器（install.py）
支持 Windows / macOS / Linux：
1. 将插件干净安装到 ~/.gemini/config/plugins/auto-handoff/（不污染全局 hooks.json）；
2. 自动把本机真实可用的 Python 解释器绝对路径写入插件 hooks.json（避开 Windows Store 假 python3 坑与 macOS GUI PATH 缺失问题）；
3. 支持交互式选择 Pro / 5x / 20x 三档预设（或通过 --preset 参数非交互安装），并将配置持久化到独立数据目录；
4. 自动执行一次语法与钩子自检，确保装完即稳。
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import subprocess
import sys

SRC_ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(SRC_ROOT / "scripts"))

from common import PRESETS, build_config_from_preset  # noqa: E402


def detect_safe_python_exe(executable: str | None = None) -> str:
    """
    获取适合写入 hooks.json 的安全 Python 解释器路径：
    - Windows 下若 resolve() 会穿透到受 ACL 保护的 Program Files\\WindowsApps（Microsoft Store 版 Python），
      则保留原始可执行入口路径，避免子进程报拒绝访问；
    - Unix 下保留 os.path.abspath 以兼容 Homebrew / pyenv / venv 软链接。
    """
    raw_exe = os.path.abspath(executable or sys.executable)
    if os.name == "nt":
        try:
            resolved = str(pathlib.Path(raw_exe).resolve())
            low = resolved.lower()
            if "windowsapps" in low and "program files" in low:
                return raw_exe
            return resolved
        except Exception:
            return raw_exe
    return raw_exe


def build_hook_command(python_exe: str) -> str:
    """
    生成绑定本机真实 Python 解释器的跨平台钩子执行命令。
    注意：Windows 的 `cmd /c` 遇到“开头和结尾同时带双引号且内部还有引号”的整行命令时，
    会强制剥掉首尾双引号导致带空格路径（如 C:\\Program Files\\Python312\\python.exe）直接断裂报错。
    相对路径 ./scripts/hook_guard.py 恒不含空格，不加尾引号即可 100% 免疫 cmd /c 剥引号陷阱。
    """
    if os.name == "nt":
        return f'"{python_exe}" -X utf8 ./scripts/hook_guard.py'
    return f'"{python_exe}" ./scripts/hook_guard.py'


def copy_plugin_files(src_root: pathlib.Path, dst_root: pathlib.Path) -> None:
    """将插件运行时必需文件复制到目标插件目录。"""
    if dst_root.exists():
        shutil.rmtree(dst_root)
    dst_root.mkdir(parents=True, exist_ok=True)

    for rel in ("plugin.json", "config.default.json", "README.md", "README_EN.md", "uninstall.py"):
        src_f = src_root / rel
        if src_f.exists():
            shutil.copy2(src_f, dst_root / rel)

    for folder in ("scripts", "skills"):
        src_d = src_root / folder
        if src_d.exists():
            shutil.copytree(
                src_d,
                dst_root / folder,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
            )


def write_runtime_hooks_json(dst_root: pathlib.Path, python_exe: str) -> None:
    cmd = build_hook_command(python_exe)
    hooks_obj = {
        "auto-handoff-guard": {
            "enabled": True,
            "PreInvocation": [
                {
                    "type": "command",
                    "command": cmd,
                    "timeout": 10,
                }
            ],
            "Stop": [
                {
                    "type": "command",
                    "command": cmd,
                    "timeout": 10,
                }
            ],
        }
    }
    (dst_root / "hooks.json").write_text(
        json.dumps(hooks_obj, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def choose_preset_interactive() -> str:
    print("\n请选择适合你的订阅档位预设（安装后随时可一句话让 AI 切换）：")
    print("  [1] Pro  极致省额档  — Gemini 120K/160K | Claude 75K/100K  | 冷窗 25/6分钟")
    print("  [2] 5x   均衡推荐档  — Gemini 150K/200K | Claude 90K/120K  | 冷窗 30/8分钟   (推荐)")
    print("  [3] 20x  宽松大窗档  — Gemini 220K/320K | Claude 120K/160K | 冷窗 30/10分钟")
    mapping = {"1": "pro", "pro": "pro", "2": "5x", "5x": "5x", "": "5x", "3": "20x", "20x": "20x"}
    while True:
        try:
            ans = input("\n请输入序号 [1/2/3，直接回车选 2]: ").strip().lower()
        except EOFError:
            return "5x"
        if ans in mapping:
            return mapping[ans]
        print("输入无效，请输入 1、2 或 3。")


def check_global_hook_conflict(config_root: pathlib.Path) -> bool:
    """检查全局 hooks.json 是否已有旧版同名钩子，仅提醒绝不擅自修改。"""
    global_hooks = config_root / "hooks.json"
    if not global_hooks.exists():
        return False
    try:
        data = json.loads(global_hooks.read_text(encoding="utf-8"))
        return isinstance(data, dict) and "auto-handoff-guard" in data
    except Exception:
        return False


def run_self_check(dst_root: pathlib.Path, data_dir: pathlib.Path, python_exe: str) -> None:
    """按 Antigravity 真实 shell 调用方式（Windows cmd /c、Unix sh -c）对 hooks.json 命令做端到端自检。"""
    env = os.environ.copy()
    env["PLUGIN_ROOT"] = str(dst_root)
    env["AUTO_HANDOFF_DATA_DIR"] = str(data_dir)
    hook_cmd = build_hook_command(python_exe)
    if os.name == "nt":
        # 严格还原 Win32 CreateProcess("cmd.exe /c " + command) 行为，真机验证含空格路径也能稳过
        proc = subprocess.run(
            "cmd.exe /c " + hook_cmd,
            input="{}",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(dst_root),
            env=env,
            timeout=10,
        )
    else:
        proc = subprocess.run(
            ["/bin/sh", "-c", hook_cmd],
            input="{}",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(dst_root),
            env=env,
            timeout=10,
        )
    if proc.returncode != 0 or proc.stdout.strip() != "{}":
        raise RuntimeError(f"钩子自检失败 (rc={proc.returncode}): stdout={proc.stdout!r} stderr={proc.stderr!r}")


def main() -> int:
    parser = argparse.ArgumentParser(description="安装 Antigravity Auto-Handoff 插件")
    parser.add_argument("--preset", choices=["pro", "5x", "20x"], default="", help="非交互直接指定预设档位")
    parser.add_argument("--config-root", default="", help="可选：自定义 ~/.gemini/config 根目录（用于沙箱测试）")
    parser.add_argument("--data-dir", default="", help="可选：自定义持久化数据目录")
    parser.add_argument("--force-config", action="store_true", help="即使已有 config.json 也覆盖为所选预设")
    args = parser.parse_args()

    if sys.version_info < (3, 9):
        print(f"[错误] 需要 Python 3.9 及以上版本，当前版本为 {sys.version.split()[0]}")
        return 1

    python_exe = detect_safe_python_exe()
    config_root = (
        pathlib.Path(args.config_root).expanduser().resolve()
        if args.config_root
        else (pathlib.Path.home() / ".gemini" / "config").resolve()
    )
    dst_root = config_root / "plugins" / "auto-handoff"
    data_dir = (
        pathlib.Path(args.data_dir).expanduser().resolve()
        if args.data_dir
        else (config_root / "auto-handoff-data").resolve()
    )

    try:
        plugin_ver = json.loads((SRC_ROOT / "plugin.json").read_text(encoding="utf-8")).get("version", "1.2.5")
    except Exception:
        plugin_ver = "1.2.5"

    print("============================================================")
    print(f"  Antigravity Auto-Handoff 插件一键安装程序 (v{plugin_ver})")
    print("  自动长窗监测 · 上次回复承接 · 🧊 冷窗打标 · 0-Token 秒拦 · 延迟归档")
    print("============================================================")
    print(f"Python 解释器 : {python_exe}")
    print(f"插件安装目录  : {dst_root}")
    print(f"数据持久化目录: {data_dir}")

    preset = args.preset or choose_preset_interactive()
    print(f"\n已选择预设: [{preset}] {PRESETS[preset]['label']}")

    # 1. 复制插件文件
    copy_plugin_files(SRC_ROOT, dst_root)
    # 2. 写入锁定本机 Python 路径的 hooks.json
    write_runtime_hooks_json(dst_root, python_exe)

    # 3. 写入或保留用户 config.json（仅首次安装或显式传入 --force-config 时覆写，升级绝不静默冲掉用户自定义配置）
    data_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = data_dir / "config.json"
    if not cfg_path.exists() or args.force_config:
        cfg_obj = build_config_from_preset(preset)
        cfg_path.write_text(json.dumps(cfg_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"[✓] 已写入配置预设 -> {cfg_path}")
    else:
        print(f"[i] 检测到已有配置文件，已保留你原有的个性化配置: {cfg_path}")
        print("    （若想按所选预设覆盖，请加参数 --force-config 重新运行，或在对话里让 AI 切换档位）")

    # 4. 运行自检
    run_self_check(dst_root, data_dir, python_exe)
    print("[✓] 钩子脚本自检通过（响应正常、0 报错）！")

    # 5. 检查是否与旧版全局 hooks.json 冲突
    if check_global_hook_conflict(config_root):
        print("\n[⚠️ 冲突提醒] 检测到你的全局 hooks.json 中已存在同名 `auto-handoff-guard` 项：")
        print(f"    {config_root / 'hooks.json'}")
        print("    为避免新旧两套钩子重复触发，请打开该文件移除旧项或将其 enabled 设为 false。")

    print("\n============================================================")
    print("🎉 安装完成！下一步：")
    print("  1. 重新打开或新建一个 Antigravity 对话即可自动生效；")
    print("  2. 在 Plugins 面板中随时可一键开启/关闭 `auto-handoff`；")
    print("  3. 平时直接对 AI 说「交接开新窗」或「切到 Pro 省额档」即可！")
    print("============================================================")
    return 0


if __name__ == "__main__":
    sys.exit(main())
