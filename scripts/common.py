#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Auto-Handoff 公共基础模块（scripts/common.py）
负责：
1. 跨平台数据目录与配置加载（支持 Pro / 5x / 20x 三档一键预设与冷窗防烧额黄金时间）；
2. 跨端 transcript.jsonl 路径定位与尾部高效解析；
3. 会话级原子状态读写与轻量日志轮转。
"""

from __future__ import annotations

import copy
import datetime
import json
import os
import pathlib
import time
import urllib.request
import uuid
from typing import Any

# 本地 ConversationService RPC 专用 opener：显式禁用系统代理与 HTTP_PROXY，避免代理软件劫持 127.0.0.1 导致 502/超时
_LOCAL_RPC_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call_local_rpc(addr: str, csrf: str, method: str, body: dict[str, Any], timeout: float = 20.0) -> dict[str, Any]:
    """直连本机 Antigravity ConversationService（强制绕过系统代理）。"""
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
    with _LOCAL_RPC_OPENER.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))

PLUGIN_ROOT = pathlib.Path(
    os.environ.get("PLUGIN_ROOT") or pathlib.Path(__file__).resolve().parent.parent
).resolve()

TAIL_READ_BYTES = 262144  # 仅读取 transcript 尾部 256 KB，确保毫秒级响应

# 针对不同订阅档位的三套推荐预设（v1.2.1：默认开启 cold_block 扣费前拦截 + 延迟安全归档 + 冷窗 🧊 标题前缀）
PRESETS: dict[str, dict[str, Any]] = {
    "pro": {
        "label": "Pro 极致省额档（卡在 200K 阶梯红线内，力保小额度池）",
        "thresholds": {
            "gemini": {"soft": 120000, "hard": 160000},
            "claude": {"soft": 75000, "hard": 100000},
            "default": {"soft": 95000, "hard": 130000},
        },
        "soft_repeat_step": 40000,
        "idle_handoff": {
            "enabled": True,
            "mode": "cold_block",
            "require_cache_miss": True,
            "cache_hit_threshold": 0.30,
            "tag_cold_titles": True,
            "cold_title_prefix": "🧊 ",
            "tag_sync_interval_minutes": 30,
            "min_idle_minutes": {"gemini": 25, "claude": 6, "default": 20},
            "cold_block_min_idle_minutes": {"gemini": 45, "claude": 12, "default": 35},
            "min_tokens": {"gemini": 80000, "claude": 50000, "default": 65000},
        },
    },
    "5x": {
        "label": "5x 均衡推荐档（卡在 200K 临界线，兼顾连贯与高省额）",
        "thresholds": {
            "gemini": {"soft": 150000, "hard": 200000},
            "claude": {"soft": 90000, "hard": 120000},
            "default": {"soft": 120000, "hard": 160000},
        },
        "soft_repeat_step": 50000,
        "idle_handoff": {
            "enabled": True,
            "mode": "cold_block",
            "require_cache_miss": True,
            "cache_hit_threshold": 0.30,
            "tag_cold_titles": True,
            "cold_title_prefix": "🧊 ",
            "tag_sync_interval_minutes": 30,
            "min_idle_minutes": {"gemini": 30, "claude": 8, "default": 25},
            "cold_block_min_idle_minutes": {"gemini": 60, "claude": 15, "default": 45},
            "min_tokens": {"gemini": 100000, "claude": 60000, "default": 80000},
        },
    },
    "20x": {
        "label": "20x 宽松大窗档（少打断长任务，主打防 320K+ 降智与冷窗暴击）",
        "thresholds": {
            "gemini": {"soft": 220000, "hard": 320000},
            "claude": {"soft": 120000, "hard": 160000},
            "default": {"soft": 160000, "hard": 220000},
        },
        "soft_repeat_step": 60000,
        "idle_handoff": {
            "enabled": True,
            "mode": "cold_block",
            "require_cache_miss": True,
            "cache_hit_threshold": 0.30,
            "tag_cold_titles": True,
            "cold_title_prefix": "🧊 ",
            "tag_sync_interval_minutes": 30,
            "min_idle_minutes": {"gemini": 30, "claude": 10, "default": 25},
            "cold_block_min_idle_minutes": {"gemini": 60, "claude": 15, "default": 45},
            "min_tokens": {"gemini": 150000, "claude": 80000, "default": 120000},
        },
    },
}


def get_data_dir() -> pathlib.Path:
    """
    获取持久化数据目录（升级/重装插件不丢失配置与交接归档）。
    统一固定在 ~/.gemini/config/auto-handoff-data，确保 install.py / hook_guard.py /
    handoff_create.py / manage_config.py / cold_rescue.py 读写同一份 config.json 与 state/，
    避免仅在 hook 进程注入 PLUGIN_DATA 导致配置分裂。
    """
    env_override = os.environ.get("AUTO_HANDOFF_DATA_DIR", "").strip()
    if env_override:
        return pathlib.Path(env_override).expanduser().resolve()
    return (pathlib.Path.home() / ".gemini" / "config" / "auto-handoff-data").resolve()


def get_config_path() -> pathlib.Path:
    return get_data_dir() / "config.json"


def get_state_dir() -> pathlib.Path:
    return get_data_dir() / "state"


def get_archive_dir() -> pathlib.Path:
    return get_data_dir() / "archives"


def get_rescue_dir() -> pathlib.Path:
    return get_data_dir() / "rescues"


def get_log_file() -> pathlib.Path:
    return get_data_dir() / "logs" / "hook_guard.log"


def get_pending_archives_path() -> pathlib.Path:
    return get_data_dir() / "pending_archives.json"


def get_latest_blocked_path() -> pathlib.Path:
    return get_data_dir() / "latest_blocked.json"


def get_tag_sync_meta_path() -> pathlib.Path:
    return get_data_dir() / "tag_sync_meta.json"


def load_tag_sync_meta() -> dict[str, Any]:
    p = get_tag_sync_meta_path()
    try:
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception as e:
        log_line(f"load_tag_sync_meta error: {e}")
    return {}


def save_tag_sync_meta(meta: dict[str, Any]) -> None:
    try:
        _write_json_atomic(get_tag_sync_meta_path(), meta)
    except Exception as e:
        log_line(f"save_tag_sync_meta error: {e}")


def strip_cold_prefix(title: str, prefix: str = "🧊 ") -> str:
    """剥离标题开头可能存在的冷窗冰块前缀（防重复叠加，建新窗时自动还原干净标题）。"""
    s = (title or "").strip()
    pref = prefix or "🧊 "
    pref_bare = pref.strip()
    while s:
        if pref and s.startswith(pref):
            s = s[len(pref):].lstrip()
        elif pref_bare and s.startswith(pref_bare):
            s = s[len(pref_bare):].lstrip()
        elif s.startswith("🧊"):
            s = s[1:].lstrip()
        else:
            break
    return s


def _scan_latest_user_input_step(p: pathlib.Path, tail_bytes: int | None) -> int:
    """从指定 transcript 文件的尾部窗口（或全文件流式）扫描最后一条带 step_index 的真实 USER_INPUT。未找到返回 -1。"""
    if not p.exists() or not p.is_file():
        return -1
    latest_step = -1
    try:
        size = p.stat().st_size
        if tail_bytes is not None and size > tail_bytes:
            with p.open("rb") as f:
                f.seek(size - tail_bytes)
                f.readline()
                chunk = f.read().decode("utf-8", errors="ignore")
            lines_iter = chunk.splitlines()
        else:
            lines_iter = None

        if lines_iter is not None:
            for raw in lines_iter:
                if '"USER_INPUT"' not in raw:
                    continue
                try:
                    obj = json.loads(raw)
                except Exception:
                    continue
                if obj.get("type") == "USER_INPUT" and str(obj.get("source") or "") != "SYSTEM":
                    if obj.get("step_index") is not None:
                        step = int(obj["step_index"])
                        if step > latest_step:
                            latest_step = step
        else:
            with p.open("r", encoding="utf-8", errors="ignore") as f:
                for raw in f:
                    if '"USER_INPUT"' not in raw:
                        continue
                    try:
                        obj = json.loads(raw)
                    except Exception:
                        continue
                    if obj.get("type") == "USER_INPUT" and str(obj.get("source") or "") != "SYSTEM":
                        if obj.get("step_index") is not None:
                            step = int(obj["step_index"])
                            if step > latest_step:
                                latest_step = step
    except Exception as e:
        log_line(f"read_latest_user_input_step error: {e}")
    return latest_step


def read_latest_user_input_step(transcript_path: str) -> int:
    """
    提取最后一条带 step_index 的真实 USER_INPUT 步号（首条可为 0，未找到返回 -1）。
    热路径先读尾部 256 KB（<1ms）；若长任务工具日志撑过 256 KB 导致未命中，
    自动优先回退同目录紧凑版 transcript.jsonl，最后全文件流式兜底，杜绝长窗误丢 USER_INPUT。
    """
    if not transcript_path:
        return -1
    p = pathlib.Path(transcript_path)
    step = _scan_latest_user_input_step(p, TAIL_READ_BYTES)
    if step >= 0:
        return step

    # 若传入的是体积较大的 transcript_full.jsonl，优先回退同目录紧凑版 transcript.jsonl
    compact_p = p.parent / "transcript.jsonl"
    if p.name != "transcript.jsonl" and compact_p.exists() and compact_p.is_file():
        step = _scan_latest_user_input_step(compact_p, TAIL_READ_BYTES)
        if step >= 0:
            return step
        step = _scan_latest_user_input_step(compact_p, None)
        if step >= 0:
            return step

    # 仅当原文件确实大于 256 KB 时才需全文件兜底扫一次
    try:
        if p.exists() and p.is_file() and p.stat().st_size > TAIL_READ_BYTES:
            return _scan_latest_user_input_step(p, None)
    except Exception:
        pass
    return -1


def _write_json_atomic(path: pathlib.Path, obj: Any) -> None:
    """多进程/多窗口并发安全的原子 JSON 写入（PID+随机后缀防撞锁 + Windows 短退避重试）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
    content = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
    try:
        tmp.write_text(content, encoding="utf-8")
        last_err: Exception | None = None
        for delay in (0.0, 0.02, 0.06, 0.12):
            if delay > 0:
                time.sleep(delay)
            try:
                tmp.replace(path)
                return
            except (PermissionError, OSError) as e:
                last_err = e
        if last_err is not None:
            raise last_err
    finally:
        if tmp.exists():
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass


