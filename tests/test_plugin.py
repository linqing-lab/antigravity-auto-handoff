#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Auto-Handoff 插件全量自动化单元测试套件（tests/test_plugin.py）v1.2.0
覆盖：
1. 三档订阅预设（默认 cold_block + deferred 延迟安全归档）与 manage_config CLI；
2. 子代理 / Swarm Worker 纯本地 0ms 识别与跳过；
3. 长窗软警戒提醒与频控；
4. 长窗硬红线自动触发与 4 重防死循环熔断；
5. 半凉区间冷窗防烧额（小窗不触发 / 缓存真跌穿触发 / 缓存仍热不误杀 / remind_only）；
6. handoff_create 标题递增与 --dry-run（含 deferred / immediate 策略）；
7. install.py 与 uninstall.py 全沙箱安装/自检/冲突提醒/保留与彻底卸载；
8. 冷窗雷达扫描与 0-Token 离线榨汁；
9. 默认 cold_block 0-Token 扣费前拦截（2 行极简 user_markdown + 存字至 latest_blocked + 逃生阀 + --latest 救援）；
10. 延迟安全归档全闭环（已交接旧窗误发 0-Token 引流 + 切进新窗自动静默归档旧窗 + 短语自动带入旧窗原话）。
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

PLUGIN_DIR = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PLUGIN_DIR / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import common  # noqa: E402
import handoff_create  # noqa: E402


