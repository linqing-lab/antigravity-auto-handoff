# Auto-Handoff · Context Handoff, Last-Reply Carryover, 🧊 Cold-Title Tagging & 0-Token Blocking for Google Antigravity (v1.2.4)

[中文文档](./README.md) | **English**

> A lightweight, local-first context & quota guardrail plugin for **Google Antigravity**:
> **Auto-monitor long sessions → carry the last full AI reply verbatim into the fresh thread → deferred safe archiving (never interrupts your typing)**, with **automatic `🧊 ` cold-title tagging**, **default `cold_block` pre-billing 0-Token interception**, **4-char one-click carry-over rescue**, **0-Token Cold-Window Radar**, and **Pro / 5x / 20x** presets.
>
> Built strictly with **Python 3.9+ standard library** — zero third-party packages, zero external network calls, zero data upload. Works on Windows, macOS, and Linux.

---

## 1. What Problem Does It Solve?

Long-running agent sessions suffer from two hidden quota drains and quality killers:

1. **Context Bloat, `>200K` Tiered Pricing & Attention Drift**: Once a thread passes 160K–200K+ tokens, every turn drags a massive prompt history while attention degrades.
2. **Cold-Window Prompt Cache Misses**: During active chat, server-side prompt cache hit rates stay at **98%–99%**. Leave a bloated 250K–380K thread idle for 25–60+ minutes (or ~5 minutes on Claude), and sending even a single word like `"continue"` triggers a **full uncached input charge** across the entire history.

**Auto-Handoff v1.2.4 delivers last-reply carryover + zero-interruption handoffs + pre-billing cold-start protection:**

- **📏 Compact Live Notices**: One-line watermark (`📏`) / idle (`🧊`) footers without clutter.
- **📎 Verbatim Last-Reply Carryover (New in v1.2.2)**: Whenever a handoff triggers right after a long reply, `handoff_create.py` automatically extracts the last substantive AI reply from the old thread's local transcript (skipping handoff notices) and embeds it into the fresh thread's opening brief — so you never miss details even after switching windows or archiving the old thread.
- **🚀 1-Step Full-Brief Handoff + Deferred Safe Archiving (New in v1.2.0)**: Spawns a clean same-project/group/model thread with the full brief for instant 1-step pickup. **Default `archive_timing: "deferred"` never yanks your current thread away while you are typing** — it silently archives the old thread automatically once you enter the new thread and send your first message. If you accidentally send in the already-handed-off old thread during the transition, `PreInvocation` blocks it at **0 tokens**, saves your message, and gives a 2-line clickable link to the new thread.
- **🧊 Three Cold-Window Modes (`cold_block` On by Default)**:
  1. **`cold_block` *(Default — 0-Token pre-billing shield)***: Messaging a deeply cold bloated thread (default ≥60m Gemini / ≥15m Claude) is **blocked before LLM billing (0 tokens)**, distilling context & saving your prompt locally. If the hook has local RPC credentials it migrates automatically; in sandboxed hook environments it renders a crisp **2-line Markdown notice** — simply send **`救援冷窗` / `"Rescue cold window"`** in a fresh thread (no ID needed!) to carry your prompt over and archive the old thread, or resend once in place to bypass. Semi-cold gaps (30–60m Gemini) still verify actual cache hit rates so warm caches are never cut needlessly.
  2. **`after_warmup`**: Answers first to warm cache back to ~99%, then hands off only if actual `hit_rate < 30%`.
  3. **`remind_only`**: Footer notice only.
- **📡 0-Token Cold-Window Radar & Offline Rescue**: Scan all idle bloated threads at 0 token cost (`"Scan my cold windows"`) or rescue the latest blocked / any target thread (`cold_rescue.py rescue --latest`), saving **90%–95%** over a full cold-start hit.
- **🛡️ Safety Fuses**: Pure local 0ms subagent & Swarm Worker skip, 4-layer anti-loop fuses, never wakes dead threads in the background, and fails open. **New in v1.2.4**: 5-second bypass cooldown + system-wakeup detection prevents server-restart / cron auto-wakeups from punching through the 0-token cold shield or saving stale prompts into `latest_blocked.json`, and clears stale block records on handoff/archive.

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

> **📥 Download**: Grab **`auto-handoff-plugin-v1.2.4.zip`** from the [Latest Release page](https://github.com/linqing-lab/antigravity-auto-handoff/releases/latest), or clone:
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
  "archive_timing": "deferred",
  "thresholds": {
    "gemini":  { "soft": 150000, "hard": 200000 },
    "claude":  { "soft": 90000,  "hard": 120000 },
    "default": { "soft": 120000, "hard": 160000 }
  },
  "soft_repeat_step": 50000,
  "idle_handoff": {
    "enabled": true,
    "mode": "cold_block",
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
