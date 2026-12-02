---
name: auto-handoff
description: 当触发 [AUTO-HANDOFF 硬红线已触发] / [AUTO-HANDOFF 冷窗防烧额已触发] / [AUTO-HANDOFF 静默收尾] / [AUTO-HANDOFF 静默冷窗打标] 钩子指令，或用户主动要求「交接开新窗 / 窗口太长了换新窗 / 趁热封箱 / 救援冷窗 / 扫一下我的冷窗 / 给冷窗加冰块标记 / 清理冷窗标记 / 离线救援冷窗 / 开启或关闭冷窗拦截 / 查看或修改自动交接配置与档位（Pro/5x/20x）」时使用。支持无损交接建新窗（延迟安全归档防打断打字）、冷窗 🧊 标题前缀自动打标与 0-Token 扣费前秒拦、免 ID 一键带字续聊与实时配置管理。
---

# 自动长窗交接、🧊 冷窗打标与 0-Token 拦截规程（Auto-Handoff v1.2.5）

## 适用场景
1. **自动触发（硬红线 / 半凉缓存失效）**：`Stop` 钩子注入 `[AUTO-HANDOFF 硬红线已触发]` 或 `[AUTO-HANDOFF 冷窗防烧额已触发]` 指令。
2. **新窗静默收尾归档**：用户切进新接力窗发第 1 条消息时，钩子注入 `[AUTO-HANDOFF 静默收尾]` 指令，顺手运行 `--archive-pending` 自动归档旧窗（防打断旧窗打字）。
3. **4 字极速救援冷窗（免输 ID、自动带走原话）**：冷窗被 0-Token 拦截后，用户在新窗说「**救援冷窗**」「救援刚才冷窗」「把刚才冷窗搬过来」。
4. **手动热窗交接 / 冷窗雷达**：用户说「交接开新窗」「下班前趁热封箱」「扫一下我的冷窗」「离线救援冷窗 <8位ID>」。
5. **自然语言改配置**：用户说「查看自动交接配置」「切到 Pro / 5x / 20x 档」「改成切窗延迟归档 / 立即归档」「开启冷窗防暴击拦截（cold_block）/ 改回趁热交接（after_warmup）/ 仅提醒」。

---

## 场景 A：执行当前窗口无损交接（严格 3 步收口）

### 第 1 步：编写高信息密度交接包
使用 `write_file` 将完整接力上下文写入本会话 scratch 目录：
`<Artifact Directory Path>/scratch/handoff_payload.md`

交接包固定包含以下 6 个板块（无内容板块可写“无”）：
1. **当前角色与核心目标**：正在做什么项目/任务、工作区绝对路径。
2. **已完成进展与实测基线**：已经干完且验证过的事项、关键实测数值/状态。
3. **关键决策与已对齐偏好**：用户已经拍板的方案、参数或拒绝的路线。
4. **涉及的核心文件与改动清单**：关键文件绝对路径及当前状态。
5. **绝对保护红线与避坑铁律**：绝不能碰的文件、进程、配置或高危操作。
6. **下一步明确待办**：紧接着要干的 1~3 件事（若已完工待命则写明）。

### 第 2 步：一键创建新窗口并按策略处理旧窗归档
运行 `~/.gemini/config/plugins/auto-handoff/scripts/handoff_create.py`（钩子自动触发时直接使用钩子给出的完整命令）：

- **Windows（PowerShell）**：
  ```powershell
  [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
  py -3 -X utf8 "$HOME\.gemini\config\plugins\auto-handoff\scripts\handoff_create.py" --payload "<Artifact Directory Path>\scratch\handoff_payload.md"
  ```
  *(若无 `py` 启动器，请改用 `python -X utf8` 或在引号路径前加 `& `，如 `& "<python.exe绝对路径>" -X utf8 ...`)*
