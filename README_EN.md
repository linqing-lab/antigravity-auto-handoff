# Auto-Handoff · Context Handoff, Cold-Window Radar & 0-Token Offline Rescue for Google Antigravity (v1.1.0)

[中文文档](./README.md) | **English**

> A lightweight, local-first context & quota guardrail plugin for **Google Antigravity**:
> **Auto-monitor long sessions → distill a high-density handoff brief → create a clean continuation thread (same project/group/model) → archive the old thread**, now with **0-Token Cold-Window Radar & Offline Rescue**, optional **`cold_block` cold-start circuit breaker**, and **Pro / 5x / 20x** one-click presets.
>
> Built strictly with **Python 3.9+ standard library** — zero third-party packages, zero external network calls, zero data upload. Works on Windows, macOS, and Linux.

---

## 1. What Problem Does It Solve?

Long-running agent sessions suffer from two hidden quota drains and quality killers:

1. **Context Bloat, `>200K` Tiered Pricing & Attention Drift**: Once a thread passes 160K–200K+ tokens, every turn drags a massive prompt history while attention degrades.
2. **Cold-Window Prompt Cache Misses**: During active chat, server-side prompt cache hit rates stay at **98%–99%**. Leave a bloated 250K–380K thread idle for 25–60+ minutes (or ~5 minutes on Claude), and sending even a single word like `"continue"` triggers a **full uncached input charge** across the entire history.

**Auto-Handoff v1.1.0 gives you two complementary layers of protection:**

- **📏 Live Watermark & Cold Notices**: Appends clean one-line footers (`📏` context watermark / `🧊` cold-window alert) without breaking your flow.
- **🚀 Lossless Hard-Limit Auto-Handoff**: At clean turn boundaries (`NO_TOOL_CALL`, `fullyIdle != false`), distills a 6-section brief, spawns a clean continuation conversation via local `ConversationService` (inheriting project, group, and model), and archives the old thread.
- **🧊 Three Cold-Window Protection Modes**:
  1. **`after_warmup` *(Default, seamless)***: Answers your returning message first (warming cache back to ~99%), then inspects the **actual first-step cache hit rate** in `transcript.jsonl`. Only triggers a slim handoff if the cache genuinely missed (`hit_rate < 30%`); **silently stays put if the cache was still warm**.
  2. **`cold_block` *(Max savings circuit breaker)***: If you message a deeply cold, bloated thread (default: ≥60m Gemini / ≥15m Claude), `PreInvocation` **blocks the turn before any LLM billing (0 tokens)**, distills a ~10K offline brief locally, and tells you how to rescue it for ~30K — or simply resend once to bypass and continue in place.
  3. **`remind_only`**: Footer warning only; you decide when to hand off.
- **📡 0-Token Cold-Window Radar & Offline Rescue (Skip 350K Cold-Start Penalties!)**:
  - Ask `"Scan my cold windows"` from any thread to list all unarchived bloated idle threads at **0 token cost**.
  - Ask `"Offline rescue cold window <short-id>"` to strip 95% of tool/thinking noise locally in Python (**0 tokens**), turning a 350K frozen thread into a clean ~10K–15K brief that launches a fresh same-project thread and archives the old one — **saving 90%–95% on that cold start**.
- **🛡️ Safety Fuses**: Pure local 0ms subagent & Swarm Worker skip, 4-layer anti-loop fuses, never wakes dead threads in the background, and fails open so hooks never stall your chat.

---

## 2. Exact Per-Operation Cost Breakdown

Using a typical **`250K`-token** thread with mainstream billing weights (`Uncached Input = 1x`, `Cache Read = 0.15x`, `Output = 6x`):

| Operation | Trigger | Breakdown | Equivalent Uncached Cost | Payback & Savings |
|---|---|---|---:|---|
| **Background monitoring (below threshold)** | Automatic | Local 256 KB tail read, 0 model calls | **0** | Always free |
| **Footer `📏` / `🧊` reminder line** | Automatic | Appended to existing reply (~130 tokens) | **~0.4K** | Negligible |
| **Hard-limit auto-handoff** | Automatic | 2K brief over **99% warm cache** (~50K) + fresh thread pickup (~20K) | **~65K–75K**<br>*(≈ 1.5–2 warm turns)* | Breaks even in **3–4 turns**, then saves 60%–80% per turn |
| **Cold-window warm-then-slim handoff** | Automatic | Runs right after your returning reply warms cache back to 99% | **~65K–75K extra** | Avoiding even **1** future 250K cold start nets 180K+ saved |
| **🔥 0-Token Offline Rescue (v1.1.0)** | Radar / `cold_block` | **0 calls to the cold thread!** Distills 350K → ~12K locally, opens fresh thread | **~30K–35K total** | vs. a 350K uncached cold hit (~700K at `>200K` tier): **saves 90%–95% immediately** |