def load_pending_archives() -> dict[str, dict[str, Any]]:
    """读取待延迟归档的旧窗口队列（key=old_cid）。"""
    p = get_pending_archives_path()
    try:
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception as e:
        log_line(f"load_pending_archives error: {e}")
    return {}


def save_pending_archives(queue: dict[str, dict[str, Any]]) -> None:
    try:
        _write_json_atomic(get_pending_archives_path(), queue)
    except Exception as e:
        log_line(f"save_pending_archives error: {e}")


def enqueue_pending_archive(old_cid: str, new_cid: str, new_title: str) -> None:
    if not old_cid:
        return
    queue = load_pending_archives()
    queue[old_cid] = {
        "old_cid": old_cid,
        "new_cid": new_cid,
        "new_title": new_title,
        "queued_at": get_now_utc().isoformat(),
    }
    save_pending_archives(queue)


def remove_pending_archive(old_cid: str) -> None:
    if not old_cid:
        return
    queue = load_pending_archives()
    if old_cid in queue:
        queue.pop(old_cid, None)
        save_pending_archives(queue)


def load_latest_blocked() -> dict[str, Any]:
    """读取最近一次被 0-Token 拦截的窗口与用户原话。"""
    p = get_latest_blocked_path()
    try:
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception as e:
        log_line(f"load_latest_blocked error: {e}")
    return {}


