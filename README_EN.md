# Auto-Handoff · Context Handoff & Cold-Cache Guard Plugin for Google Antigravity (v1.0.0)

[中文文档](./README.md) | **English**

> A lightweight, local-first context guardrail plugin for **Google Antigravity**:
> **Monitor context bloat & Prompt Cache misses → distill a high-density handoff brief → automatically create a fresh conversation in the same project/group/model → archive the old thread.**
>
> Built with **Python 3.9+ standard library only** — zero third-party dependencies, zero external network calls, zero data upload. Works on Windows, macOS, and Linux.

---

## 1. Why Auto-Handoff?

Long-running agent sessions suffer from two hidden quota drains and quality killers:

1. **Context Bloat, Tiered Pricing & Attention Drift**: Once a thread grows past 160K–200K+ tokens, every turn drags a massive prompt history (often crossing `>200K` higher-tier pricing thresholds) while model focus degrades.
2. **Cold-Window Prompt Cache Misses**: During continuous chat, server-side prompt cache hit rates typically stay at **98%–99%**. Leave a bloated 200K thread idle for 15–60+ minutes (or overnight), and the cache expires — sending even a single word like `"continue"` forces the model to re-process the entire 200K context at **full uncached input cost**.

**How Auto-Handoff solves both cleanly:**

- **📏 Live Context Watermark Notices**: Once a conversation passes the soft warning threshold, the agent appends a clean one-line footer (e.g., `> 📏 上下文水位提醒：当前约 160K / 200K...`) without interrupting your workflow.
- **🚀 Lossless Hard-Limit Handoff**: When a turn finishes cleanly (`NO_TOOL_CALL`, `fullyIdle != false`) past the hard cutoff, Auto-Handoff distills a structured 6-section brief (Goal / Completed Baseline / Decisions & Preferences / Core Files / Guardrails / Next Steps), calls the official local `ConversationService` to spin up a clean continuation thread inheriting the **same project, group, and model**, archives the old thread, and returns a clickable `conversation://` link.
- **🧊 Cold-Window Cache Guard ("Warm-Then-Slim", Zero Wasted Wakeups)**:
  - **Never wakes up abandoned threads in the background** (which would waste a full uncached cold start on threads you may never reopen).
  - Only when *you* return to a bloated thread after an idle gap (default: ≥45 min for Gemini / ≥15 min for Claude):
    1. Shows a non-intrusive `🧊` cold-window notice at the end of the reply;
    2. Answers your question normally first (warming the prompt cache back up to ~99%);
    3. At turn end (`Stop`), inspects the **actual first-step cache hit rate** in `transcript.jsonl`: if the cache genuinely missed (`hit_rate < 30%`), it immediately compresses the thread while the cache is hot and opens a slim new conversation; **if the server cache was still warm, it silently stays put with zero false triggers**.
- **🛡️ Production Safety Fuses**: Pure local 0ms subagent & Swarm Worker detection (always skipped), 4-layer anti-loop fuses, respects background tasks (`fullyIdle`), and fails open so hooks never block your chat.

---

## 2. Estimated Quota Savings & Preset Tiers

Based on real heavy-usage transcript telemetry (after deducting ~2.5% summary overhead; Gemini baseline — heavy **Claude** users typically save an **additional 10%–20%** due to shorter ~5 min cache TTLs):

| Preset | Best For | Gemini Soft / Hard | Claude Soft / Hard | Cold-Window Trigger (Idle & Min Tokens) | Est. Net Savings (incl. `>200K` tier) |
|---|---|---:|---:|---|---|
| **`pro`** | Pro plan (tightest quota) | 120K / **160K** | 75K / **100K** | Gemini 35m & 80K<br>Claude 10m & 50K | Flat: ~25–35%<br>Tiered: **~45–55%** |
| **`5x`** *(Default)* | 5x / Balanced value | 150K / **200K** | 90K / **120K** | Gemini 45m & 100K<br>Claude 15m & 60K | Flat: ~20–25%<br>Tiered: **~40–45%** |
| **`20x`** | 20x Ultra (long sessions) | 220K / **320K** | 120K / **160K** | Gemini 60m & 150K<br>Claude 20m & 80K | Flat: ~6–15%<br>Tiered: **~15–20%** |

> **💡 Pro Tip — "Seal While Hot"**:
> If your thread is already over 100K tokens and you're stepping away for lunch or the night, ask the agent to **"hand off to a new window"** *before* you leave. Because the cache is still ~99% warm, sealing costs almost nothing — and tomorrow you resume in a crisp ~15K thread with zero 200K cold-start penalty.

