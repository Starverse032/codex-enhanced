<p align="center">
  <img src="plugins/codex-enhanced/assets/icon.svg" alt="Codex Enhanced" width="96" height="96">
</p>

<h1 align="center">Codex Enhanced (CE)</h1>

<p align="center">
  <strong>面向 OpenAI Codex 的原生增强插件：提升自主性、意图对齐、执行稳定性与端到端交付完整性</strong>
</p>

---

**Codex Enhanced (CE)** 是一个严格遵循 Codex 官方插件与生命周期 Hook 规范构建的原生增强插件（Native Codex Plugin）。它完全使用 Python 3.10+ 标准库实现，**不依赖额外 API Key、不引入额外 LLM 调用、不运行后台守护进程**，也不会修改你现有的全局 `AGENTS.md` 或其他插件。

## 一、为什么需要 Codex Enhanced？

在实际工程使用中，Codex 常遇到以下几类典型问题，CE 通过轻量的确定性 Hook 与状态机逐一改善：

| 常见痛点 | CE 解决方案 | 核心模块 |
|---|---|---|
| 机械理解字面指令，遗漏隐含依赖、配置、测试与集成 | 对复杂工程任务注入简明的意图与交付引导；简单问答保持 **0 字节静默放行**，不打扰原生体验 | **Intent Engine** (`context.py`) |
| 过度防御、冗余限定、无意义转折、频繁追问低风险细节 | 按任务类型动态补充简洁、直接、自主决策的行为提醒，并自动检查全局 `AGENTS.md` 避免重复 | **Dynamic Context** (`context.py`) |
| 任务尚未完成（还有待办、子 Agent 未回收或测试仍失败）就提前结束 | 在 `Stop` 阶段基于**确定性证据**推动继续执行；绝不因自然语言中的“建议 / 下一步 / 如果需要”误触发 | **Completion Gate** (`completion.py`) |
| 重复执行同一失败命令、无意义重复读文件、无效轮询 | 对工具调用做规范化指纹识别，连续失败先提示再拦截；文件编辑（`apply_patch`/`Edit`/`Write`）自动清零计数，不误伤正常“修改→重测”循环 | **Execution Guard** (`guard.py`) |
| 长任务上下文压缩（`compact`）或会话恢复后遗忘原始目标 | 按会话隔离保存轻量任务账本（目标、验收标准、待办、决策、验证结果），在 `compact`/`resume`/`fork` 时自动重注 Goal Anchor | **Task Ledger** (`ledger.py`) |
| 缺乏请求次数、官方 Token 用量与 Hook 耗时可观测性 | 本地记录模型请求数、失败/取消、官方上报 `token_usage`、工具调用与 Hook 耗时（不臆测订阅额度或账单） | **Efficiency Monitor** (`monitor.py`) |
| 与外部编排器（如 Antigravity `codex-subagent`）或原生 `/goal` 冲突 | 自动检测编排环境变量与原生 `goals_1.sqlite` / `/goal`，自动让渡控制权并限制委派边界，防止双重续跑 | **Subagent & Goal Compat** (`subagent.py`, `goals.py`) |

---

## 二、插件架构与工作原理

```text
Codex Runtime (Desktop / CLI / codex exec)
  │
  ├─► Lifecycle Hooks (ce_hook.py) ── 13 个官方事件，严格遵守事件输出 Schema 与 fail-open 原则
  │     ├─► hooks.py        事件路由、输出字段裁剪、并发重复事件去重
  │     ├─► subagent.py     Antigravity codex-subagent / codex exec 委派环境识别
  │     ├─► goals.py        原生 /goal 命令跟踪与 goals_1.sqlite 只读状态探测
  │     ├─► context.py      Intent Engine & Dynamic Context（简单问答静默放行）
  │     ├─► guard.py        Execution Guard（重复失败拦截、编辑自动清零、轮询/重复读提示）
  │     ├─► completion.py   Completion Gate（保守多因子 Stop 决策器）
  │     ├─► monitor.py      Efficiency Monitor（本地请求、Token 与耗时统计）
  │     └─► ledger.py       Task Ledger（SQLite 互斥锁 + 原子写入 + 凭据脱敏 + 过期清理）
  │
  ├─► Management CLI (ce_cli.py) ── task / config / stats / doctor / prune / install / uninstall
  │
  └─► Lightweight Skills (skills/)
        ├─► ce-setup        初始化引导与 Hook 信任配置
        ├─► ce-deliver      复杂任务的端到端交付与账本跟踪（不与 Superpowers 重复）
        ├─► ce-recover      压缩恢复、中断恢复与失败循环排障
        └─► ce-doctor       插件健康检查、冲突排查与效率统计
```