def save_latest_blocked(record: dict[str, Any]) -> None:
    try:
        _write_json_atomic(get_latest_blocked_path(), record)
    except Exception as e:
        log_line(f"save_latest_blocked error: {e}")


def clear_latest_blocked(match_conv_id: str = "") -> None:
    p = get_latest_blocked_path()
    if not p.exists():
        return
    try:
        if match_conv_id:
            cur = load_latest_blocked()
            if cur.get("conv_id") != match_conv_id and cur.get("target_new_cid") != match_conv_id:
                return
        p.unlink(missing_ok=True)
    except Exception as e:
        log_line(f"clear_latest_blocked error: {e}")


def build_config_from_preset(preset_name: str = "5x") -> dict[str, Any]:
    """根据预设名构造完整默认配置字典。"""
    key = (preset_name or "5x").strip().lower()
    if key not in PRESETS:
        key = "5x"
    p = PRESETS[key]
    return {
        "enabled": True,
        "preset": key,
        "mode": "hybrid",
        "archive_old_conversation": True,
        "archive_timing": "deferred",
        "thresholds": copy.deepcopy(p["thresholds"]),
        "soft_repeat_step": p["soft_repeat_step"],
        "idle_handoff": copy.deepcopy(p["idle_handoff"]),
        "skip_subagents": True,
        "keep_handoff_archives": True,
        "include_last_reply": True,
        "last_reply_max_chars": 6000,
    }


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_config() -> dict[str, Any]:
    """加载持久化配置；不存在时自动回退到默认 5x 均衡配置。"""
    cfg = build_config_from_preset("5x")
    cfg_path = get_config_path()
    try:
        if cfg_path.exists():
            user_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(user_cfg, dict):
                cfg = _deep_merge(cfg, user_cfg)
    except Exception as e:
        log_line(f"load_config error: {e}")
    return cfg