---

## 3. Preset Tiers & Expected Net Savings

Telemetry across 934 real idle gaps shows Gemini cache miss rates jump from `3%` (`0–10m`) to `44.4%` (`25–45m`) and `83.3%` (`60m+`), while Claude expires around ~5m. v1.1.0 tunes all presets to these exact inflection points (protected by `require_cache_miss: true` to prevent false triggers):

| Preset | Best For | Gemini Soft / Hard | Claude Soft / Hard | Cold Check Threshold (w/ real cache-miss check) | Est. Net Savings (incl. `>200K` tier) |
|---|---|---:|---:|---|---|
| **`pro`** | Pro plan (tightest quota) | 120K / **160K** | 75K / **100K** | Gemini 25m & 80K<br>Claude 6m & 50K | Flat: ~25–35%<br>Tiered: **~45–55%** |
| **`5x`** *(Default)* | 5x / Balanced value | 150K / **200K** | 90K / **120K** | Gemini 30m & 100K<br>Claude 8m & 60K | Flat: ~20–25%<br>Tiered: **~40–45%** |
| **`20x`** | 20x Ultra (long sessions) | 220K / **320K** | 120K / **160K** | Gemini 30m & 150K<br>Claude 10m & 80K | Flat: ~6–15%<br>Tiered: **~15–20%** |

*(Heavy **Claude** users typically gain an extra **10%–20%** savings on top due to shorter cache TTLs.)*

---

## 4. 30-Second Installation

**Requirement**: **Python 3.9+** (no `pip install` needed).

> **📥 Download**: Grab **`auto-handoff-plugin-v1.1.0.zip`** from the [Latest Release page](https://github.com/linqing-lab/antigravity-auto-handoff/releases/latest), or clone:
> ```bash
> git clone https://github.com/linqing-lab/antigravity-auto-handoff.git
> ```

- **macOS / Linux**: `cd auto-handoff-plugin && chmod +x install.sh && ./install.sh`
- **Windows**: Extract and double-click **`一键安装.bat`** (or run `py -3 install.py`)
- **CLI / Upgrade**: `python3 install.py --preset 5x` (add `--force-config` to refresh existing `config.json` with latest preset values)

---

## 5. Natural-Language Commands

| Goal | Example Prompt |
|---|---|
| Scan all cold bloated threads (0 tokens) | `"Scan my cold windows"` / `"扫一下我的冷窗"` |
| Offline-rescue a cold thread (skip cold hit) | `"Offline rescue cold window <short-id>"` / `"离线救援冷窗 <ID>"` |
| Manual handoff right now | `"Hand off to a fresh window"` / `"交接开新窗"` |
| Switch preset tier | `"Switch auto-handoff to the Pro / 5x / 20x preset"` |
| Enable cold-start circuit breaker | `"Set cold-window mode to cold_block"` / `"开启冷窗防暴击拦截"` |
| Back to seamless warm-then-slim | `"Set cold-window mode to after_warmup"` |
| Reminders only / pause plugin | `"Set auto-handoff to remind-only"` / `"Disable auto-handoff"` |

---

## 6. Configuration & Uninstall

Config path: `~/.gemini/config/auto-handoff-data/config.json` (takes effect immediately on the next turn).

```json
{
  "enabled": true,
  "preset": "5x",
  "mode": "hybrid",
  "archive_old_conversation": true,
  "thresholds": {
    "gemini":  { "soft": 150000, "hard": 200000 },
    "claude":  { "soft": 90000,  "hard": 120000 },
    "default": { "soft": 120000, "hard": 160000 }
  },
  "soft_repeat_step": 50000,
  "idle_handoff": {
    "enabled": true,
    "mode": "after_warmup",
    "require_cache_miss": true,
    "cache_hit_threshold": 0.30,
    "min_idle_minutes":            { "gemini": 30, "claude": 8,  "default": 25 },
    "cold_block_min_idle_minutes": { "gemini": 60, "claude": 15, "default": 45 },
    "min_tokens":                  { "gemini": 100000, "claude": 60000, "default": 80000 }
  },
  "skip_subagents": true,
  "keep_handoff_archives": true
}
```

```bash
# Uninstall plugin (keeps config, archives & rescues)
python3 ~/.gemini/config/plugins/auto-handoff/uninstall.py

# Uninstall and purge all data
python3 ~/.gemini/config/plugins/auto-handoff/uninstall.py --purge
```

## License

[MIT](./LICENSE)