### Completion Gate 安全边界（何时继续 / 何时放行）
- **始终放行（不强行继续）**：`light` 预设或模块关闭、用户触发 `Interrupt`、任务状态为 `completed`/`cancelled`/`paused`/`failed`、存在 `blockers`、模型请求失败或取消、原生 `/goal` 激活、处于外部编排模式（`delegatedMaxContinuations = 0`）、`stop_hook_active` 且无新进展（防死循环）、达到最大续跑次数上限、或模型明确向用户提出缺失凭据/必须人工决策的问题。
- **仅在以下确定性条件下推动继续**：
  1. 已登记的活跃 Task Ledger 仍有 `pending_items` 或未通过的 `acceptance_criteria`；
  2. 本会话已启动但尚未结束的原生子 Agent；
  3. 本轮已编辑文件且最近一次验证结果为失败（`last_verification_passed is False`）；
  4. 开启了 `requireVerificationAfterEdits`（`persistent` 预设默认开启）且本轮已编辑代码但尚未运行任何验证。

---

## 三、详细安装指南

### 前置要求
- **Codex**：Codex Desktop（Windows / macOS / Linux）或 Codex CLI（已在 `codex-cli 0.171.0-alpha.13.2` 与 Windows `OpenAI.Codex 26.1120.6357.0` 实测）。
- **Python**：Python 3.10 或更高版本（已在 Python 3.15.0 / 3.10.11 验证，零第三方依赖）。
- **开启 Hooks**：确保 `~/.codex/config.toml` 中包含（默认开启）：
  ```toml
  [features]
  hooks = true
  ```

### 方式一：从 GitHub Release 下载安装（推荐）