def save_config(cfg: dict[str, Any]) -> pathlib.Path:
    """原子保存配置文件。"""
    cfg_path = get_config_path()
    _write_json_atomic(cfg_path, cfg)
    return cfg_path


def log_line(msg: str) -> None:
    """写入轻量运行日志（超过 256 KB 自动截断防膨胀）。"""
    try:
        log_file = get_log_file()
        log_file.parent.mkdir(parents=True, exist_ok=True)
        if log_file.exists() and log_file.stat().st_size > 262144:
            log_file.write_text("", encoding="utf-8")
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with log_file.open("a", encoding="utf-8") as f:
            f.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


def load_state(conv_id: str) -> dict[str, Any]:
    if not conv_id:
        return {}
    p = get_state_dir() / f"{conv_id}.json"
    try:
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def save_state(conv_id: str, state: dict[str, Any]) -> None:
    if not conv_id:
        return
    try:
        p = get_state_dir() / f"{conv_id}.json"
        _write_json_atomic(p, state)
    except Exception as e:
        log_line(f"save_state error: {e}")


def get_brain_roots() -> list[pathlib.Path]:
    """获取跨客户端形态（Antigravity 2.0 / IDE / CLI）的 brain 根目录列表。"""
    env_brain = os.environ.get("AUTO_HANDOFF_BRAIN_DIR", "").strip()
    if env_brain:
        p = pathlib.Path(env_brain).expanduser().resolve()
        return [p] if p.exists() else []
    home = pathlib.Path.home()
    roots: list[pathlib.Path] = []
    for product_dir in ("antigravity", "antigravity-ide", "antigravity-cli"):
        cand = home / ".gemini" / product_dir / "brain"
        if cand.exists() and cand.is_dir():
            roots.append(cand)
    return roots


def find_transcript_path(conv_id: str, hint_path: str = "") -> str:
    """跨客户端形态（Antigravity 2.0 / IDE / CLI）定位当前会话的 transcript.jsonl。"""
    if hint_path:
        hp = pathlib.Path(hint_path)
        if hp.exists() and hp.is_file():
            return str(hp)
    if not conv_id:
        return ""
    for brain_root in get_brain_roots():
        cand = brain_root / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
        if cand.exists() and cand.is_file():
            return str(cand)
    return ""