---

## 3. 30-Second Installation

**Requirement**: **Python 3.9+** (no `pip install` needed).

> **📥 Download**: Grab **`auto-handoff-plugin-v1.0.0.zip`** from the [Latest Release page](https://github.com/linqing-lab/antigravity-auto-handoff/releases/latest), or clone with:
> ```bash
> git clone https://github.com/linqing-lab/antigravity-auto-handoff.git
> ```

### macOS / Linux
```bash
cd auto-handoff-plugin   # or antigravity-auto-handoff
chmod +x install.sh && ./install.sh
```
Pick `1` (`pro`), `2` (`5x`, default), or `3` (`20x`) when prompted.

### Windows
1. Extract the zip archive;
2. Double-click **`一键安装.bat`** (or run `py -3 install.py` in PowerShell);
3. Choose preset `1` / `2` / `3` and wait for the self-check to pass.

### Non-Interactive CLI Install
```bash
python3 install.py --preset 5x
```
*(Supports `--preset pro|5x|20x` and `--force-config` to overwrite an existing `config.json`.)*

> **Clean Isolation**:
> - Plugin files live in `~/.gemini/config/plugins/auto-handoff/` (never touches your global `~/.gemini/config/hooks.json`).
> - Persistent config, session state, and Markdown handoff archives live in `~/.gemini/config/auto-handoff-data/` (preserved across upgrades).
> - The installer automatically pins your verified local Python executable path inside the plugin's `hooks.json`, avoiding Windows Store stub `python3` issues and macOS GUI `PATH` mismatches.

---

## 4. Daily Usage & Natural-Language Commands

Once installed, Auto-Handoff runs silently in the background. You can also control everything in plain language (English or Chinese) inside any Antigravity chat:

| Goal | Example Prompt |
|---|---|
| Manual handoff right now | `"Hand off to a fresh window"` / `"交接开新窗"` |
| Switch model on handoff | `"Hand off to a new window using Claude Opus"` |
| Keep old thread unarchived | `"Hand off to a new window, don't archive this one"` |
| Switch preset tier | `"Switch auto-handoff to the Pro preset"` (`pro` / `5x` / `20x`) |
| Inspect current config | `"Show my auto-handoff config"` |
| Reminders only (no auto-switch) | `"Set auto-handoff to remind-only mode"` |
| Cold-window remind-only | `"Set cold-window handoff to remind-only"` |
| Pause / resume plugin | `"Disable auto-handoff"` / `"Enable auto-handoff"` |

---

## 5. Configuration Reference (`config.json`)

Located at `~/.gemini/config/auto-handoff-data/config.json` (**changes take effect immediately on the next turn, no restart needed**):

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
    "min_idle_minutes": { "gemini": 45, "claude": 15, "default": 30 },
    "min_tokens":       { "gemini": 100000, "claude": 60000, "default": 80000 }
  },
  "skip_subagents": true,
  "keep_handoff_archives": true
}
```

- `mode`: `"hybrid"` (soft warning + automatic hard handoff) | `"remind"` (warnings only)
- `idle_handoff.mode`: `"after_warmup"` (answer first, then slim & hand off while cache is warm if first-step cache missed) | `"remind_only"` (footer reminder only)
- `idle_handoff.require_cache_miss`: when `true`, skips handoff if the server cache is still warm (`hit_rate >= cache_hit_threshold`).

---

## 6. FAQ

- **How do I toggle the plugin in the UI?**  
  Open Antigravity's **Plugins** settings panel to enable/disable `auto-handoff` with one click, or ask the agent `"Disable auto-handoff"`.
- **Will cold-window handoff discard the message I just sent after returning?**  
  **No.** It always answers your prompt completely first, checks whether the first step actually suffered a cache miss, and only triggers the clean handoff at turn completion.
- **Can I still look back at the archived conversation?**  
  Yes — every new thread includes a clickable backlink to the previous conversation (`conversation://...`), and every Markdown handoff brief is saved locally under `~/.gemini/config/auto-handoff-data/archives/`.

---

## 7. Uninstall

```bash
# Remove plugin files while keeping your config & handoff archives
python3 ~/.gemini/config/plugins/auto-handoff/uninstall.py

# Remove everything including config, state, and archives
python3 ~/.gemini/config/plugins/auto-handoff/uninstall.py --purge
```

## License

[MIT](./LICENSE)