1. 前往本仓库 [Releases 页面](https://github.com/Starverse032/codex-enhanced/releases) 下载 `codex-enhanced-1.0.0.zip`（建议同步核对 `codex-enhanced-1.0.0.zip.sha256`）。
2. 解压到本地目录（例如 `C:\Tools\codex-enhanced` 或 `~/codex-enhanced`）。
3. 在解压后的根目录运行安装脚本：

**Windows (PowerShell):**
```powershell
.\scripts\install.ps1 -RegisterUserHooks
```

**macOS / Linux (Bash):**
```bash
chmod +x scripts/install.sh
./scripts/install.sh --register-user-hooks
```

### 方式二：从源码仓库安装

```bash
git clone https://github.com/Starverse032/codex-enhanced.git
cd codex-enhanced
```

先预览安装操作（不修改任何文件）：
```bash
python plugins/codex-enhanced/scripts/ce_cli.py install --register-user-hooks --dry-run
```

确认无误后执行安装：
- Windows: `.\scripts\install.ps1 -RegisterUserHooks`
- macOS / Linux: `./scripts/install.sh --register-user-hooks`

### 方式三：仅对单个项目启用（Project-Scoped）

如果你只希望在特定仓库启用 CE 的 Hooks（写入 `<项目目录>/.codex/hooks.json`）：

```powershell
# Windows
.\scripts\install.ps1 -RegisterProjectHooks "C:\path\to\your-project"
```
```bash
# macOS / Linux
./scripts/install.sh --register-project-hooks /path/to/your-project
```

> **为什么需要 `--register-user-hooks` 桥接？**
> 在实测 `codex-cli 0.171.0-alpha.13.2` 时，`codex features list` 显示 `plugin_hooks` 为 `removed false`，`codex exec` 不会自动触发插件内置的 `hooks/hooks.json`。因此安装器会：
> 1. 通过官方 `codex plugin marketplace add` 与 `codex plugin add` 安装插件（让 Skills 与清单生效）；
> 2. 安全合并 CE 的 Hook 到 `$CODEX_HOME/hooks.json`（先生成带时间戳的 `.bak` 备份，完整保留 ClawdPet 等已有 Hook）；
> 3. 运行时具备事件去重机制，未来 Codex 原生启用插件 Hook 时也不会重复执行。

### 第四步：审核并信任 Hooks（必需）

Codex 出于安全机制，所有非托管本地 Hook 必须经用户显式信任后才会执行：
- **Codex CLI**：启动 `codex`，输入 `/hooks`，审核并信任 `codex-enhanced`（`ce_hook.py`）条目。
- **Codex Desktop**：在输入框旁点击 **Review hooks**，或打开 **Settings > Hooks** 审核启用。

### 第五步：验证安装

```bash
python plugins/codex-enhanced/scripts/ce_cli.py doctor
```
正常输出应显示 `manifest`、`plugin_hooks_file`、`skills`、`config`、`data_dir`、`codex_cli`、`codex_hooks_feature`、`codex_plugin_registration`、`user_hooks_bridge` 与 `hook_errors` 均为 `PASS`（`0 logged errors`）。

---

## 四、使用、预设与配置

### 预设模式

CE 内置三种预设，默认 `balanced`：

| 预设 | `completionGate` | `taskLedger` | 交互最大自动继续次数 | 编辑后强制验证 | 拦截重复失败 |
|---|---|---|---|---|---|
| `light` | `false` | `false` | `0` | `false` | `false` |
| `balanced`（默认） | `true` | `true` | `2` | `false` | `true` |
| `persistent` | `true` | `true` | `5` | `true` | `true` |

```bash
# 切换预设
python plugins/codex-enhanced/scripts/ce_cli.py config preset persistent

# 独立开关单个模块或修改限制
python plugins/codex-enhanced/scripts/ce_cli.py config set modules.completionGate false
python plugins/codex-enhanced/scripts/ce_cli.py config set limits.maxContinuations 3

# 恢复默认配置
python plugins/codex-enhanced/scripts/ce_cli.py config reset
```

### 常用管理命令

```bash
# 查看当前安装状态与环境诊断
python plugins/codex-enhanced/scripts/ce_cli.py status
python plugins/codex-enhanced/scripts/ce_cli.py doctor --json

# 查看效率与 Token 统计
python plugins/codex-enhanced/scripts/ce_cli.py stats --all

# 手动登记或管理复杂任务的 Task Ledger（也可由模型通过 ce-deliver skill 自动操作）
python plugins/codex-enhanced/scripts/ce_cli.py task set --session-id <sid> --goal "完成模块改造" --criteria "单测全部通过" --pending "更新配置"
python plugins/codex-enhanced/scripts/ce_cli.py task status --session-id <sid>
python plugins/codex-enhanced/scripts/ce_cli.py task complete --session-id <sid>

# 清理过期会话数据（默认保留 14 天）
python plugins/codex-enhanced/scripts/ce_cli.py prune --days 14
```

---

## 五、生态兼容与表面支持

### 支持矩阵

| Codex 表面 | 插件发现 | Skills | Lifecycle Hooks | 说明 |
|---|---|---|---|---|
| **Codex Desktop**（Windows / macOS / Linux） | 支持 | 支持 | 支持 | 需在 **Settings > Hooks** 审核信任 |
| **Codex CLI**（`codex`） | 支持 | 支持 | 支持 | 需在 `/hooks` 审核信任 |
| **非交互执行**（`codex exec`） | 支持 | 支持 | 支持 | 自动进入 `delegated_exec`（保守续跑上限 `1`） |
| **Codex Cloud / ChatGPT Work** | 仅公共目录 | 仅 Skills | 不支持本地命令 Hook | 本地脚本无法部署到云端沙盒 |
| **IDE 扩展** | 不支持 | 工作区 Skills | 不支持 | IDE 扩展不加载 Codex 插件 |

### 与 Antigravity Efficiency 协作
- 当 Codex 作为 [Antigravity Efficiency](https://github.com/Starverse032/antigravity-efficiency)（`antigravity-efficiency`，原 `codex-subagent`）的子 Agent 运行时（检测到 `CODEX_SUBAGENT_*` 或 `ANTIGRAVITY_EFFICIENCY_*` 等环境变量），CE 自动进入 `delegated_orchestrated` 模式：
  - 将 `delegatedMaxContinuations` 设为 `0`，由外层主 Agent 统筹全局拆解与最终验收；
  - 在上下文中注入严格的任务边界约束，防止子 Agent 越界修改无关文件；
  - 如需在单次运行中完全旁路 CE，可设置环境变量 `CODEX_ENHANCED_DISABLED=1`。

---

## 六、升级、禁用与卸载

- **升级**：拉取最新源码或下载新版本 Release ZIP 后，重新运行安装脚本（`.\scripts\install.ps1 -RegisterUserHooks` 或 `./scripts/install.sh --register-user-hooks`），并在 `/hooks` 中重新信任更新后的 Hook 哈希。
- **临时禁用**：切换为轻量模式或关闭特定模块（`ce_cli.py config set modules.completionGate false`），或在单次进程中设置 `CODEX_ENHANCED_DISABLED=1`。
- **彻底卸载**：
  ```powershell
  .\scripts\install.ps1 -Uninstall
  # 如注册过项目级 Hook：
  .\scripts\install.ps1 -Uninstall -UnregisterProjectHooks "C:\path\to\your-project"
  ```
  卸载器仅移除 CE 插件、Marketplace 与 CE 自身添加的 Hook 条目，完整保留你的其他 Hook（如 ClawdPet）、`AGENTS.md` 与其他插件。

---

## 七、已知局限与故障排查

- **Hook 未触发**：运行 `ce_cli.py doctor` 检查 `codex_hooks_feature` 是否开启、`user_hooks_bridge` 是否已注册，并确认已在 `/hooks` 或 **Settings > Hooks** 中点击信任。
- **模型能力边界**：插件无法改写模型权重、系统提示词或强制控制回复文风；CE 通过精简低噪音上下文与确定性门控改善整体工作流表现。
- **更多文档**：[技术架构](docs/ARCHITECTURE.md) · [表面与生态兼容](docs/COMPATIBILITY.md) · [配置参考](docs/CONFIGURATION.md) · [调研记录](docs/RESEARCH.md) · [更新日志](CHANGELOG.md)

## Contributors

- **[Starverse032](https://github.com/Starverse032)** — 项目发起人、需求设计与验收统筹
- **[Codex (OpenAI)](https://github.com/codex)** — 核心运行时、自动化测试套件与独立安全/工程审查
- **[Gemini (Google / Antigravity)](https://github.com/apps/gemini-code-assist)** — 主 Agent 架构统筹、CLI/诊断/安装器与集成验证

## License

[MIT](LICENSE)