def parse_iso_timestamp(ts_str: str) -> datetime.datetime | None:
    """将 ISO8601 时间字符串解析为带 UTC 时区的 datetime。"""
    if not ts_str:
        return None
    s = ts_str.strip().replace("Z", "+00:00")
    try:
        dt = datetime.datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(datetime.timezone.utc)
    except Exception:
        return None


def get_now_utc() -> datetime.datetime:
    """获取当前 UTC 时间（支持 AUTO_HANDOFF_NOW_ISO 环境变量用于自动化测试）。"""
    override = os.environ.get("AUTO_HANDOFF_NOW_ISO", "").strip()
    if override:
        parsed = parse_iso_timestamp(override)
        if parsed is not None:
            return parsed
    return datetime.datetime.now(datetime.timezone.utc)


def format_idle_duration(minutes: float) -> str:
    """将闲置分钟数格式化为易读中文。"""
    if minutes >= 90:
        return f"约 {minutes / 60.0:.1f} 小时"
    return f"约 {int(round(minutes))} 分钟"


def is_transcript_subagent(transcript_path: str) -> bool | None:
    """纯本地 0ms 首行识别是否为子代理/Swarm Worker，无法判断时返回 None。"""
    if not transcript_path:
        return None
    tp = pathlib.Path(transcript_path)
    if not tp.exists() or not tp.is_file():
        return None
    try:
        with tp.open("r", encoding="utf-8", errors="ignore") as f:
            first_line = f.readline().strip()
        if not first_line:
            return None
        first_obj = json.loads(first_line)
        src = str(first_obj.get("source") or "")
        typ = str(first_obj.get("type") or "")
        if src == "SYSTEM" and typ == "SYSTEM_MESSAGE":
            return True
        if src == "USER_EXPLICIT" and typ == "USER_INPUT":
            return False
    except Exception:
        pass
    return None


def _extract_planner_responses(p: pathlib.Path, tail_bytes: int | None) -> list[dict[str, Any]]:
    """从指定文件的尾部窗口（或全文件流式）提取 PLANNER_RESPONSE 记录。"""
    if not p.exists() or not p.is_file():
        return []
    records: list[dict[str, Any]] = []
    try:
        size = p.stat().st_size
        if tail_bytes is not None and size > tail_bytes:
            with p.open("rb") as f:
                f.seek(size - tail_bytes)
                f.readline()  # 丢弃可能截断的首行
                chunk = f.read().decode("utf-8", errors="ignore")
            lines_src = chunk.splitlines()
        else:
            lines_src = None

        def _parse_line(raw: str) -> None:
            if '"PLANNER_RESPONSE"' not in raw:
                return
            try:
                obj = json.loads(raw)
            except Exception:
                return
            if obj.get("type") != "PLANNER_RESPONSE":
                return
            inp = int(obj.get("input_tokens") or 0)
            cr = int(obj.get("cache_read_tokens") or 0)
            out = int(obj.get("output_tokens") or 0)
            ctx = inp + cr + out
            if ctx <= 0:
                return
            records.append(
                {
                    "input_tokens": inp,
                    "cache_read_tokens": cr,
                    "output_tokens": out,
                    "total_in": inp + cr,
                    "context_tokens": ctx,
                    "model": str(obj.get("model") or ""),
                    "step_index": int(obj.get("step_index") or 0),
                    "timestamp": str(obj.get("timestamp") or obj.get("created_at") or ""),
                }
            )

        if lines_src is not None:
            for raw in lines_src:
                _parse_line(raw)
        else:
            with p.open("r", encoding="utf-8", errors="ignore") as f:
                for raw in f:
                    _parse_line(raw)
    except Exception as e:
        log_line(f"read_tail_planner_responses error: {e}")
    return records