def write_transcript(path: pathlib.Path, first_line: dict, planner_steps: list[dict]) -> None:
    lines = [json.dumps(first_line, ensure_ascii=False)]
    for s in planner_steps:
        obj = {"type": "PLANNER_RESPONSE"}
        obj.update(s)
        lines.append(json.dumps(obj, ensure_ascii=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_hook(payload: dict, data_dir: pathlib.Path, now_iso: str = "", brain_dir: pathlib.Path | None = None) -> dict:
    env = os.environ.copy()
    env["PLUGIN_ROOT"] = str(PLUGIN_DIR)
    env["AUTO_HANDOFF_DATA_DIR"] = str(data_dir)
    if brain_dir is not None:
        env["AUTO_HANDOFF_BRAIN_DIR"] = str(brain_dir)
    else:
        empty_brain = data_dir / "_sandbox_brain"
        empty_brain.mkdir(parents=True, exist_ok=True)
        env["AUTO_HANDOFF_BRAIN_DIR"] = str(empty_brain)
    env.pop("ANTIGRAVITY_LS_ADDRESS", None)
    env.pop("ANTIGRAVITY_CSRF_TOKEN", None)
    if now_iso:
        env["AUTO_HANDOFF_NOW_ISO"] = now_iso
    cmd = [sys.executable, "-X", "utf8", str(SCRIPTS_DIR / "hook_guard.py")] if os.name == "nt" else [sys.executable, str(SCRIPTS_DIR / "hook_guard.py")]
    proc = subprocess.run(
        cmd,
        input=json.dumps(payload, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=15,
    )
    assert proc.returncode == 0, f"hook_guard rc={proc.returncode} stderr={proc.stderr}"
    return json.loads(proc.stdout.strip() or "{}")


def run_manage(args: list[str], data_dir: pathlib.Path) -> dict:
    env = os.environ.copy()
    env["PLUGIN_ROOT"] = str(PLUGIN_DIR)
    env["AUTO_HANDOFF_DATA_DIR"] = str(data_dir)
    cmd = [sys.executable, "-X", "utf8", str(SCRIPTS_DIR / "manage_config.py"), *args] if os.name == "nt" else [sys.executable, str(SCRIPTS_DIR / "manage_config.py"), *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=env, timeout=15)
    assert proc.returncode == 0, f"manage_config failed: {proc.stdout} {proc.stderr}"
    return json.loads(proc.stdout)


class AutoHandoffPluginTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.data_dir = self.root / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.transcript = self.root / "transcript.jsonl"
        self.artifact_dir = self.root / "artifacts"
        self.artifact_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_01_presets_and_manage_config(self) -> None:
        r_pro = run_manage(["preset", "pro"], self.data_dir)
        self.assertEqual(r_pro["config"]["thresholds"]["gemini"]["hard"], 160000)
        self.assertEqual(r_pro["config"]["thresholds"]["claude"]["hard"], 100000)
        self.assertEqual(r_pro["config"]["idle_handoff"]["mode"], "cold_block")
        self.assertEqual(r_pro["config"]["archive_timing"], "deferred")

        r_20x = run_manage(["preset", "20x"], self.data_dir)
        self.assertEqual(r_20x["config"]["thresholds"]["gemini"]["hard"], 320000)
        self.assertEqual(r_20x["config"]["idle_handoff"]["mode"], "cold_block")

        r_set = run_manage(["set", "--idle-mode", "remind_only", "--archive-timing", "immediate", "--gemini-hard", "185000"], self.data_dir)
        self.assertEqual(r_set["config"]["idle_handoff"]["mode"], "remind_only")
        self.assertEqual(r_set["config"]["archive_timing"], "immediate")
        self.assertEqual(r_set["config"]["thresholds"]["gemini"]["hard"], 185000)
        self.assertEqual(r_set["config"]["preset"], "custom")

        # 回归测试：PLUGIN_DATA 不覆盖统一数据目录
        old_pd = os.environ.get("PLUGIN_DATA")
        old_ad = os.environ.get("AUTO_HANDOFF_DATA_DIR")
        try:
            os.environ["PLUGIN_DATA"] = str(self.root / "empty_plugin_data")
            os.environ.pop("AUTO_HANDOFF_DATA_DIR", None)
            self.assertEqual(common.get_data_dir(), (pathlib.Path.home() / ".gemini" / "config" / "auto-handoff-data").resolve())
        finally:
            if old_pd is None:
                os.environ.pop("PLUGIN_DATA", None)
            else:
                os.environ["PLUGIN_DATA"] = old_pd
            if old_ad is not None:
                os.environ["AUTO_HANDOFF_DATA_DIR"] = old_ad

    def test_02_subagent_skipped_zero_ms(self) -> None:
        write_transcript(
            self.transcript,
            {"source": "SYSTEM", "type": "SYSTEM_MESSAGE"},
            [{"model": "gemini-4-neon-xhigh", "input_tokens": 5000, "cache_read_tokens": 395000, "output_tokens": 1000, "step_index": 10, "timestamp": "2026-12-01T10:00:00Z"}],
        )
        base = {
            "conversationId": "sub-conv-001",
            "transcriptPath": str(self.transcript),
            "artifactDirectoryPath": str(self.artifact_dir),
        }
        res_pre = run_hook({**base, "hookEventName": "PreInvocation"}, self.data_dir, "2026-12-01T10:01:00Z")
        res_stop = run_hook({**base, "hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "fullyIdle": True}, self.data_dir, "2026-12-01T10:01:00Z")
        self.assertEqual(res_pre, {})
        self.assertEqual(res_stop, {})

    def test_03_soft_notice_and_repeat_throttle(self) -> None:
        run_manage(["preset", "5x"], self.data_dir)
        base = {
            "conversationId": "main-conv-soft",
            "transcriptPath": str(self.transcript),
            "artifactDirectoryPath": str(self.artifact_dir),
            "hookEventName": "PreInvocation",
        }
        write_transcript(
            self.transcript,
            {"source": "USER_EXPLICIT", "type": "USER_INPUT"},
            [{"model": "gemini-4-neon-xhigh", "input_tokens": 2000, "cache_read_tokens": 118000, "output_tokens": 500, "step_index": 5, "timestamp": "2026-12-01T10:00:00Z"}],
        )
        self.assertEqual(run_hook(base, self.data_dir, "2026-12-01T10:02:00Z"), {})

        write_transcript(
            self.transcript,
            {"source": "USER_EXPLICIT", "type": "USER_INPUT"},
            [{"model": "gemini-4-neon-xhigh", "input_tokens": 2000, "cache_read_tokens": 153000, "output_tokens": 500, "step_index": 6, "timestamp": "2026-12-01T10:03:00Z"}],
        )
        r1 = run_hook(base, self.data_dir, "2026-12-01T10:04:00Z")
        self.assertIn("injectSteps", r1)
        self.assertIn("📏 水位", r1["injectSteps"][0]["systemMessage"]["systemMessage"])

        write_transcript(
            self.transcript,
            {"source": "USER_EXPLICIT", "type": "USER_INPUT"},
            [{"model": "gemini-4-neon-xhigh", "input_tokens": 2000, "cache_read_tokens": 173000, "output_tokens": 500, "step_index": 7, "timestamp": "2026-12-01T10:05:00Z"}],
        )
        self.assertEqual(run_hook(base, self.data_dir, "2026-12-01T10:06:00Z"), {})

    def test_04_hard_limit_and_four_safety_fuses(self) -> None:
        run_manage(["preset", "5x"], self.data_dir)
        write_transcript(
            self.transcript,
            {"source": "USER_EXPLICIT", "type": "USER_INPUT"},
            [{"model": "gemini-4-neon-xhigh", "input_tokens": 3000, "cache_read_tokens": 205000, "output_tokens": 1000, "step_index": 20, "timestamp": "2026-12-01T10:10:00Z"}],
        )
        base = {
            "conversationId": "main-conv-hard",
            "transcriptPath": str(self.transcript),
            "artifactDirectoryPath": str(self.artifact_dir),
            "hookEventName": "Stop",
        }
        self.assertEqual(run_hook({**base, "terminationReason": "USER_CANCELED", "fullyIdle": True}, self.data_dir), {})
        self.assertEqual(run_hook({**base, "terminationReason": "NO_TOOL_CALL", "fullyIdle": False}, self.data_dir), {})
        self.assertEqual(run_hook({**base, "terminationReason": "NO_TOOL_CALL", "fullyIdle": True, "continuationActive": True}, self.data_dir), {})

        res = run_hook({**base, "terminationReason": "NO_TOOL_CALL", "fullyIdle": True, "continuationActive": False}, self.data_dir)
        self.assertEqual(res.get("decision"), "continue")
        self.assertIn("[AUTO-HANDOFF 硬红线已触发]", res.get("reason", ""))
        self.assertIn("切入新窗后将自动静默归档本窗", res.get("reason", ""))

        res_again = run_hook({**base, "terminationReason": "NO_TOOL_CALL", "fullyIdle": True, "continuationActive": False}, self.data_dir)
        self.assertEqual(res_again, {})

    def test_05_semi_cold_cache_miss_vs_warm_cache(self) -> None:
        run_manage(["preset", "5x"], self.data_dir)  # Gemini min_idle=30m, cold_block=60m, min_tokens=100K

        # 5A: 小窗 40K 闲置 3 小时 -> 不折腾
        write_transcript(
            self.transcript,
            {"source": "USER_EXPLICIT", "type": "USER_INPUT"},
            [{"model": "gemini-4-neon-xhigh", "input_tokens": 2000, "cache_read_tokens": 38000, "output_tokens": 500, "step_index": 3, "timestamp": "2026-12-01T08:00:00Z"}],
        )
        r_small = run_hook(
            {"conversationId": "idle-small", "transcriptPath": str(self.transcript), "hookEventName": "PreInvocation"},
            self.data_dir,
            "2026-12-01T11:00:00Z",
        )
        self.assertEqual(r_small, {})

        # 5B: 半凉区间（45 分钟，介于 30m~60m）不拦截，首步实测缓存跌穿 (Hit=0%) -> 触发趁热交接
        steps_5b = [
            {"model": "gemini-4-neon-xhigh", "input_tokens": 2000, "cache_read_tokens": 128000, "output_tokens": 500, "step_index": 10, "timestamp": "2026-12-01T08:00:00Z"},
        ]
        write_transcript(self.transcript, {"source": "USER_EXPLICIT", "type": "USER_INPUT"}, steps_5b)
        pre_5b = run_hook(
            {"conversationId": "idle-miss", "transcriptPath": str(self.transcript), "hookEventName": "PreInvocation"},
            self.data_dir,
            "2026-12-01T08:45:00Z",
        )
        self.assertNotEqual(pre_5b.get("terminationBehavior"), "terminate")
        self.assertIn("🧊 已闲置", pre_5b["injectSteps"][0]["systemMessage"]["systemMessage"])

        steps_5b.extend([
            {"model": "gemini-4-neon-xhigh", "input_tokens": 132000, "cache_read_tokens": 0, "output_tokens": 400, "step_index": 11, "timestamp": "2026-12-01T08:45:10Z"},
            {"model": "gemini-4-neon-xhigh", "input_tokens": 1500, "cache_read_tokens": 133000, "output_tokens": 600, "step_index": 12, "timestamp": "2026-12-01T08:45:25Z"},
        ])
        write_transcript(self.transcript, {"source": "USER_EXPLICIT", "type": "USER_INPUT"}, steps_5b)
        stop_5b = run_hook(
            {
                "conversationId": "idle-miss",
                "transcriptPath": str(self.transcript),
                "artifactDirectoryPath": str(self.artifact_dir),
                "hookEventName": "Stop",
                "terminationReason": "NO_TOOL_CALL",
                "fullyIdle": True,
            },
            self.data_dir,
            "2026-12-01T08:45:30Z",
        )
        self.assertEqual(stop_5b.get("decision"), "continue")
        self.assertIn("[AUTO-HANDOFF 冷窗防烧额已触发]", stop_5b.get("reason", ""))

        # 5C: 半凉区间 50 分钟但缓存仍命中 98.5% -> 绝不误杀
        steps_5c = [
            {"model": "gemini-4-neon-xhigh", "input_tokens": 2000, "cache_read_tokens": 128000, "output_tokens": 500, "step_index": 10, "timestamp": "2026-12-01T08:00:00Z"},
        ]
        write_transcript(self.transcript, {"source": "USER_EXPLICIT", "type": "USER_INPUT"}, steps_5c)
        run_hook(
            {"conversationId": "idle-warm", "transcriptPath": str(self.transcript), "hookEventName": "PreInvocation"},
            self.data_dir,
            "2026-12-01T08:50:00Z",
        )
        steps_5c.append(
            {"model": "gemini-4-neon-xhigh", "input_tokens": 2000, "cache_read_tokens": 130000, "output_tokens": 400, "step_index": 11, "timestamp": "2026-12-01T08:50:10Z"}
        )
        write_transcript(self.transcript, {"source": "USER_EXPLICIT", "type": "USER_INPUT"}, steps_5c)
        stop_5c = run_hook(
            {
                "conversationId": "idle-warm",
                "transcriptPath": str(self.transcript),
                "hookEventName": "Stop",
                "terminationReason": "NO_TOOL_CALL",
                "fullyIdle": True,
            },
            self.data_dir,
            "2026-12-01T08:50:15Z",
        )
        self.assertEqual(stop_5c, {})

        # 5D: remind_only 模式只提醒不拦截不自动切
        run_manage(["set", "--idle-mode", "remind_only"], self.data_dir)
        steps_5d = [
            {"model": "gemini-4-neon-xhigh", "input_tokens": 2000, "cache_read_tokens": 128000, "output_tokens": 500, "step_index": 10, "timestamp": "2026-12-01T08:00:00Z"},
        ]
        write_transcript(self.transcript, {"source": "USER_EXPLICIT", "type": "USER_INPUT"}, steps_5d)
        pre_5d = run_hook(
            {"conversationId": "idle-remind", "transcriptPath": str(self.transcript), "hookEventName": "PreInvocation"},
            self.data_dir,
            "2026-12-01T10:00:00Z",
        )
        self.assertNotEqual(pre_5d.get("terminationBehavior"), "terminate")
        self.assertIn("交接开新窗", pre_5d["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_06_handoff_title_and_dry_run(self) -> None:
        self.assertEqual(handoff_create.build_next_title("前端重构", ""), "前端重构 · 接力 #2")
        self.assertEqual(handoff_create.build_next_title("前端重构 · 接力 #2", ""), "前端重构 · 接力 #3")
        self.assertEqual(handoff_create.build_next_title("🧊 前端重构", ""), "前端重构 · 接力 #2")
        self.assertEqual(common.strip_cold_prefix("🧊 🧊 烟草海淘对比"), "烟草海淘对比")

        payload_md = self.root / "payload.md"
        payload_md.write_text("# 交接包\n测试内容\n", encoding="utf-8")
        env = os.environ.copy()
        env["AUTO_HANDOFF_DATA_DIR"] = str(self.data_dir)
        cmd = [sys.executable, "-X", "utf8", str(SCRIPTS_DIR / "handoff_create.py"), "--payload", str(payload_md), "--dry-run"] if os.name == "nt" else [sys.executable, str(SCRIPTS_DIR / "handoff_create.py"), "--payload", str(payload_md), "--dry-run"]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=env, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["archive_timing"], "deferred")

    def test_07_install_and_uninstall_sandbox(self) -> None:
        fake_cfg_root = self.root / "fake_gemini_config"
        fake_cfg_root.mkdir(parents=True, exist_ok=True)
        old_hooks = {"auto-handoff-guard": {"enabled": True}}
        (fake_cfg_root / "hooks.json").write_text(json.dumps(old_hooks), encoding="utf-8")

        cmd_inst = [sys.executable, str(PLUGIN_DIR / "install.py"), "--preset", "pro", "--config-root", str(fake_cfg_root)]
        p1 = subprocess.run(cmd_inst, capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
        self.assertIn("冲突提醒", p1.stdout)
        self.assertEqual(json.loads((fake_cfg_root / "hooks.json").read_text(encoding="utf-8")), old_hooks)

        installed_dir = fake_cfg_root / "plugins" / "auto-handoff"
        data_dir = fake_cfg_root / "auto-handoff-data"
        installed_cfg = json.loads((data_dir / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(installed_cfg["preset"], "pro")
        self.assertEqual(installed_cfg["idle_handoff"]["mode"], "cold_block")
        self.assertEqual(installed_cfg["archive_timing"], "deferred")

        cmd_un = [sys.executable, str(installed_dir / "uninstall.py"), "--config-root", str(fake_cfg_root)]
        p2 = subprocess.run(cmd_un, capture_output=True, text=True, encoding="utf-8", timeout=15)
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
        self.assertFalse(installed_dir.exists())
        self.assertTrue((data_dir / "config.json").exists())

        cmd_purge = [sys.executable, str(PLUGIN_DIR / "uninstall.py"), "--config-root", str(fake_cfg_root), "--purge"]
        p3 = subprocess.run(cmd_purge, capture_output=True, text=True, encoding="utf-8", timeout=15)
        self.assertEqual(p3.returncode, 0, p3.stdout + p3.stderr)
        self.assertFalse(data_dir.exists())

    def test_08_cold_rescue_scan_and_distill(self) -> None:
        run_manage(["preset", "5x"], self.data_dir)
        fake_brain = self.root / "brain"
        cid_cold = "11111111-2222-3333-4444-555555555555"
        cid_sub = "99999999-2222-3333-4444-555555555555"

        tp_cold = fake_brain / cid_cold / ".system_generated" / "logs" / "transcript.jsonl"
        tp_cold.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            json.dumps({"source": "USER_EXPLICIT", "type": "USER_INPUT", "step_index": 1, "created_at": "2026-12-01T08:00:00Z", "content": "<USER_REQUEST>帮我重构支付模块的超时重试逻辑</USER_REQUEST>"}, ensure_ascii=False),
            json.dumps({
                "type": "PLANNER_RESPONSE",
                "step_index": 2,
                "created_at": "2026-12-01T08:01:00Z",
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 5000,
                "cache_read_tokens": 275000,
                "output_tokens": 800,
                "thinking": "冗长思考内容" * 500,
                "tool_calls": [{"name": "edit_file", "args": {"Path": "/project/src/payment_retry.py"}}],
                "content": "已完成支付模块指数退避重试核心重构，下一步待补单元测试。",
            }, ensure_ascii=False),
        ]
        tp_cold.write_text("\n".join(lines) + "\n", encoding="utf-8")

        tp_sub = fake_brain / cid_sub / ".system_generated" / "logs" / "transcript.jsonl"
        tp_sub.parent.mkdir(parents=True, exist_ok=True)
        write_transcript(
            tp_sub,
            {"source": "SYSTEM", "type": "SYSTEM_MESSAGE"},
            [{"model": "gemini-4-neon-xhigh", "input_tokens": 5000, "cache_read_tokens": 295000, "output_tokens": 500, "step_index": 3, "created_at": "2026-12-01T08:00:00Z"}],
        )

        env = os.environ.copy()
        env["AUTO_HANDOFF_DATA_DIR"] = str(self.data_dir)
        env["AUTO_HANDOFF_BRAIN_DIR"] = str(fake_brain)
        env["AUTO_HANDOFF_NOW_ISO"] = "2026-12-01T10:30:00Z"
        env.pop("ANTIGRAVITY_LS_ADDRESS", None)
        env.pop("ANTIGRAVITY_CSRF_TOKEN", None)

        cmd_scan = [sys.executable, "-X", "utf8", str(SCRIPTS_DIR / "cold_rescue.py"), "scan"] if os.name == "nt" else [sys.executable, str(SCRIPTS_DIR / "cold_rescue.py"), "scan"]
        ps = subprocess.run(cmd_scan, capture_output=True, text=True, encoding="utf-8", env=env, timeout=15)
        self.assertEqual(ps.returncode, 0, ps.stdout + ps.stderr)
        scan_res = json.loads(ps.stdout)
        self.assertEqual(scan_res["count"], 1)
        self.assertEqual(scan_res["cold_windows"][0]["conversation_id"], cid_cold)
        self.assertEqual(scan_res["cold_windows"][0]["risk"], "HIGH")

        cmd_dist = [sys.executable, "-X", "utf8", str(SCRIPTS_DIR / "cold_rescue.py"), "distill", "--conv", cid_cold[:8], "--pending-input", "现在帮我补全支付重试单测"] if os.name == "nt" else [sys.executable, str(SCRIPTS_DIR / "cold_rescue.py"), "distill", "--conv", cid_cold[:8], "--pending-input", "现在帮我补全支付重试单测"]
        pd = subprocess.run(cmd_dist, capture_output=True, text=True, encoding="utf-8", env=env, timeout=15)
        self.assertEqual(pd.returncode, 0, pd.stdout + pd.stderr)
        dist_res = json.loads(pd.stdout)
        self.assertTrue(dist_res["ok"])
        self.assertGreater(dist_res["approx_reduction_pct"], 90.0)

    def test_09_default_cold_block_short_markdown_and_latest_rescue(self) -> None:
        run_manage(["preset", "5x"], self.data_dir)  # v1.2.0 默认就是 cold_block!

        steps = [
            {"model": "gemini-4-neon-xhigh", "input_tokens": 3000, "cache_read_tokens": 177000, "output_tokens": 500, "step_index": 15, "timestamp": "2026-12-01T08:00:00Z", "content": "已完成接口联调。"},
        ]
        write_transcript(self.transcript, {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "帮我联调接口"}, steps)

        payload = {
            "conversationId": "cold-block-conv-01",
            "transcriptPath": str(self.transcript),
            "hookEventName": "PreInvocation",
            "lastUserInput": "帮我继续改下一接口并加上限流",
        }
        # 第 1 次发消息（闲置 2 小时 >= 60 分钟）：0-Token 拦截 + 官方 errorMessage 极简 2 行 + 自动存字到 latest_blocked.json
        r1 = run_hook(payload, self.data_dir, "2026-12-01T10:00:00Z")
        self.assertEqual(r1.get("terminationBehavior"), "terminate")
        err_msg = r1["injectSteps"][0]["errorMessage"]["userMessage"]
        self.assertEqual(len(err_msg.splitlines()), 2)
        self.assertIn("冷窗拦截", err_msg)
        self.assertIn("救援冷窗", err_msg)

        # 验证 cold_rescue.py rescue --latest --dry-run 自动识别被拦冷窗并带走用户原话
        env = os.environ.copy()
        env["AUTO_HANDOFF_DATA_DIR"] = str(self.data_dir)
        env.pop("ANTIGRAVITY_LS_ADDRESS", None)
        env.pop("ANTIGRAVITY_CSRF_TOKEN", None)
        cmd_res = [sys.executable, "-X", "utf8", str(SCRIPTS_DIR / "cold_rescue.py"), "rescue", "--latest", "--dry-run"] if os.name == "nt" else [sys.executable, str(SCRIPTS_DIR / "cold_rescue.py"), "rescue", "--latest", "--dry-run"]
        pr = subprocess.run(cmd_res, capture_output=True, text=True, encoding="utf-8", env=env, timeout=15)
        self.assertEqual(pr.returncode, 0, pr.stdout + pr.stderr)
        res_data = json.loads(pr.stdout)
        self.assertTrue(res_data["ok"])
        self.assertEqual(res_data["old_conversation_id"], "cold-block-conv-01")
        self.assertTrue(res_data["pending_input_carried"])
        self.assertIn("帮我继续改下一接口并加上限流", pathlib.Path(res_data["rescue_file"]).read_text(encoding="utf-8"))

        # 第 2 次在同一 step_index 重发：逃生阀自动放行
        r2 = run_hook(payload, self.data_dir, "2026-12-01T10:00:15Z")
        self.assertNotEqual(r2.get("terminationBehavior"), "terminate")
        self.assertIn("🧊 已闲置", r2["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_10_deferred_archive_and_handed_off_redirect_carryover(self) -> None:
        run_manage(["preset", "20x"], self.data_dir)
        old_cid = "old-conv-11111111"
        new_cid = "new-conv-22222222"

        # 模拟旧窗已完成交接（deferred 模式暂未归档）并登记了新窗的 pending_archive_parent
        old_tp = self.root / "old_transcript.jsonl"
        old_lines = [
            json.dumps({"source": "USER_EXPLICIT", "type": "USER_INPUT", "step_index": 29}, ensure_ascii=False),
            json.dumps({"type": "PLANNER_RESPONSE", "model": "gemini-4-neon-xhigh", "input_tokens": 5000, "cache_read_tokens": 320000, "output_tokens": 600, "step_index": 30, "timestamp": "2026-12-01T10:00:00Z"}, ensure_ascii=False),
        ]
        old_tp.write_text("\n".join(old_lines) + "\n", encoding="utf-8")
        new_tp = self.root / "new_transcript.jsonl"
        write_transcript(
            new_tp,
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "step_index": 1},
            [{"model": "gemini-4-neon-xhigh", "input_tokens": 18000, "cache_read_tokens": 0, "output_tokens": 300, "step_index": 2, "timestamp": "2026-12-01T10:00:20Z"}],
        )

        old_env = os.environ.get("AUTO_HANDOFF_DATA_DIR")
        os.environ["AUTO_HANDOFF_DATA_DIR"] = str(self.data_dir)
        try:
            handoff_create.mark_state_done(old_cid, new_cid, "系统维护 · 接力 #2", old_title="系统维护", archived_done=False, last_user_step=29)
            handoff_create.mark_new_window_parent(new_cid, old_cid, "系统维护")
            common.enqueue_pending_archive(old_cid, new_cid, "系统维护 · 接力 #2")
        finally:
            if old_env is None:
                os.environ.pop("AUTO_HANDOFF_DATA_DIR", None)
            else:
                os.environ["AUTO_HANDOFF_DATA_DIR"] = old_env

        # 10A-0: 交接完成当轮汇报尾步（无更新 USER_INPUT）绝不误拦
        r_tail = run_hook(
            {
                "conversationId": old_cid,
                "transcriptPath": str(old_tp),
                "hookEventName": "PreInvocation",
                "lastUserInput": "旧消息",
            },
            self.data_dir,
            "2026-12-01T10:00:30Z",
        )
        self.assertEqual(r_tail, {})

        # 10A-1: 过渡期用户手快在旧窗发了新消息（step=31 > 29） -> 0-Token 拦截并暂存原话
        old_lines.append(json.dumps({"source": "USER_EXPLICIT", "type": "USER_INPUT", "step_index": 31, "content": "帮我顺便检查一下 C 盘剩余空间和 Docker 镜像"}, ensure_ascii=False))
        old_tp.write_text("\n".join(old_lines) + "\n", encoding="utf-8")
        r_old = run_hook(
            {
                "conversationId": old_cid,
                "transcriptPath": str(old_tp),
                "hookEventName": "PreInvocation",
                "lastUserInput": "帮我顺便检查一下 C 盘剩余空间和 Docker 镜像",
            },
            self.data_dir,
            "2026-12-01T10:01:00Z",
        )
        self.assertEqual(r_old.get("terminationBehavior"), "terminate")
        err_old = r_old["injectSteps"][0]["errorMessage"]["userMessage"]
        self.assertIn("系统维护 · 接力 #2", err_old)
        self.assertIn("本窗已交接", err_old)

        # 10B: 用户点进新窗发 2 字「继续」 -> 同时触发两件事：
        #      (1) 自动派发静默归档旧窗命令 --archive-pending --target old_cid
        #      (2) 自动把刚才在旧窗被拦的话完整带入新窗上下文
        r_new = run_hook(
            {
                "conversationId": new_cid,
                "transcriptPath": str(new_tp),
                "hookEventName": "PreInvocation",
                "lastUserInput": "继续",
            },
            self.data_dir,
            "2026-12-01T10:01:20Z",
        )
        self.assertNotEqual(r_new.get("terminationBehavior"), "terminate")
        sys_txt = r_new["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn(f"--archive-pending --target {old_cid}", sys_txt)
        self.assertIn("帮我顺便检查一下 C 盘剩余空间和 Docker 镜像", sys_txt)

        # 10C: 新窗下一轮不会重复注入静默归档指令
        r_new_2 = run_hook(
            {
                "conversationId": new_cid,
                "transcriptPath": str(new_tp),
                "hookEventName": "PreInvocation",
                "lastUserInput": "好的收到",
            },
            self.data_dir,
            "2026-12-01T10:02:00Z",
        )
        self.assertEqual(r_new_2, {})

    def test_11_carry_last_substantive_reply_to_new_window(self) -> None:
        # 11A: Stop 钩子触发后存在过渡语，必须精准跳过 SYSTEM_MESSAGE([AUTO-HANDOFF) 之后的过渡语，直取真正的上一轮完整答复
        fake_brain = self.root / "brain_v122"
        cid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        logs_dir = fake_brain / cid / ".system_generated" / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        full_tp = logs_dir / "transcript_full.jsonl"
        compact_tp = logs_dir / "transcript.jsonl"
        full_lines = [
            json.dumps({"source": "USER_EXPLICIT", "type": "USER_INPUT", "step_index": 1, "content": "<USER_REQUEST>为什么渲染这么慢</USER_REQUEST>"}, ensure_ascii=False),
            json.dumps({
                "type": "PLANNER_RESPONSE",
                "step_index": 2,
                "created_at": "2026-12-01T15:39:09Z",
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 5000,
                "cache_read_tokens": 330000,
                "output_tokens": 600,
                "content": "定位到 3 个拖慢点：\n1. 没开注意力加速；\n2. 默认 124 帧偏满；\n3. 80GB 显卡白开了 CPU 卸载。\n要我直接帮你打提速补丁吗？",
            }, ensure_ascii=False),
            json.dumps({
                "type": "SYSTEM_MESSAGE",
                "step_index": 3,
                "content": "<SYSTEM_MESSAGE>\nStop hook blocked termination: [AUTO-HANDOFF 硬红线已触发] 请生成交接包...\n</SYSTEM_MESSAGE>",
            }, ensure_ascii=False),
            json.dumps({
                "type": "PLANNER_RESPONSE",
                "step_index": 4,
                "model": "gemini-4-neon-xhigh",
                "tool_calls": [{"name": "write_file", "args": {"Path": "handoff_payload.md"}}],
                "content": "好的，我先为你整理交接包并创建新窗口。",
            }, ensure_ascii=False),
        ]
        full_tp.write_text("\n".join(full_lines) + "\n", encoding="utf-8")
        compact_tp.write_text("\n".join(full_lines) + "\n", encoding="utf-8")

        old_brain = os.environ.get("AUTO_HANDOFF_BRAIN_DIR")
        os.environ["AUTO_HANDOFF_BRAIN_DIR"] = str(fake_brain)
        try:
            rep = common.read_last_substantive_reply(cid, max_chars=6000)
            self.assertEqual(rep["step_index"], 2)
            self.assertIn("定位到 3 个拖慢点", rep["text"])
            self.assertNotIn("好的，我先为你整理交接包", rep["text"])

            # 11B: wrap_handoff_prompt 自动带入原文并升级接棒指令
            wrapped = handoff_create.wrap_handoff_prompt("# 交接包\n核心进度", cid, "系统维护", "", last_reply=rep["text"])
            self.assertIn("上一窗口最后一次完整回复原文", wrapped)
            self.assertIn("定位到 3 个拖慢点", wrapped)
            self.assertIn("承接上一窗口最后一次完整回复", wrapped)

            # 11C: handoff_create.py --dry-run 携带与 --no-last-reply 关闭
            payload_md = self.root / "payload_v122.md"
            payload_md.write_text("# 交接包\n简要上下文\n", encoding="utf-8")
            env = os.environ.copy()
            env["AUTO_HANDOFF_DATA_DIR"] = str(self.data_dir)
            env["AUTO_HANDOFF_BRAIN_DIR"] = str(fake_brain)
            env["ANTIGRAVITY_CONVERSATION_ID"] = cid
            cmd_on = [sys.executable, "-X", "utf8", str(SCRIPTS_DIR / "handoff_create.py"), "--payload", str(payload_md), "--dry-run"] if os.name == "nt" else [sys.executable, str(SCRIPTS_DIR / "handoff_create.py"), "--payload", str(payload_md), "--dry-run"]
            p_on = subprocess.run(cmd_on, capture_output=True, text=True, encoding="utf-8", env=env, timeout=15)
            self.assertEqual(p_on.returncode, 0, p_on.stderr)
            d_on = json.loads(p_on.stdout)
            self.assertTrue(d_on["last_reply_included"])
            self.assertGreater(d_on["last_reply_chars"], 30)

            p_off = subprocess.run(cmd_on + ["--no-last-reply"], capture_output=True, text=True, encoding="utf-8", env=env, timeout=15)
            self.assertEqual(p_off.returncode, 0, p_off.stderr)
            d_off = json.loads(p_off.stdout)
            self.assertFalse(d_off["last_reply_included"])

            # 11D: 手动说“交接开新窗”时自动跳过口令，抓前一条业务答复
            manual_cid = "bbbbbbbb-2222-3333-4444-555555555555"
            m_dir = fake_brain / manual_cid / ".system_generated" / "logs"
            m_dir.mkdir(parents=True, exist_ok=True)
            m_lines = [
                json.dumps({"source": "USER_EXPLICIT", "type": "USER_INPUT", "step_index": 1, "content": "方案 A 和方案 B 哪个更稳？"}, ensure_ascii=False),
                json.dumps({"type": "PLANNER_RESPONSE", "step_index": 2, "content": "推荐方案 A，延迟低且零回归风险。"}, ensure_ascii=False),
                json.dumps({"source": "USER_EXPLICIT", "type": "USER_INPUT", "step_index": 3, "content": "<USER_REQUEST>交接开新窗</USER_REQUEST>"}, ensure_ascii=False),
                json.dumps({"type": "PLANNER_RESPONSE", "step_index": 4, "tool_calls": [{"name": "write_file", "args": {}}], "content": "正在打包交接..."}, ensure_ascii=False),
            ]
            (m_dir / "transcript.jsonl").write_text("\n".join(m_lines) + "\n", encoding="utf-8")
            m_rep = common.read_last_substantive_reply(manual_cid, max_chars=6000)
            self.assertEqual(m_rep["step_index"], 2)
            self.assertIn("推荐方案 A", m_rep["text"])

            # 11E: manage_config 开关 include_last_reply
            r_cfg = run_manage(["set", "--include-last-reply", "false"], self.data_dir)
            self.assertFalse(r_cfg["config"]["include_last_reply"])
        finally:
            if old_brain is None:
                os.environ.pop("AUTO_HANDOFF_BRAIN_DIR", None)
            else:
                os.environ["AUTO_HANDOFF_BRAIN_DIR"] = old_brain

    def test_12_windows_cross_machine_hardening(self):
        """回归验证 v1.2.3 跨机加固：cmd /c 空格路径引号、RPC 绕过代理、多窗口并发原子写、默认回退链与 CRLF。"""
        import http.server
        import importlib.util
        import threading

        # 动态加载 install.py
        spec = importlib.util.spec_from_file_location("install_mod", str(PLUGIN_DIR / "install.py"))
        install_mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(install_mod)

        # 12A: build_hook_command 不含尾部双引号，Windows 下即使 Python 路径含空格也能被 cmd /c 正确执行
        if os.name == "nt":
            space_dir = pathlib.Path(self.tmp.name) / "Program Files Mock" / "Python 312"
            space_dir.mkdir(parents=True, exist_ok=True)
            fake_py = space_dir / "python.bat"
            fake_py.write_text(f'@"{sys.executable}" %*\r\n', encoding="ascii")
            cmd = install_mod.build_hook_command(str(fake_py))
            self.assertFalse(cmd.endswith('"'), f"Windows hook command must not end with quote: {cmd}")
            env = os.environ.copy()
            env["PLUGIN_ROOT"] = str(PLUGIN_DIR)
            env["AUTO_HANDOFF_DATA_DIR"] = str(self.data_dir)
            proc = subprocess.run(
                "cmd.exe /c " + cmd,
                input="{}",
                capture_output=True,
                text=True,
                encoding="utf-8",
                cwd=str(PLUGIN_DIR),
                env=env,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, msg=f"cmd /c failed on space path: {proc.stderr}")
            self.assertEqual(proc.stdout.strip(), "{}")

        # 12B: call_local_rpc 强制绕过系统/环境变量代理直连本机
        class _OkHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                _ = self.rfile.read(length)
                body = json.dumps({"ok": True, "path": self.path}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                return

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _OkHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        old_http_proxy = os.environ.get("HTTP_PROXY")
        old_all_proxy = os.environ.get("ALL_PROXY")
        try:
            os.environ["HTTP_PROXY"] = "http://127.0.0.1:1"
            os.environ["ALL_PROXY"] = "http://127.0.0.1:1"
            res = common.call_local_rpc(f"127.0.0.1:{port}", "csrf-test", "GetConversation", {"conversationId": "abc"}, timeout=3.0)
            self.assertTrue(res.get("ok"))
            self.assertIn("GetConversation", res.get("path", ""))
        finally:
            srv.shutdown()
            srv.server_close()
            if old_http_proxy is None:
                os.environ.pop("HTTP_PROXY", None)
            else:
                os.environ["HTTP_PROXY"] = old_http_proxy
            if old_all_proxy is None:
                os.environ.pop("ALL_PROXY", None)
            else:
                os.environ["ALL_PROXY"] = old_all_proxy

        # 12C: 多线程并发调用 _write_json_atomic 不出现 WinError 32 且文件内容始终合法 JSON
        target_json = self.data_dir / "concurrent_meta.json"
        errs = []

        def _worker(wid: int):
            for n in range(10):
                try:
                    common._write_json_atomic(target_json, {"worker": wid, "seq": n})
                except Exception as exc:
                    errs.append(exc)

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errs, [], msg=f"concurrent atomic write errors: {errs}")
        loaded = json.loads(target_json.read_text(encoding="utf-8"))
        self.assertIn("worker", loaded)

        # 12D: 默认 hooks.json 含跨平台回退链；一键安装.bat 含 CRLF 行尾
        default_hooks = json.loads((PLUGIN_DIR / "hooks.json").read_text(encoding="utf-8"))
        pre_cmd = default_hooks["auto-handoff-guard"]["PreInvocation"][0]["command"]
        self.assertIn("python3", pre_cmd)
        self.assertIn("py -3", pre_cmd)
        bat_bytes = (PLUGIN_DIR / "一键安装.bat").read_bytes()
        self.assertIn(b"\r\n", bat_bytes, "一键安装.bat 必须使用 Windows CRLF 行尾")

    def test_13_cold_block_restart_system_wakeup_guard(self) -> None:
        """回归验证 v1.2.4：客户端重启/后台系统唤醒同秒双触发绝不击穿冷窗 0-Token 拦截，不误存陈年旧话，交接后自动清残留。"""
        run_manage(["preset", "20x"], self.data_dir)
        cid = "sys-wakeup-cold-conv"
        tp = self.root / "sys_wakeup_transcript.jsonl"
        lines = [
            json.dumps(
                {
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "step_index": 7,
                    "content": "<USER_REQUEST>跑吧</USER_REQUEST>",
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "type": "PLANNER_RESPONSE",
                    "step_index": 160,
                    "model": "gemini-4-neon-xhigh",
                    "input_tokens": 2434,
                    "cache_read_tokens": 251934,
                    "output_tokens": 1632,
                    "timestamp": "2026-12-02T02:29:41Z",
                    "content": "今日扫盘已完成并落盘。",
                },
                ensure_ascii=False,
            ),
        ]
        tp.write_text("\n".join(lines) + "\n", encoding="utf-8")

        sys_payload = {
            "conversationId": cid,
            "transcriptPath": str(tp),
            "hookEventName": "PreInvocation",
            # Antigravity 在系统唤醒时仍会携带 1 小时前的历史最后一句用户输入
            "lastUserInput": "跑吧",
        }

        # 13A: 客户端重启 11:30:52（闲置 61.2m）第 1 次与同秒第 2 次系统唤醒均必须被 0-Token 拦截
        r1 = run_hook(sys_payload, self.data_dir, "2026-12-02T03:30:52Z")
        self.assertEqual(r1.get("terminationBehavior"), "terminate")
        msg1 = r1["injectSteps"][0]["errorMessage"]["userMessage"]
        self.assertEqual(len(msg1.splitlines()), 2)
        self.assertIn("系统/后台唤醒", msg1)

        rescues_after_r1 = list((self.data_dir / "rescues").glob("rescue_*.md"))
        self.assertEqual(len(rescues_after_r1), 1)
        blk = json.loads((self.data_dir / "latest_blocked.json").read_text(encoding="utf-8"))
        self.assertEqual(blk["trigger_source"], "system_wakeup")
        self.assertEqual(blk["pending_input"], "", "系统唤醒绝不可将陈年旧话误存为 pending_input")

        r2_same_sec = run_hook(sys_payload, self.data_dir, "2026-12-02T03:30:52Z")
        self.assertEqual(r2_same_sec.get("terminationBehavior"), "terminate")
        self.assertEqual(
            len(list((self.data_dir / "rescues").glob("rescue_*.md"))),
            1,
            "重复拦截不应重复生成多余的脱水文件",
        )

        # 13B: 即使过了 60 秒，只要没有新 USER_INPUT（仍是系统后台唤醒），依然持续拦截
        r3_sys_later = run_hook(sys_payload, self.data_dir, "2026-12-02T03:31:52Z")
        self.assertEqual(r3_sys_later.get("terminationBehavior"), "terminate")

        # 13C: 用户亲手发了新消息（新增 step_index=162 > 160）且距首次拦截 >= 5 秒 -> 逃生阀放行并清理残留
        lines.append(
            json.dumps(
                {
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "step_index": 162,
                    "content": "<USER_REQUEST>帮我手动继续执行</USER_REQUEST>",
                },
                ensure_ascii=False,
            )
        )
        tp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        r4_user = run_hook(
            {
                "conversationId": cid,
                "transcriptPath": str(tp),
                "hookEventName": "PreInvocation",
                "lastUserInput": "帮我手动继续执行",
            },
            self.data_dir,
            "2026-12-02T03:32:05Z",
        )
        self.assertNotEqual(r4_user.get("terminationBehavior"), "terminate")
        self.assertIn("🧊 已闲置", r4_user["injectSteps"][0]["systemMessage"]["systemMessage"])
        self.assertFalse((self.data_dir / "latest_blocked.json").exists())

        # 13D: 用户主动发话被拦后，若 < 5 秒内出现 SDK 异常同秒重试仍拦住；>= 5 秒后用户重发正常放行
        cid_u = "user-cooldown-conv"
        tp_u = self.root / "user_cooldown_transcript.jsonl"
        u_lines = [
            json.dumps({"type": "PLANNER_RESPONSE", "step_index": 20, "model": "gemini-4-neon-xhigh", "input_tokens": 2000, "cache_read_tokens": 180000, "output_tokens": 300, "timestamp": "2026-12-02T01:00:00Z"}, ensure_ascii=False),
            json.dumps({"source": "USER_EXPLICIT", "type": "USER_INPUT", "step_index": 21, "content": "帮我查日志"}, ensure_ascii=False),
        ]
        tp_u.write_text("\n".join(u_lines) + "\n", encoding="utf-8")
        u_payload = {
            "conversationId": cid_u,
            "transcriptPath": str(tp_u),
            "hookEventName": "PreInvocation",
            "lastUserInput": "帮我查日志",
        }
        ru1 = run_hook(u_payload, self.data_dir, "2026-12-02T03:00:00Z")
        self.assertEqual(ru1.get("terminationBehavior"), "terminate")
        blk_u = json.loads((self.data_dir / "latest_blocked.json").read_text(encoding="utf-8"))
        self.assertEqual(blk_u["trigger_source"], "user_input")
        self.assertEqual(blk_u["pending_input"], "帮我查日志")

        ru2_fast = run_hook(u_payload, self.data_dir, "2026-12-02T03:00:01Z")
        self.assertEqual(ru2_fast.get("terminationBehavior"), "terminate", "1秒内重试不得击穿冷却保护")

        ru3_ok = run_hook(u_payload, self.data_dir, "2026-12-02T03:00:08Z")
        self.assertNotEqual(ru3_ok.get("terminationBehavior"), "terminate")

        # 13E: mark_state_done 交接完毕自动清理该窗遗留的 latest_blocked.json
        old_env = os.environ.get("AUTO_HANDOFF_DATA_DIR")
        os.environ["AUTO_HANDOFF_DATA_DIR"] = str(self.data_dir)
        try:
            common.save_latest_blocked({"kind": "cold_block", "conv_id": cid_u, "pending_input": "旧残留"})
            self.assertTrue((self.data_dir / "latest_blocked.json").exists())
            handoff_create.mark_state_done(cid_u, "new-cid-999", "新标题", last_user_step=21)
            self.assertFalse((self.data_dir / "latest_blocked.json").exists())
        finally:
            if old_env is None:
                os.environ.pop("AUTO_HANDOFF_DATA_DIR", None)
            else:
                os.environ["AUTO_HANDOFF_DATA_DIR"] = old_env

    def test_14_v125_deep_audit_fixes(self) -> None:
        """回归验证 v1.2.5 深度审计 5 项修复：>256KB 长窗 USER_INPUT/PLANNER 回退、第4节保底、软警戒不误截断、安装保留配置与冷窗时长参数。"""
        # 14A (Bug #1): >350KB 长日志中 USER_INPUT 位于开头（含 step_index=0 首轮）仍能精准命中，绝不被 256KB 截丢
        big_dir = self.root / "big_conv" / ".system_generated" / "logs"
        big_dir.mkdir(parents=True, exist_ok=True)
        big_full = big_dir / "transcript_full.jsonl"
        big_lines = [
            json.dumps({"source": "USER_EXPLICIT", "type": "USER_INPUT", "step_index": 0, "content": "首条任务"}, ensure_ascii=False),
            json.dumps({"type": "GENERIC", "step_index": 1, "content": "X" * 340000}, ensure_ascii=False),
            json.dumps({"type": "PLANNER_RESPONSE", "step_index": 50, "model": "gemini-4-neon-xhigh", "input_tokens": 2000, "cache_read_tokens": 250000, "output_tokens": 400, "timestamp": "2026-12-02T01:00:00Z"}, ensure_ascii=False),
        ]
        big_full.write_text("\n".join(big_lines) + "\n", encoding="utf-8")
        self.assertEqual(common.read_latest_user_input_step(str(big_full)), 0)

        # 确认 step_index=0 的长窗被系统重启唤醒时 100% 识别为 system_wakeup 且同秒不击穿
        run_manage(["preset", "20x"], self.data_dir)
        p_big = {
            "conversationId": "big-step0-conv",
            "transcriptPath": str(big_full),
            "hookEventName": "PreInvocation",
            "lastUserInput": "首条任务",
        }
        rb1 = run_hook(p_big, self.data_dir, "2026-12-02T03:00:00Z")
        self.assertEqual(rb1.get("terminationBehavior"), "terminate")
        self.assertIn("系统/后台唤醒", rb1["injectSteps"][0]["errorMessage"]["userMessage"])
        rb2 = run_hook(p_big, self.data_dir, "2026-12-02T03:00:30Z")
        self.assertEqual(rb2.get("terminationBehavior"), "terminate")

        # 14B (Bug #2): 最新 PLANNER_RESPONSE 之后出现 >320KB 超大工具输出时，不返回 [] 失明
        big_lines.append(json.dumps({"type": "GENERIC", "step_index": 51, "content": "Y" * 330000}, ensure_ascii=False))
        big_full.write_text("\n".join(big_lines) + "\n", encoding="utf-8")
        recs = common.read_tail_planner_responses(str(big_full))
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[-1]["step_index"], 50)
        self.assertEqual(recs[-1]["context_tokens"], 252400)

        # 14C (Bug #3): 离线榨汁超过字符预算时，第 4 节用户最新请求 100% 完整保底不被截掉
        import cold_rescue as cr_mod

        old_env = os.environ.get("AUTO_HANDOFF_DATA_DIR")
        os.environ["AUTO_HANDOFF_DATA_DIR"] = str(self.data_dir)
        try:
            huge_tp = self.root / "huge_distill.jsonl"
            h_lines = [
                json.dumps({"source": "USER_EXPLICIT", "type": "USER_INPUT", "step_index": 1, "content": "需求背景：" + "甲" * 3000}, ensure_ascii=False),
                json.dumps({"type": "PLANNER_RESPONSE", "step_index": 2, "model": "gemini-4-neon-xhigh", "input_tokens": 5000, "cache_read_tokens": 260000, "output_tokens": 600, "content": "详细报告A：" + "乙" * 5000}, ensure_ascii=False),
                json.dumps({"type": "PLANNER_RESPONSE", "step_index": 4, "model": "gemini-4-neon-xhigh", "input_tokens": 5000, "cache_read_tokens": 265000, "output_tokens": 600, "content": "详细报告B：" + "丙" * 5000}, ensure_ascii=False),
            ]
            huge_tp.write_text("\n".join(h_lines) + "\n", encoding="utf-8")
            dist = cr_mod.distill_conversation(
                conv_id="huge-distill-001",
                transcript_path=str(huge_tp),
                pending_input="请立刻修复支付模块的并发锁死问题并补单测",
                max_total_chars=6000,
            )
            dist_txt = pathlib.Path(dist["rescue_file"]).read_text(encoding="utf-8")
            self.assertIn("## 4. 用户刚发出的最新待办请求", dist_txt)
            self.assertIn("请立刻修复支付模块的并发锁死问题并补单测", dist_txt)
        finally:
            if old_env is None:
                os.environ.pop("AUTO_HANDOFF_DATA_DIR", None)
            else:
                os.environ["AUTO_HANDOFF_DATA_DIR"] = old_env

        # 14D (Bug #4): PreInvocation 软警戒提示条不应误截断其后的最新正式 AI 回复
        soft_brain = self.root / "brain_v125"
        soft_cid = "cccccccc-1111-2222-3333-444444444444"
        soft_logs = soft_brain / soft_cid / ".system_generated" / "logs"
        soft_logs.mkdir(parents=True, exist_ok=True)
        soft_lines = [
            json.dumps({"source": "USER_EXPLICIT", "type": "USER_INPUT", "step_index": 1, "content": "第一问"}, ensure_ascii=False),
            json.dumps({"type": "PLANNER_RESPONSE", "step_index": 2, "content": "第一轮旧答复"}, ensure_ascii=False),
            json.dumps({"source": "USER_EXPLICIT", "type": "USER_INPUT", "step_index": 3, "content": "检查下有没有隐藏Bug"}, ensure_ascii=False),
            json.dumps({"type": "SYSTEM_MESSAGE", "step_index": 4, "content": "<SYSTEM_MESSAGE>[AUTO-HANDOFF 软警戒提醒] 当前约 295K tokens...</SYSTEM_MESSAGE>"}, ensure_ascii=False),
            json.dumps({"type": "PLANNER_RESPONSE", "step_index": 5, "content": "深度审计共找到 5 个隐藏 Bug，建议升级至 v1.2.5。"}, ensure_ascii=False),
        ]
        (soft_logs / "transcript_full.jsonl").write_text("\n".join(soft_lines) + "\n", encoding="utf-8")
        (soft_logs / "transcript.jsonl").write_text("\n".join(soft_lines) + "\n", encoding="utf-8")
        old_brain = os.environ.get("AUTO_HANDOFF_BRAIN_DIR")
        os.environ["AUTO_HANDOFF_BRAIN_DIR"] = str(soft_brain)
        try:
            rep = common.read_last_substantive_reply(soft_cid, max_chars=6000)
            self.assertEqual(rep["step_index"], 5)
            self.assertIn("深度审计共找到 5 个隐藏 Bug", rep["text"])
            self.assertNotIn("第一轮旧答复", rep["text"])
        finally:
            if old_brain is None:
                os.environ.pop("AUTO_HANDOFF_BRAIN_DIR", None)
            else:
                os.environ["AUTO_HANDOFF_BRAIN_DIR"] = old_brain

        # 14E (Bug #5): install.py --preset 升级默认保留已有自定义配置；manage_config 支持调整 cold_block 时长
        r_cb = run_manage(["set", "--cold-block-gemini-min", "90", "--cold-block-claude-min", "20"], self.data_dir)
        self.assertEqual(r_cb["config"]["idle_handoff"]["cold_block_min_idle_minutes"]["gemini"], 90)
        self.assertEqual(r_cb["config"]["idle_handoff"]["cold_block_min_idle_minutes"]["claude"], 20)

        fake_cfg_root = self.root / "fake_upgrade_preserve"
        fake_data_dir = fake_cfg_root / "auto-handoff-data"
        fake_data_dir.mkdir(parents=True, exist_ok=True)
        custom_cfg = common.build_config_from_preset("20x")
        custom_cfg["idle_handoff"]["cold_block_min_idle_minutes"]["gemini"] = 95
        (fake_data_dir / "config.json").write_text(json.dumps(custom_cfg), encoding="utf-8")

        p_up = subprocess.run(
            [sys.executable, str(PLUGIN_DIR / "install.py"), "--preset", "pro", "--config-root", str(fake_cfg_root)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        self.assertEqual(p_up.returncode, 0, p_up.stdout + p_up.stderr)
        kept_cfg = json.loads((fake_data_dir / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(kept_cfg["idle_handoff"]["cold_block_min_idle_minutes"]["gemini"], 95, "未传 --force-config 时升级必须保留用户原有自定义配置")

        p_force = subprocess.run(
            [sys.executable, str(PLUGIN_DIR / "install.py"), "--preset", "pro", "--force-config", "--config-root", str(fake_cfg_root)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        self.assertEqual(p_force.returncode, 0, p_force.stdout + p_force.stderr)
        overwritten_cfg = json.loads((fake_data_dir / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(overwritten_cfg["preset"], "pro")


if __name__ == "__main__":
    unittest.main(verbosity=2)
