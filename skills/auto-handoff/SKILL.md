---
name: auto-handoff
description: 当触发 [AUTO-HANDOFF 硬红线已触发] / [AUTO-HANDOFF 冷窗防烧额已触发] 钩子指令，或用户主动要求「交接开新窗 / 窗口太长了换新窗 / 趁热封箱 / 扫一下我的冷窗 / 离线救援冷窗 / 开启冷窗防暴击拦截 / 查看或修改自动交接配置与档位（Pro/5x/20x）」时使用。支持无损交接建新窗、0-Token 冷窗雷达与离线榨汁搬家，以及实时档位与模式配置。
---

# 自动长窗交接、冷窗雷达与离线榨汁规程（Auto-Handoff v1.1.0）

## 适用场景
1. **自动触发（硬红线）**：`Stop` 钩子检测到当前对话上下文跨过硬切线，注入 `[AUTO-HANDOFF 硬红线已触发]` 指令。
2. **自动触发（冷窗防烧额）**：`Stop` 钩子检测到窗口长时间闲置且体积较胖、本轮首步实测 Prompt Cache 失效，趁刚捂热缓存注入 `[AUTO-HANDOFF 冷窗防烧额已触发]` 指令。
3. **手动热窗交接**：用户说「交接开新窗」「帮我接力到新窗口」「下班前趁热封箱」等。
4. **冷窗雷达 & 0-Token 离线榨汁搬家**：用户说「扫一下我的冷窗」「看看哪些旧窗变冷了」「把这个冷窗离线搬到新窗」「离线救援冷窗 <id>」。
5. **自然语言改配置**：用户说「查看自动交接配置」「切到 Pro 省额档 / 5x 均衡档 / 20x 宽松档」「开启冷窗防暴击拦截（cold_block）」「把冷窗改成仅提醒」「暂时关闭自动交接」等。

---

## 场景 A：执行当前窗口无损交接（严格 3 步收口）

### 第 1 步：编写高信息密度交接包
使用 `write_file` 将完整接力上下文写入本会话 scratch 目录：
`<Artifact Directory Path>/scratch/handoff_payload.md`

交接包必须精炼且不丢硬信息，固定包含以下 6 个板块（无内容板块可写“无”）：
1. **当前角色与核心目标**：正在做什么项目/任务、工作区绝对路径。
2. **已完成进展与实测基线**：已经干完且验证过的事项、关键实测数值/状态。
3. **关键决策与已对齐偏好**：用户已经拍板的方案、参数或拒绝的路线（防止新窗口反问或返工）。
4. **涉及的核心文件与改动清单**：关键文件绝对路径及当前状态。
5. **绝对保护红线与避坑铁律**：绝不能碰的文件、进程、配置或高危操作。
6. **下一步明确待办**：紧接着要干的 1~3 件事（若当前阶段已完工待命，写明“当前已收尾，待命等用户指示”）。

### 第 2 步：一键创建新窗口并归档旧窗口
运行插件内置脚本 `scripts/handoff_create.py`（由钩子自动触发时，优先直接使用钩子指令给出的完整命令；手动触发时在 `~/.gemini/config/plugins/auto-handoff/scripts/handoff_create.py` 调用）：

- **Windows（PowerShell）**：
  ```powershell
  [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
  python -X utf8 "$HOME\.gemini\config\plugins\auto-handoff\scripts\handoff_create.py" --payload "<Artifact Directory Path>\scratch\handoff_payload.md"
  ```
  *(若环境使用 `py` 启动器，将 `python` 换为 `py`)*
- **macOS / Linux**：
  ```bash
  python3 "$HOME/.gemini/config/plugins/auto-handoff/scripts/handoff_create.py" --payload "<Artifact Directory Path>/scratch/handoff_payload.md"
  ```

可选参数：`--model <模型ID或别名>`、`--no-archive`、`--title "<自定义标题>"`。

### 第 3 步：简洁交付并立即收尾
从脚本返回的 JSON 中取出 `markdown_link`，用 **3~5 行简体中文**向用户汇报触发原因、已归档旧窗并醒目给出新窗口链接，随后**立即结束当前回复**。

---

## 场景 B：冷窗雷达与 0-Token 离线榨汁救援（跳过 300K 冷启动暴击）

调用插件内置脚本 `~/.gemini/config/plugins/auto-handoff/scripts/cold_rescue.py`：

1. **扫一下本机高危冷窗（0 Token）**：
   ```bash
   python3 "<插件目录>/scripts/cold_rescue.py" scan
   ```
   将返回的 `cold_windows` 整理成简洁表格展示给用户（标题、短 ID、体积、已闲置时长、风险等级），提醒用户挑出想继续做的窗口即可一键离线搬家。
2. **对指定冷窗一键离线榨汁搬家（跳过冷启动全价暴击）**：
   ```bash
   python3 "<插件目录>/scripts/cold_rescue.py" rescue --conv <完整ID或8位前缀>
   ```
   - 可选参数：`--model <模型>`、`--pending-input "<用户新指令>"`、`--no-archive`、`--dry-run`。
   - 脚本会纯本地 0 Token 将原窗 250K~400K 噪音脱水榨成 ~10K~15K 精华，在原项目下创建干净新窗并自动归档旧冷窗；拿到返回的 `markdown_link` 与压缩率 `approx_reduction_pct` 后直接简洁汇报给用户。

---

## 场景 C：查看或调整配置（即时生效，无需重启）

调用 `~/.gemini/config/plugins/auto-handoff/scripts/manage_config.py`：

- **查看当前状态与阈值**：`... manage_config.py show`
- **一键切换订阅档位预设**：`... manage_config.py preset pro` / `5x` / `20x`
- **切换冷窗处理模式**：
  - 默认丝滑趁热交接：`... manage_config.py set --idle-mode after_warmup`
  - 极致省额防暴击拦截：`... manage_config.py set --idle-mode cold_block`
  - 仅冷窗提醒不自动切：`... manage_config.py set --idle-mode remind_only`
- **其他单项微调**：`--enabled true|false`、`--mode hybrid|remind|auto`、`--idle-enabled true|false`、`--gemini-soft / --gemini-hard`、`--idle-gemini-min / --idle-claude-min`。