def read_tail_planner_responses(transcript_path: str) -> list[dict[str, Any]]:
    """
    提取 transcript 中尾部最新的 PLANNER_RESPONSE 记录（按时间顺序）。
    默认仅读末尾 256 KB 保持毫秒级开销；若单次超大工具输出（>256 KB）挤出尾部窗口，
    自动回退紧凑版 transcript.jsonl 或渐进扩大至 1 MB / 4 MB / 全文件，杜绝监控失明。
    """
    if not transcript_path:
        return []
    p = pathlib.Path(transcript_path)
    records = _extract_planner_responses(p, TAIL_READ_BYTES)
    if records:
        return records

    compact_p = p.parent / "transcript.jsonl"
    if p.name != "transcript.jsonl" and compact_p.exists() and compact_p.is_file():
        for win in (TAIL_READ_BYTES, 1024 * 1024, None):
            records = _extract_planner_responses(compact_p, win)
            if records:
                return records

    try:
        size = p.stat().st_size if (p.exists() and p.is_file()) else 0
    except Exception:
        size = 0
    if size > TAIL_READ_BYTES:
        for win in (1024 * 1024, 4 * 1024 * 1024, None):
            records = _extract_planner_responses(p, win)
            if records:
                return records
    return []


def classify_model_family(model_name: str) -> tuple[str, str]:
    """根据模型标识归类阈值档位，返回 (family_key, 人类可读展示名)。"""
    low = (model_name or "").lower()
    if any(k in low for k in ("claude", "opus", "sonnet", "haiku")):
        if "opus" in low:
            return "claude", "Claude Opus"
        if "sonnet" in low:
            return "claude", "Claude Sonnet"
        if "haiku" in low:
            return "claude", "Claude Haiku"
        return "claude", "Claude"
    if "gemini" in low or low in ("pro", "flash", "flash_lite"):
        if "neon" in low:
            return "gemini", "Gemini 4 Neon"
        if "carbon" in low:
            return "gemini", "Gemini 4 Carbon"
        if "hydrogen" in low:
            return "gemini", "Gemini 4 Hydrogen"
        return "gemini", "Gemini"
    return "default", model_name or "当前模型"


def format_k(tokens: int) -> str:
    """将 token 数量格式化为直观的 K 单位。"""
    return f"{tokens / 1000:.0f}K"


def _is_handoff_notice_reply(text: str) -> bool:
    """判断一段助手回复是否仅为交接跳转通知或简短过渡语，而非真正的业务答复。"""
    s = (text or "").strip()
    if not s:
        return True
    if "conversation://" in s and any(
        k in s for k in ("点击进入新接力窗口", "已自动建好接力新窗", "点击进入离线救援新窗口", "已达硬切线")
    ):
        return True
    return False


