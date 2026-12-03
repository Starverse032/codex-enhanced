# Surface & Ecosystem Compatibility

## Codex Surfaces

| Surface | Plugin Discovery | CE skills bundled for discovery | Hooks | Notes |
|---|---|---|---|---|
| **Codex Desktop (Windows / macOS / Linux)** | Yes (local marketplace) | None | Yes (via user/project `hooks.json` or plugin hooks when enabled) | Requires user hook trust review in **Settings > Hooks** or **Review hooks**. |
| **Codex CLI (`codex`)** | Yes (`/plugins`, `codex plugin`) | None | Yes (`$CODEX_HOME/hooks.json`, `.codex/hooks.json`) | Review and trust hooks via `/hooks`. On `0.171.0-alpha.13.2`, `plugin_hooks` is `removed false`; use `--register-user-hooks`. |
| **Non-interactive (`codex exec`)** | Yes | None | Yes (`$CODEX_HOME/hooks.json` / `.codex/hooks.json`) | Review and trust the current hooks in Codex before relying on observations. CE auto-detects `delegated_exec` mode. |
| **Codex App Server / SDK** | Partial | None | Inherits `$CODEX_HOME/hooks.json` | Tested via `codex_exec` / app-server in-process transport. |
| **Codex Cloud / ChatGPT Work (Cloud)** | Public directory only (hooks ineligible) | None | Cloud-managed MCP hooks only | Local command hook scripts are not deployed to cloud sandboxes. |
| **IDE Extension** | No | Workspace skills | No | Codex IDE extension does not load Codex plugins. |

## Windows Path & Quoting Behavior

Verified empirically on Windows (`codex-cli 0.171.0-alpha.13.2`):
- Hook commands starting with a quoted executable (`"C:\...\python.exe" "C:\...\script.py"`) fail under Windows `cmd.exe /c` quote-stripping rules.
- CE generates Windows commands starting with `python "<path>\ce_hook.py"` (unquoted `python` verb + quoted script path), which resolves paths containing spaces reliably.

## Antigravity Efficiency (`antigravity-efficiency`) Compatibility

When Codex runs as a worker under [Antigravity Efficiency](https://github.com/Starverse032/antigravity-efficiency) (`antigravity-efficiency`, formerly `codex-subagent`) or another outer orchestrator:
- CE detects orchestrator markers (`CODEX_SUBAGENT_STATE_DIR`, `CODEX_SUBAGENT_TASK_ID`, `CODEX_SUBAGENT_RUN_DIR`, `CODEX_SUBAGENT_LANE`, `ANTIGRAVITY_EFFICIENCY_STATE_DIR`, `ANTIGRAVITY_EFFICIENCY_TASK_ID`, `ANTIGRAVITY_EFFICIENCY_RUN_DIR`, `ANTIGRAVITY_EFFICIENCY_LANE`, or `CODEX_ENHANCED_MODE=delegated_orchestrated`).
- `delegatedMaxContinuations` defaults to `0`, preventing CE's `Stop` hook from fighting the outer orchestrator's own continuation/verification loop.
- Only with explicit Legacy intervention enabled, Dynamic Context injects a strict scope-boundary reminder so the worker stays within its delegated task and avoids editing unrelated files.
- `CODEX_ENHANCED_DISABLED=1` completely bypasses CE for any single invocation.

## Native `/goal` & Superpowers Compatibility

- **Native `/goal`**: CE tracks `/goal`, `/goal pause`, `/goal resume`, `/goal clear` prompts and optionally probes `$CODEX_HOME/goals_1.sqlite` (`thread_goals`, read-only). When a native Goal is active, CE's Completion Gate yields to Codex's native Goal continuation loop.
- **Superpowers**: CE's 4 lightweight skills (`ce-setup`, `ce-deliver`, `ce-recover`, `ce-doctor`) do not duplicate `brainstorming`, `writing-plans`, `test-driven-development`, or `using-git-worktrees`.
- **Global `AGENTS.md`**: Only in explicitly opted-in Legacy mode, `context.py` checks `$CODEX_HOME/AGENTS.md` once per session to avoid repeating communication rules already defined by the user.

## Upgrade boundaries

Observer never adds instructions or denies operations through its own hooks. Older bridges can still reference a previous runtime; re-register every previously configured scope. CE's old-skill inspection does not delete cached files. The native installer owns its cache replacement behavior, so preserve any rollback package separately and use a separate CODEX_HOME to test a preview alongside an existing installation.
