<p align="center">
  <img src="plugins/codex-enhanced/assets/icon.svg" alt="Codex Enhanced" width="96" height="96">
</p>

<h1 align="center">Codex Enhanced (CE)</h1>

<p align="center">
  <strong>面向 OpenAI Codex 的纯工具 Antigravity 双向桥接插件：让 Codex 调用 Antigravity 子 Agent、互读会话、串联工作区并同步桌面端</strong>
</p>

---

**Codex Enhanced (CE) v3.0.0-preview.1** 是一个完全遵循 OpenAI Codex Plugin 与 MCP Extensions 规范的**纯工具插件**（Pure-Tool Plugin）。它完全使用 Python 3.10+ 标准库实现，**不内置任何提示词、Skills、Rules 或生命周期 Hooks**，安装时无需在 `/hooks` 审核信任脚本，也不会以任何形式干预 Codex 自身的行为。

## 一、核心能力

| 能力 | 实现方式 | 说明 |
|---|---|---|
| **Codex → Antigravity 子 Agent 调用** | `antigravity_run` / `start` / `wait` / `status` / `cancel` | 纯文本直传委派内容（零提示词包装），支持同步/后台运行、有界等待、续接与取消 |
| **Antigravity Desktop 原生同步** | 优先官方 Sidecar · 离线退回官方 `agy` CLI | 启用 [Antigravity Efficiency](https://github.com/Starverse032/antigravity-efficiency) 的官方 Sidecar 后，新建会话直接同步进入 Antigravity Desktop 项目列表；Desktop 未运行时自动使用官方 `agy --input-format stream-json --output-format stream-json` |
| **互读会话与工作区串联** | `antigravity_list_sessions` / `antigravity_read_session` + `~/.agent-bridge/bridge-v1.sqlite3` | 按规范化工作区路径关联同一项目，可只读解析 Antigravity `brain/<id>/.system_generated/logs/transcript.jsonl` |
| **Google Material Design 3 监控侧栏** | `antigravity_sidebar` (`global`) + `antigravity_panel` (`thread`) | 与 Antigravity 侧栏同结构的双栏监控界面，采用 Google Sans / Material 3 深浅双色层级与四色星芒视觉 |
| **零 Hook 零干扰** | 无 `hooks.json`、无 `skills/`、无 `manual-skills/` | 卸载或升级时自动清理旧版 v1/v2 遗留 Hook 条目 |

---

## 二、MCP 工具一览（Server: `antigravity`）

| 工具名 | 用途 | 入口/可见性 |
|---|---|---|
| `antigravity_run` | 同步执行 Antigravity 子 Agent 任务并返回回执 | 模型 + 应用 |
| `antigravity_start` | 后台启动 Antigravity 子 Agent 任务 | 模型 + 应用 |
| `antigravity_wait` | 有界等待后台 Antigravity 任务 | 模型 + 应用（只读） |
| `antigravity_status` | 查询指定 `run_dir` 的运行状态与进度 | 模型 + 应用（只读） |
| `antigravity_cancel` | 取消运行中的 Antigravity 任务 | 模型 + 应用 |
| `antigravity_list_sessions` | 列出工作区内的 Antigravity 子 Agent 与桌面端会话 | 模型 + 应用（只读） |
| `antigravity_read_session` | 只读读取 Antigravity 会话轮次、工具步骤与改动文件 | 模型 + 应用（只读） |
| `antigravity_doctor` | 检查 Bridge Sidecar、`agy` CLI、转录目录与监控 UI 状态 | 模型 + 应用（只读） |
| `antigravity_sidebar` | Codex 全局侧边栏监控入口（`openai/ui` `global`） | 仅应用 UI |
| `antigravity_panel` | 会话侧边监控面板入口（`openai/ui` `thread`） | 模型 + 应用 |
| `antigravity_panel_data` | 监控 UI 数据轮询接口 | 仅应用 UI（只读） |
| `antigravity_panel_send` | 监控 UI 底部输入框续接发送接口 | 仅应用 UI |

---

## 三、安装与使用

### 1. 安装到 Codex

**Windows (PowerShell):**
```powershell
.\scripts\install.ps1
```

**macOS / Linux (Bash):**
```bash
./scripts/install.sh
```

> 无需执行 `--register-user-hooks`，也无需在 Codex `/hooks` 审核脚本；从旧版升级时会自动清理 `$CODEX_HOME/hooks.json` 中遗留的旧 CE Hook 条目。

### 2. 开启 Antigravity Desktop 实时同步（可选，推荐）

在 Antigravity 插件 [Antigravity Efficiency](https://github.com/Starverse032/antigravity-efficiency) 中启用官方 Bridge Sidecar：

```bash
python scripts/setup_bridge.py --enable
```

开启后，Codex 调用 Antigravity 时会优先经由 Antigravity Desktop 官方 `ConversationService` 与 `agentapi` 创建原生桌面会话；未开启或桌面端离线时，自动使用官方 `agy` CLI 无头模式运行。

### 3. 运行诊断与单测

```bash
python plugins/codex-enhanced/scripts/ce_cli.py doctor --probe-mcp --json
python -m unittest discover -s tests -v
python scripts/build_dist.py
```