def _is_manual_handoff_command(text: str) -> bool:
    """判断用户最后一句是否为简短的手动触发交接口令（例如“交接开新窗”）。"""
    s = (text or "").strip()
    if not s:
        return False
    if "<USER_REQUEST>" in s:
        import re

        parts = re.findall(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", s, re.S)
        if parts:
            s = "\n".join(p.strip() for p in parts if p.strip()).strip()
    if len(s) > 40:
        return False
    return any(k in s for k in ("交接开新窗", "趁热封箱", "换新窗", "开新窗交接", "hand off", "handoff"))


def read_last_substantive_reply(
    conv_id: str,
    transcript_path: str = "",
    max_chars: int = 6000,
) -> dict[str, Any]:
    """
    纯本地提取旧窗口交接前的「最后一条实质 AI 回复原文」（防切窗或归档前用户没看清）。
    优先读取同目录 transcript_full.jsonl（避免 compact 版截断），若不存在则回退 transcript.jsonl。
    算法精准跳过：
    1. Stop 钩子注入 `[AUTO-HANDOFF` 之后生成的过渡语/工具调用步；
    2. 用户发“交接开新窗”手动口令之后的过渡语；
    3. 仅包含新窗跳转链接的交接提示消息。
    """
    tp_str = find_transcript_path(conv_id, transcript_path)
    if not tp_str:
        return {"text": "", "step_index": 0, "timestamp": "", "truncated": False}

    tp = pathlib.Path(tp_str)
    full_tp = tp.parent / "transcript_full.jsonl"
    target_path = full_tp if (full_tp.exists() and full_tp.is_file()) else tp

    entries: list[dict[str, Any]] = []
    try:
        size = target_path.stat().st_size
        read_limit = max(TAIL_READ_BYTES * 2, 524288)
        with target_path.open("rb") as f:
            if size > read_limit:
                f.seek(size - read_limit)
                f.readline()
            chunk = f.read().decode("utf-8", errors="ignore")
        for raw in chunk.splitlines():
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if isinstance(obj, dict):
                entries.append(obj)
    except Exception as e:
        log_line(f"read_last_substantive_reply error: {e}")
        return {"text": "", "step_index": 0, "timestamp": "", "truncated": False}

    if not entries:
        return {"text": "", "step_index": 0, "timestamp": "", "truncated": False}

    # 1. 定位最后一个 [AUTO-HANDOFF 系统触发消息（且其后无新的真实用户输入）
    cutoff_idx = len(entries)
    last_user_idx = -1
    last_user_text = ""
    for i, obj in enumerate(entries):
        typ = str(obj.get("type") or "")
        src = str(obj.get("source") or "")
        if typ == "USER_INPUT" and src != "SYSTEM":
            last_user_idx = i
            raw_u = obj.get("content") or obj.get("text") or obj.get("user_input") or ""
            if isinstance(raw_u, list):
                raw_u = "\n".join(str(x.get("text") if isinstance(x, dict) else x) for x in raw_u)
            last_user_text = str(raw_u)

    # 1. 仅在 Stop 钩子真正发起交接指令处截断，绝不被 PreInvocation 的软警戒/冷窗/打标提示条误截断最新回复
    stop_handoff_markers = (
        "[AUTO-HANDOFF 硬红线已触发]",
        "[AUTO-HANDOFF 冷窗防烧额已触发]",
    )
    for i in range(len(entries) - 1, -1, -1):
        obj = entries[i]
        if str(obj.get("type") or "") == "SYSTEM_MESSAGE":
            c = str(obj.get("content") or "")
            if any(m in c for m in stop_handoff_markers) and i > last_user_idx:
                cutoff_idx = i
                break

    # 2. 若未由 Stop 钩子触发，而是用户最后发了“交接开新窗”短口令，同样截断到该口令之前
    if cutoff_idx == len(entries) and last_user_idx >= 0 and _is_manual_handoff_command(last_user_text):
        cutoff_idx = last_user_idx

    def _pick_from(slice_entries: list[dict[str, Any]]) -> dict[str, Any] | None:
        fallback_with_tools: dict[str, Any] | None = None
        for obj in reversed(slice_entries):
            if str(obj.get("type") or "") != "PLANNER_RESPONSE":
                continue
            content = str(obj.get("content") or "").strip()
            if not content or _is_handoff_notice_reply(content):
                continue
            # 优先选无 tool_calls 的正式最终答复；若无，则降级取带 tool_calls 的可见文本
            if not obj.get("tool_calls"):
                return obj
            if fallback_with_tools is None:
                fallback_with_tools = obj
        return fallback_with_tools

    chosen = _pick_from(entries[:cutoff_idx])
    if chosen is None and cutoff_idx < len(entries):
        chosen = _pick_from(entries)

    if chosen is None:
        return {"text": "", "step_index": 0, "timestamp": "", "truncated": False}

    raw_text = str(chosen.get("content") or "").strip()
    truncated = False
    cap = max(int(max_chars or 6000), 500)
    if len(raw_text) > cap:
        head = int(cap * 0.72)
        tail = max(cap - head - 48, 200)
        raw_text = (
            raw_text[:head].rstrip()
            + "\n\n...（中段内容较长已节选省略，完整原记录可点顶部旧窗回溯链接查阅）...\n\n"
            + raw_text[-tail:].lstrip()
        )
        truncated = True

    return {
        "text": raw_text,
        "step_index": int(chosen.get("step_index") or 0),
        "timestamp": str(chosen.get("created_at") or chosen.get("timestamp") or ""),
        "truncated": truncated,
    }
