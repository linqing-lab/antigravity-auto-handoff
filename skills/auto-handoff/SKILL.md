---
name: auto-handoff
description: 当触发 [AUTO-HANDOFF 硬红线已触发] / [AUTO-HANDOFF 冷窗防烧额已触发] 钩子指令，或用户主动要求「交接开新窗 / 窗口太长了换新窗 / 趁热封箱 / 查看或修改自动交接配置与档位（Pro/5x/20x）」时使用。整理高密度结构化交接包，调用本地 ConversationService 自动创建同项目干净新窗口并归档当前旧窗口。
---

# 自动长窗与冷窗无损交接规程（Auto-Handoff）

## 适用场景
1. **自动触发（硬红线）**：`Stop` 钩子检测到当前对话上下文跨过硬切线，注入 `[AUTO-HANDOFF 硬红线已触发]` 指令。
2. **自动触发（冷窗防烧额）**：`Stop` 钩子检测到窗口长时间闲置且体积较胖、本轮首步实测 Prompt Cache 失效，趁刚捂热缓存注入 `[AUTO-HANDOFF 冷窗防烧额已触发]` 指令。
3. **手动触发**：用户说「交接开新窗」「帮我接力到新窗口」「下班前趁热封箱」「换个干净窗口接着做」等自然表达。
4. **自然语言改配置**：用户说「查看自动交接状态」「切到 Pro 省额档 / 5x 均衡档 / 20x 宽松档」「关闭冷窗自动交接」「把冷窗改成仅提醒」等。

---

## 场景 A：执行无损交接（严格 3 步收口）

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
运行插件内置脚本 `scripts/handoff_create.py`（若由钩子自动触发，优先直接使用钩子指令里给出的完整命令；手动触发时可在插件目录 `~/.gemini/config/plugins/auto-handoff/scripts/handoff_create.py` 调用）：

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

可选参数：
- `--model <模型ID或别名>`：当用户在手动交接时指定换模型（如“切到 Opus 开新窗”）时附加；
- `--no-archive`：仅在用户明确要求“旧窗口别归档，留在侧边栏”时附加；
- `--title "<自定义标题>"`：可选自定义新窗标题（默认自动按 `原标题 · 接力 #2 / #3` 递增）。

脚本会自动完成：继承旧窗口所属项目与模型 → 备份交接包至本地 `archives/` → 投喂并创建干净新窗 → 自动归档旧窗口（`archived=true`）并锁定防重入。

### 第 3 步：简洁交付并立即收尾
从脚本返回的 JSON 中取出 `markdown_link`，用 **3~5 行简体中文**向用户汇报：
- 简短说明触发原因（手动交接 / 达到硬切线 / 冷窗缓存失效趁热瘦身）及旧窗已归档；
- 醒目给出可点击的新窗口直达链接（`[👉 点击进入新接力窗口：...](conversation://...)`）；
- **立即结束当前回复**，绝不在旧窗口继续开启新任务。

---

## 场景 B：查看或调整配置（即时生效，无需重启）

调用插件内置配置管理脚本 `scripts/manage_config.py`（位于 `~/.gemini/config/plugins/auto-handoff/scripts/manage_config.py`）：

- **查看当前状态与阈值**：
  `python3 "<插件目录>/scripts/manage_config.py" show`
- **一键切换三档订阅预设**：
  - Pro 极致省额档：`... manage_config.py preset pro`
  - 5x 均衡推荐档：`... manage_config.py preset 5x`
  - 20x 宽松大窗档：`... manage_config.py preset 20x`
- **单项微调（示例）**：
  - 仅软提醒不自动切窗：`... manage_config.py set --mode remind`
  - 冷窗改为仅提醒不自动切：`... manage_config.py set --idle-mode remind_only`
  - 关闭/开启冷窗监测：`... manage_config.py set --idle-enabled false`（或 `true`）
  - 暂时关闭总开关：`... manage_config.py set --enabled false`
  - 自定义阈值：`... manage_config.py set --gemini-soft 140000 --gemini-hard 190000`
