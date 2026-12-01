#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Auto-Handoff 插件全量自动化单元测试套件（tests/test_plugin.py）
覆盖：
1. 三档订阅预设与 manage_config CLI；
2. 子代理 / Swarm Worker 纯本地 0ms 识别与跳过；
3. 长窗软警戒提醒与频控；
4. 长窗硬红线自动触发与 4 重防死循环熔断；
5. 冷窗防烧额（小窗不触发 / 缓存真跌穿触发 / 闲置久但缓存仍热不误杀 / remind_only 仅提醒）；
6. handoff_create 标题递增与 --dry-run；
7. install.py 与 uninstall.py 全沙箱安装/自检/冲突提醒/保留与彻底卸载。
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

import handoff_create  # noqa: E402


def write_transcript(path: pathlib.Path, first_line: dict, planner_steps: list[dict]) -> None:
    lines = [json.dumps(first_line, ensure_ascii=False)]
    for s in planner_steps:
        obj = {"type": "PLANNER_RESPONSE"}
        obj.update(s)
        lines.append(json.dumps(obj, ensure_ascii=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_hook(payload: dict, data_dir: pathlib.Path, now_iso: str = "") -> dict:
    env = os.environ.copy()
    env["PLUGIN_ROOT"] = str(PLUGIN_DIR)
    env["AUTO_HANDOFF_DATA_DIR"] = str(data_dir)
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
        self.assertEqual(r_pro["config"]["idle_handoff"]["min_idle_minutes"]["gemini"], 25)
        self.assertEqual(r_pro["config"]["idle_handoff"]["min_idle_minutes"]["claude"], 6)

        r_20x = run_manage(["preset", "20x"], self.data_dir)
        self.assertEqual(r_20x["config"]["thresholds"]["gemini"]["hard"], 320000)

        r_set = run_manage(["set", "--idle-mode", "remind_only", "--gemini-hard", "185000"], self.data_dir)
        self.assertEqual(r_set["config"]["idle_handoff"]["mode"], "remind_only")
        self.assertEqual(r_set["config"]["thresholds"]["gemini"]["hard"], 185000)
        self.assertEqual(r_set["config"]["preset"], "custom")

        # 回归测试：即使外部注入一个空的 PLUGIN_DATA，也不应覆盖统一数据目录导致配置退回默认
        import common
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
        run_manage(["preset", "5x"], self.data_dir)  # Gemini soft=150K, hard=200K, step=50K
        base = {
            "conversationId": "main-conv-soft",
            "transcriptPath": str(self.transcript),
            "artifactDirectoryPath": str(self.artifact_dir),
            "hookEventName": "PreInvocation",
        }
        # 120K < 150K: 静默
        write_transcript(
            self.transcript,
            {"source": "USER_EXPLICIT", "type": "USER_INPUT"},
            [{"model": "gemini-4-neon-xhigh", "input_tokens": 2000, "cache_read_tokens": 118000, "output_tokens": 500, "step_index": 5, "timestamp": "2026-12-01T10:00:00Z"}],
        )
        self.assertEqual(run_hook(base, self.data_dir, "2026-12-01T10:02:00Z"), {})

        # 155K >= 150K: 触发软提醒
        write_transcript(
            self.transcript,
            {"source": "USER_EXPLICIT", "type": "USER_INPUT"},
            [{"model": "gemini-4-neon-xhigh", "input_tokens": 2000, "cache_read_tokens": 153000, "output_tokens": 500, "step_index": 6, "timestamp": "2026-12-01T10:03:00Z"}],
        )
        r1 = run_hook(base, self.data_dir, "2026-12-01T10:04:00Z")
        self.assertIn("injectSteps", r1)
        self.assertIn("上下文水位提醒", r1["injectSteps"][0]["systemMessage"]["systemMessage"])

        # 175K (仅涨 20K < 50K): 节流静默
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
        # 熔断 1: 非正常收口
        self.assertEqual(run_hook({**base, "terminationReason": "USER_CANCELED", "fullyIdle": True}, self.data_dir), {})
        # 熔断 2: 后台任务未空闲
        self.assertEqual(run_hook({**base, "terminationReason": "NO_TOOL_CALL", "fullyIdle": False}, self.data_dir), {})
        # 熔断 3: continuationActive=True
        self.assertEqual(run_hook({**base, "terminationReason": "NO_TOOL_CALL", "fullyIdle": True, "continuationActive": True}, self.data_dir), {})

        # 正常触发硬切
        res = run_hook({**base, "terminationReason": "NO_TOOL_CALL", "fullyIdle": True, "continuationActive": False}, self.data_dir)
        self.assertEqual(res.get("decision"), "continue")
        self.assertIn("[AUTO-HANDOFF 硬红线已触发]", res.get("reason", ""))
        self.assertIn("handoff_create.py", res.get("reason", ""))

        # 熔断 4: 同一会话绝不二次重复触发
        res_again = run_hook({**base, "terminationReason": "NO_TOOL_CALL", "fullyIdle": True, "continuationActive": False}, self.data_dir)
        self.assertEqual(res_again, {})

    def test_05_idle_handoff_cache_miss_vs_warm_cache(self) -> None:
        run_manage(["preset", "5x"], self.data_dir)  # Gemini idle=45min, min_tokens=100K, hard=200K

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

        # 5B: 胖窗 130K 闲置 90 分钟 + 本轮首步缓存跌穿 (Hit=0%) -> 触发冷窗趁热交接！
        steps_5b = [
            {"model": "gemini-4-neon-xhigh", "input_tokens": 2000, "cache_read_tokens": 128000, "output_tokens": 500, "step_index": 10, "timestamp": "2026-12-01T08:00:00Z"},
        ]
        write_transcript(self.transcript, {"source": "USER_EXPLICIT", "type": "USER_INPUT"}, steps_5b)
        pre_5b = run_hook(
            {"conversationId": "idle-miss", "transcriptPath": str(self.transcript), "hookEventName": "PreInvocation"},
            self.data_dir,
            "2026-12-01T09:30:00Z",
        )
        self.assertIn("🧊 冷窗提醒", pre_5b["injectSteps"][0]["systemMessage"]["systemMessage"])

        # 模拟本轮执行 2 步：第 1 步冷启动 0% 命中，第 2 步缓存已重热至 99%
        steps_5b.extend([
            {"model": "gemini-4-neon-xhigh", "input_tokens": 132000, "cache_read_tokens": 0, "output_tokens": 400, "step_index": 11, "timestamp": "2026-12-01T09:30:10Z"},
            {"model": "gemini-4-neon-xhigh", "input_tokens": 1500, "cache_read_tokens": 133000, "output_tokens": 600, "step_index": 12, "timestamp": "2026-12-01T09:30:25Z"},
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
            "2026-12-01T09:30:30Z",
        )
        self.assertEqual(stop_5b.get("decision"), "continue")
        self.assertIn("[AUTO-HANDOFF 冷窗防烧额已触发]", stop_5b.get("reason", ""))

        # 5C: 胖窗 130K 闲置 58 分钟，但本轮首步缓存居然仍命中 98.5% -> 绝不误杀！
        steps_5c = [
            {"model": "gemini-4-neon-xhigh", "input_tokens": 2000, "cache_read_tokens": 128000, "output_tokens": 500, "step_index": 10, "timestamp": "2026-12-01T08:00:00Z"},
        ]
        write_transcript(self.transcript, {"source": "USER_EXPLICIT", "type": "USER_INPUT"}, steps_5c)
        pre_5c = run_hook(
            {"conversationId": "idle-warm", "transcriptPath": str(self.transcript), "hookEventName": "PreInvocation"},
            self.data_dir,
            "2026-12-01T08:58:00Z",
        )
        self.assertIn("🧊 冷窗提醒", pre_5c["injectSteps"][0]["systemMessage"]["systemMessage"])

        steps_5c.append(
            {"model": "gemini-4-neon-xhigh", "input_tokens": 2000, "cache_read_tokens": 130000, "output_tokens": 400, "step_index": 11, "timestamp": "2026-12-01T08:58:10Z"}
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
            "2026-12-01T08:58:15Z",
        )
        self.assertEqual(stop_5c, {})

        # 5D: remind_only 模式下，冷窗只提醒不自动切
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
        self.assertIn("说一句「交接开新窗」", pre_5d["injectSteps"][0]["systemMessage"]["systemMessage"])
        steps_5d.append(
            {"model": "gemini-4-neon-xhigh", "input_tokens": 135000, "cache_read_tokens": 0, "output_tokens": 400, "step_index": 11, "timestamp": "2026-12-01T10:00:10Z"}
        )
        write_transcript(self.transcript, {"source": "USER_EXPLICIT", "type": "USER_INPUT"}, steps_5d)
        stop_5d = run_hook(
            {"conversationId": "idle-remind", "transcriptPath": str(self.transcript), "hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "fullyIdle": True},
            self.data_dir,
            "2026-12-01T10:00:20Z",
        )
        self.assertEqual(stop_5d, {})

    def test_06_handoff_title_and_dry_run(self) -> None:
        self.assertEqual(handoff_create.build_next_title("前端重构", ""), "前端重构 · 接力 #2")
        self.assertEqual(handoff_create.build_next_title("前端重构 · 接力 #2", ""), "前端重构 · 接力 #3")

        payload_md = self.root / "payload.md"
        payload_md.write_text("# 交接包\n测试内容\n", encoding="utf-8")
        env = os.environ.copy()
        env["AUTO_HANDOFF_DATA_DIR"] = str(self.data_dir)
        cmd = [sys.executable, "-X", "utf8", str(SCRIPTS_DIR / "handoff_create.py"), "--payload", str(payload_md), "--dry-run"] if os.name == "nt" else [sys.executable, str(SCRIPTS_DIR / "handoff_create.py"), "--payload", str(payload_md), "--dry-run"]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=env, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["dry_run"])

    def test_07_install_and_uninstall_sandbox(self) -> None:
        fake_cfg_root = self.root / "fake_gemini_config"
        fake_cfg_root.mkdir(parents=True, exist_ok=True)
        # 放一个模拟旧版冲突 hooks.json，测试提醒且绝不被修改
        old_hooks = {"auto-handoff-guard": {"enabled": True}}
        (fake_cfg_root / "hooks.json").write_text(json.dumps(old_hooks), encoding="utf-8")

        cmd_inst = [
            sys.executable,
            str(PLUGIN_DIR / "install.py"),
            "--preset",
            "pro",
            "--config-root",
            str(fake_cfg_root),
        ]
        p1 = subprocess.run(cmd_inst, capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
        self.assertIn("冲突提醒", p1.stdout)
        # 原全局 hooks.json 保持原封不动
        self.assertEqual(json.loads((fake_cfg_root / "hooks.json").read_text(encoding="utf-8")), old_hooks)

        installed_dir = fake_cfg_root / "plugins" / "auto-handoff"
        data_dir = fake_cfg_root / "auto-handoff-data"
        self.assertTrue((installed_dir / "plugin.json").exists())
        self.assertTrue((installed_dir / "hooks.json").exists())
        self.assertTrue((installed_dir / "skills" / "auto-handoff" / "SKILL.md").exists())
        self.assertTrue((data_dir / "config.json").exists())
        installed_cfg = json.loads((data_dir / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(installed_cfg["preset"], "pro")

        # 测试普通卸载（保留数据）
        cmd_un = [sys.executable, str(installed_dir / "uninstall.py"), "--config-root", str(fake_cfg_root)]
        p2 = subprocess.run(cmd_un, capture_output=True, text=True, encoding="utf-8", timeout=15)
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
        self.assertFalse(installed_dir.exists())
        self.assertTrue((data_dir / "config.json").exists())

        # 测试彻底卸载 (--purge)
        cmd_purge = [sys.executable, str(PLUGIN_DIR / "uninstall.py"), "--config-root", str(fake_cfg_root), "--purge"]
        p3 = subprocess.run(cmd_purge, capture_output=True, text=True, encoding="utf-8", timeout=15)
        self.assertEqual(p3.returncode, 0, p3.stdout + p3.stderr)
        self.assertFalse(data_dir.exists())

    def test_08_cold_rescue_scan_and_distill(self) -> None:
        run_manage(["preset", "5x"], self.data_dir)
        fake_brain = self.root / "brain"
        cid_cold = "11111111-2222-3333-4444-555555555555"
        cid_sub = "99999999-2222-3333-4444-555555555555"

        # 构造一个含大段噪音但体积 280K、已闲置 2 小时的主会话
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

        # 构造一个 300K 的子代理，验证雷达必须跳过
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
        env["AUTO_HANDOFF_NOW_ISO"] = "2026-12-01T10:30:00Z"  # 闲置 149 分钟
        env.pop("ANTIGRAVITY_LS_ADDRESS", None)
        env.pop("ANTIGRAVITY_CSRF_TOKEN", None)

        cmd_scan = [sys.executable, "-X", "utf8", str(SCRIPTS_DIR / "cold_rescue.py"), "scan"] if os.name == "nt" else [sys.executable, str(SCRIPTS_DIR / "cold_rescue.py"), "scan"]
        ps = subprocess.run(cmd_scan, capture_output=True, text=True, encoding="utf-8", env=env, timeout=15)
        self.assertEqual(ps.returncode, 0, ps.stdout + ps.stderr)
        scan_res = json.loads(ps.stdout)
        self.assertEqual(scan_res["count"], 1)
        self.assertEqual(scan_res["cold_windows"][0]["conversation_id"], cid_cold)
        self.assertEqual(scan_res["cold_windows"][0]["risk"], "HIGH")

        # 离线榨汁验证
        cmd_dist = [sys.executable, "-X", "utf8", str(SCRIPTS_DIR / "cold_rescue.py"), "distill", "--conv", cid_cold[:8], "--pending-input", "现在帮我补全支付重试单测"] if os.name == "nt" else [sys.executable, str(SCRIPTS_DIR / "cold_rescue.py"), "distill", "--conv", cid_cold[:8], "--pending-input", "现在帮我补全支付重试单测"]
        pd = subprocess.run(cmd_dist, capture_output=True, text=True, encoding="utf-8", env=env, timeout=15)
        self.assertEqual(pd.returncode, 0, pd.stdout + pd.stderr)
        dist_res = json.loads(pd.stdout)
        self.assertTrue(dist_res["ok"])
        self.assertGreater(dist_res["approx_reduction_pct"], 90.0)
        rescue_txt = pathlib.Path(dist_res["rescue_file"]).read_text(encoding="utf-8")
        self.assertIn("支付模块的超时重试逻辑", rescue_txt)
        self.assertIn("/project/src/payment_retry.py", rescue_txt)
        self.assertIn("现在帮我补全支付重试单测", rescue_txt)
        self.assertNotIn("冗长思考内容", rescue_txt)

    def test_09_cold_block_intercept_and_bypass(self) -> None:
        run_manage(["preset", "5x"], self.data_dir)
        run_manage(["set", "--idle-mode", "cold_block"], self.data_dir)

        steps = [
            {"model": "gemini-4-neon-xhigh", "input_tokens": 3000, "cache_read_tokens": 177000, "output_tokens": 500, "step_index": 15, "timestamp": "2026-12-01T08:00:00Z", "content": "已完成接口联调。"},
        ]
        write_transcript(self.transcript, {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "帮我联调接口"}, steps)

        payload = {
            "conversationId": "cold-block-conv-01",
            "transcriptPath": str(self.transcript),
            "hookEventName": "PreInvocation",
            "lastUserInput": "帮我继续改下一接口",
        }
        # 第 1 次发消息（闲置 2 小时 >= 60 分钟）：0 Token 拦截并自动榨汁
        r1 = run_hook(payload, self.data_dir, "2026-12-01T10:00:00Z")
        self.assertEqual(r1.get("terminationBehavior"), "terminate")
        err_msg = r1["injectSteps"][0]["errorMessage"]["userMessage"]
        self.assertIn("冷窗防暴击拦截", err_msg)
        self.assertIn("离线救援冷窗 cold-blo", err_msg)

        # 第 2 次在同一 step_index 重发：逃生阀自动放行，并转入冷窗提醒 + pending_idle_check
        r2 = run_hook(payload, self.data_dir, "2026-12-01T10:00:15Z")
        self.assertNotEqual(r2.get("terminationBehavior"), "terminate")
        self.assertIn("🧊 冷窗提醒", r2["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_10_rescue_dry_run(self) -> None:
        fake_brain = self.root / "brain2"
        cid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        tp = fake_brain / cid / ".system_generated" / "logs" / "transcript.jsonl"
        tp.parent.mkdir(parents=True, exist_ok=True)
        write_transcript(
            tp,
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "测试离线救援"},
            [{"model": "gemini-4-neon-xhigh", "input_tokens": 4000, "cache_read_tokens": 196000, "output_tokens": 400, "step_index": 5, "created_at": "2026-12-01T07:00:00Z", "content": "测试答复"}],
        )
        env = os.environ.copy()
        env["AUTO_HANDOFF_DATA_DIR"] = str(self.data_dir)
        env["AUTO_HANDOFF_BRAIN_DIR"] = str(fake_brain)
        env.pop("ANTIGRAVITY_LS_ADDRESS", None)
        env.pop("ANTIGRAVITY_CSRF_TOKEN", None)
        cmd = [sys.executable, "-X", "utf8", str(SCRIPTS_DIR / "cold_rescue.py"), "rescue", "--conv", cid[:8], "--dry-run"] if os.name == "nt" else [sys.executable, str(SCRIPTS_DIR / "cold_rescue.py"), "rescue", "--conv", cid[:8], "--dry-run"]
        pr = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=env, timeout=15)
        self.assertEqual(pr.returncode, 0, pr.stdout + pr.stderr)
        res = json.loads(pr.stdout)
        self.assertTrue(res["ok"])
        self.assertTrue(res["dry_run"])
        self.assertEqual(res["old_conversation_id"], cid)


if __name__ == "__main__":
    unittest.main(verbosity=2)
