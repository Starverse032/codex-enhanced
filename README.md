<p align="center">
  <img src="plugins/codex-enhanced/assets/icon.svg" alt="Codex Enhanced" width="96" height="96">
</p>

# Codex Enhanced · 2.0.0-preview.4

**默认只观察，不催测试。** CE 的本地 Hook 记录任务、工作范围、验收证据和宿主上报的用量。观察模式每次返回空对象，不添加提示、不改写或拦截命令、不发起测试、模型调用或续跑。原生权限、GPT 自选的检查和项目 CI 均不变；CE 不能承诺模型自行做多少测试或固定节省多少额度。本版本是预发布版，不替代稳定版。安装包和校验值见 [Releases](https://github.com/Starverse032/codex-enhanced/releases)。

## 安装与诊断

要求 Python 3.10+，不需要额外依赖或后台服务。在解压目录先预览：

    python plugins/codex-enhanced/scripts/ce_cli.py install --register-user-hooks --dry-run
    python plugins/codex-enhanced/scripts/ce_cli.py doctor --project /path/to/project --json

只选单个项目时，用 --register-project-hooks /path/to/project 代替用户级注册。也可加 --codex-home /path/to/preview-home，在另一个 Codex HOME 试装；Codex 本身也要使用该 HOME。确认范围再去掉 --dry-run，并在 Codex CLI 的 /hooks 或 Desktop **Settings > Hooks** 审核信任新的 Hook。CE 不会替你授信。

## 观察模式与旧版兼容

    python plugins/codex-enhanced/scripts/ce_cli.py config show

mode: observer 表示不执行模型干预。原有模块配置保留；它们的 true、切换 light/balanced/persistent，都不表示同意开启干预。只有你明确希望恢复所选的旧版提示、拦截或续跑时才运行：

    python plugins/codex-enhanced/scripts/ce_cli.py config set modules.modelIntervention true

设为 false 回到观察，不必为了观察重置所有偏好。CODEX_ENHANCED_DISABLED=1 则让该次运行连 CE 的记录也停用。

本预览不注册自动发现的 CE 技能，不设置安装 onboarding skill。四份流程放在 plugins/codex-enhanced/manual-skills/，默认仅供阅读。需要它们时可自己安装到选定的原生技能目录后显式调用，随附元数据也禁用隐式调用。其他插件或手工 Skills 由它们自己的配置决定。

想保留默认 balanced 配置的旧版续跑，但不希望 CE 只因改了代码就催一次验收，可在明确开启 Legacy 后运行：

    python plugins/codex-enhanced/scripts/ce_cli.py config set completion.requireVerificationAfterEdits false

它只关闭“改动后应做检查”这项通用提醒，不会取消已登记的验收项、已知失败、原生审批或 CI。Legacy 续跑仍可能使用 Stop Hook 的说明；若完全不要 CE 影响模型，保持 Observer。

## 先看结果，再缩小检查范围

    python plugins/codex-enhanced/scripts/ce_cli.py task report --session-id SID --brief

这条命令只读取本地台账，返回任务目标、证据覆盖情况和**一条**建议，不替你执行，也不会塞进模型上下文。第一次使用，按下节示例先登记任务，把最能代表用户体验的结果列在第一项。比如“更新后能打开原项目”，比“十个模块都跑一遍”更适合做第一道检查。

| 看到的证据 | 简报建议 |
|---|---|
| 没有可用结果 | `check_outcome`：先检查最前面的未覆盖结果，只挑一个成本低、能区分成功和失败的场景。 |
| 已知检查或验收项失败 | `isolate_failure`：只查失败路径中的一个边界；其他测试通过，不算修好它。 |
| 只有终端文字，没拿到完成状态 | `inspect_result`：先看同一次运行的真实结果，不盲目再跑。 |
| 有已通过的运行，但没有绑定验收项 | `review_existing`：先确认已有结果究竟覆盖了什么，不会自动把未验项目涂绿。 |
| 全部验收项都有当前证据 | `no_new_check`：不额外建议重跑。人工登记与工具结果分开计数，不代表发布门禁已通过。 |

简报只用当前会话、任务、工作区和已观察到的代码修订；只保留台账最近 100 条记录。暂停、取消、完成或有阻塞的任务不建议继续测试。旧记录没有工作区标识时，仍可看完整报告，不用于简报结论。宿主未观察到的修改不会自动让证据过期；切换到不同目标请重新 `task set`。它不是项目依赖分析器，不猜改动影响范围，也不保证 GPT 自行选择更少的测试。

## 查看验收证据

    python plugins/codex-enhanced/scripts/ce_cli.py task set --session-id SID --goal "Build release" --criteria "Unit tests pass" --criteria "Windows smoke tested"
    python plugins/codex-enhanced/scripts/ce_cli.py task report --session-id SID
    python plugins/codex-enhanced/scripts/ce_cli.py task verify --session-id SID --criterion ID --passed true --summary "Ran the target unit tests"
    python plugins/codex-enhanced/scripts/ce_cli.py stats --all

将 SID 和 ID 换成实际会话与报告中的条目；一份证据覆盖多项时可重复传 --criterion。逐项的结论与最近工具观察分开显示；手工登记不是机器独立运行。仅有终端文本、取消、超时、过期或未绑定的证据不会把当前验收标绿。真实失败记在报告里，但不触发观察模式续跑。外部变更不一定可观察；统计不等于计费。

## 从旧版本升级

    python plugins/codex-enhanced/scripts/ce_cli.py upgrade --register-user-hooks --dry-run
    python plugins/codex-enhanced/scripts/ce_cli.py upgrade --register-project-hooks /path/to/project --dry-run

CE 对旧技能缓存只读审计，不主动删旧文件。原生 Codex 安装可能替换或修剪其版本缓存；回滚用的旧包请另存。发现未知、修改过或链接的旧 CE 技能时，先检查和备份或改用隔离 HOME；预览不替你直接更新这些缓存。

如果新预览与旧版位于不同的源码目录，Codex 可能提示同名 marketplace 已从其他来源登记。先完成上面的 dry-run；若发现保留/需检查的文件，先备份或用隔离 HOME。确认后，由你在**同一个目标 CODEX_HOME** 显式移除 CE 自己的旧市场登记，再从干净的新预览目录安装（不要覆盖解压旧源码）：

    codex plugin marketplace remove codex-enhanced-local
    python plugins/codex-enhanced/scripts/ce_cli.py install --register-user-hooks

只用了项目 bridge 的安装请改用相应的 --register-project-hooks，不用为了升级扩大为用户级。

逐个重注册以前使用的用户及项目 bridge，重启 Codex，再审核信任。doctor 会指出在所选配置中识别到的旧版桥接。PASS 仅指配置存在，不代表 Hook 已受信任或运行；其他工程不在检查范围内。卸载前可以先运行 ce_cli.py uninstall --dry-run；旧项目桥接须逐个指定 --unregister-project-hooks。

[配置](docs/CONFIGURATION.md) · [架构](docs/ARCHITECTURE.md) · [兼容性](docs/COMPATIBILITY.md) · [更新日志](CHANGELOG.md)

## Contributors

- [Starverse032](https://github.com/Starverse032) — 项目发起、需求与验收
- [Codex (OpenAI)](https://github.com/codex) — 实现、自动化测试与审查
- [Gemini (Google / Antigravity)](https://github.com/apps/gemini-code-assist) — 架构、CLI 与集成验证

[MIT](LICENSE)

## 自动关联验证简报（v2.0.0-preview.4）

[下载本次 GitHub 预览版](https://github.com/Starverse032/codex-enhanced/releases/tag/v2.0.0-preview.4)。

启用插件后，Codex 从插件发现只读简报工具。无需项目级 MCP 配置，也无需填写任务或会话 ID。 Windows 若原生插件未加载附带的 Hook，请用压缩包自带的安装程序一次性注册 CE 用户级 Hook：

    powershell -File .\\scripts\\install.ps1 -RegisterUserHooks
若升级时提示同名本地 Marketplace 已从不同来源添加，先备份 Codex 的 config.toml 与 hooks.json，再用 codex plugin marketplace remove codex-enhanced-local 仅移除 CE 的旧市场注册，随后重跑上面的安装命令。不要删除 CE 的数据目录。

若 Codex 要求信任插件 Hook 或授权工具，按原生提示处理；CE 不配置或替用户批准权限。

工具只信任 Codex 原生调用携带的当前会话信息，并和已信任的 CE Hook 观察到的本次工具调用核对，之后才读取该线程在 CE 插件数据目录中的记录。缺少可信身份、身份不一致、没有记录时返回“不可用”。多个窗口共享目录也不会靠最近任务猜测会话。不额外安装 Skill，不向未选用简报的轮次塞入提示词；检查和旧版续跑保持独立。

简报不启动、取消或跳过测试。“当前”指 CE 任务的验收记录版本，并非 Git 提交等同。本预览已在 Windows 验证；本地 Python 3.10+ 的 python 命令须可用。需要手动只读查询时，仍可使用 `task report --brief`。