- **macOS / Linux**：
  ```bash
  python3 "$HOME/.gemini/config/plugins/auto-handoff/scripts/handoff_create.py" --payload "<Artifact Directory Path>/scratch/handoff_payload.md"
  ```

可选参数：`--model <模型ID或别名>`、`--title "<自定义标题>"`、`--archive-now`（立即归档旧窗）、`--no-archive`（不归档）、`--no-last-reply`（本次不附带旧窗最后一条回复）。
*(默认开启 `deferred` 延迟安全归档与 `include_last_reply` 无损承接：建好新窗后绝不突然踢走旧窗输入框，且脚本会自动从旧窗日志提取交接前最后一条实质 AI 回复原文带入新窗首条接棒回复，防用户切窗前没看清；待用户切进新窗发话时自动静默归档旧窗。)*

### 第 3 步：简洁交付并立即收尾
从返回 JSON 中取出 `markdown_link`，用 **2~4 行简体中文**汇报触发原因与归档状态并醒目给出可点击新窗口链接，随后**立即结束回复**。

---

## 场景 B：一键救援冷窗 & 0-Token 冷窗雷达

调用 `~/.gemini/config/plugins/auto-handoff/scripts/cold_rescue.py`：

1. **4 字极速救援刚才被拦的冷窗（免输 ID、自动带走用户刚发的话）**：
   当用户说「**救援冷窗**」或「救援刚才冷窗」时，直接运行：
   ```bash
   python3 "<插件目录>/scripts/cold_rescue.py" rescue --latest
   ```
   *(Windows 使用 `python -X utf8`)*
   - 脚本会自动读取 `latest_blocked.json` 中的冷窗 ID 与**用户刚才被拦下的那段原话**，在原项目/同模型下创建干净新窗（直塞脱水精华与用户原话，让新窗直接开始回答刚才的问题）并**立即自动归档旧冷窗**；
   - 拿到 `markdown_link` 后，用 2 行简短中文给出直达链接，告知旧冷窗已归档且新窗已带着刚才的话开始处理。
2. **扫一下本机高危冷窗并自动补标 `🧊 ` 前缀（0 Token）**：
   ```bash
   python3 "<插件目录>/scripts/cold_rescue.py" scan
   ```
   整理为简洁表格（标题、短 ID、体积、闲置时长、风险等级）供用户挑选。
3. **手动给所有高危冷窗加/摘 `🧊 ` 侧边栏标题前缀**：
   - 自动加标（恢复热聊的自动摘标）：`python3 "<插件目录>/scripts/cold_rescue.py" tag`
   - 一键摘除全部 `🧊 ` 前缀：`python3 "<插件目录>/scripts/cold_rescue.py" tag --clean`
4. **指定任意旧冷窗离线搬家**：
   ```bash
   python3 "<插件目录>/scripts/cold_rescue.py" rescue --conv <完整ID或8位前缀>
   ```

---

## 场景 C：查看或调整配置（即时生效，无需重启）

调用 `~/.gemini/config/plugins/auto-handoff/scripts/manage_config.py`：

- **查看当前状态与阈值**：`... manage_config.py show`
- **一键切换订阅档位预设**：`... manage_config.py preset pro` / `5x` / `20x`
- **切换归档时机**：
  - 默认切窗后自动静默归档（防打断打字）：`... manage_config.py set --archive-timing deferred`
  - 交接当场立即归档：`... manage_config.py set --archive-timing immediate`
  - 开关旧窗自动归档：`... manage_config.py set --archive-old true|false`
  - 开关新窗自动带出上次完整回复：`... manage_config.py set --include-last-reply true|false`
- **切换冷窗处理模式**：
  - 默认扣费前 0-Token 拦截提醒：`... manage_config.py set --idle-mode cold_block`
  - 先答完再趁热自动交接：`... manage_config.py set --idle-mode after_warmup`
  - 仅冷窗提醒不自动切：`... manage_config.py set --idle-mode remind_only`
