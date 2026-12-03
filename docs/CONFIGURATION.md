# Configuration Reference

CE reads configuration from (in precedence order):
1. `CODEX_ENHANCED_CONFIG` (explicit file path)
2. `<data_dir>/config.json` (where `<data_dir>` is `CODEX_ENHANCED_DATA` > `PLUGIN_DATA` > `CLAUDE_PLUGIN_DATA` > `~/.codex-enhanced`)
3. Built-in `plugins/codex-enhanced/config/defaults.json`

## Effective mode

Observer is the default. Only the literal JSON boolean true in modules.modelIntervention enables Legacy intervention. In Observer, all Hook responses are empty and no CE context, command denials, or continuations are generated. Observation, ledger and reported usage remain available subject to their existing settings. Expanded v1 configuration is not consent; it is not automatically rewritten.

    python plugins/codex-enhanced/scripts/ce_cli.py config show
    python plugins/codex-enhanced/scripts/ce_cli.py config set modules.modelIntervention true

The second command explicitly opts in. Set it to false to resume Observer. This setting survives changes to presets; a reset restores Observer. Doctor reports the effective mode for its selected scope.

## Presets (Legacy behavior)

Switch presets at any time:
```bash
python plugins/codex-enhanced/scripts/ce_cli.py config preset <light|balanced|persistent>
```

| Preset | `completionGate` | `taskLedger` | `maxContinuations` | `requireVerificationAfterEdits` | `blockRepeatFailures` |
|---|---|---|---|---|---|
| `light` | `false` | `false` | `0` | `false` | `false` |
| `balanced` (default) | `true` | `true` | `3` | `true` | `true` |
| `persistent` | `true` | `true` | `5` | `true` | `true` |

## Per-Module Toggles & Limits

Modify individual keys without editing JSON manually:
```bash
python plugins/codex-enhanced/scripts/ce_cli.py config set modules.completionGate false
python plugins/codex-enhanced/scripts/ce_cli.py config set limits.maxContinuations 3
python plugins/codex-enhanced/scripts/ce_cli.py config reset
```

### Sections
- `modules`: `modelIntervention, intentEngine`, `dynamicContext`, `completionGate`, `executionGuard`, `taskLedger`, `efficiencyMonitor`, `subagentCompat`, `nativeGoalCompat` (all boolean).
- `limits`:
  - `maxContinuations` (`0–20`, default `3`)
  - `delegatedMaxContinuations` (`0–5`, default `0`)
  - `delegatedExecMaxContinuations` (`0–5`, default `1`)
  - `maxConsecutiveFailures` (`1–10`, default `3`)
  - `maxTaskMinutes` (`1–480`, default `45`)
  - `maxIdenticalFailedRetries` (`1–10`, default `3`)
  - `maxRedundantReads` (`2–15`, default `3`)
  - `maxPollingLoops` (`2–20`, default `5`)
  - `retentionDays` (`1–365`, default `14`)
  - `maxContextChars` (`200–8000`, default `1800`)
- `completion`: `requireVerificationAfterEdits`, `blockOnPendingTaskLedger`, `blockOnUnfinishedSubagents`, `blockOnFailingVerification`, `blockOnExplicitPartialProgress`.
- `guard`: `blockRepeatFailures`, `nudgeRedundantReads`, `nudgePollingLoops`.
- `compatibility`: `detectNativeGoalSqlite` (boolean), `dedupWindowSeconds` (number, default `2.0`).

## Optional focus report

`ce_cli.py task report --session-id SID --brief` is a local projection, not a hook or a policy. It emits JSON containing `goal`, `coverage`, current `evidence` and at most one `next_check`. Put the user-visible outcome first when setting criteria. A failed run is not cleared by another command, child work, raw console text, or a manual attestation. A later successful identical invocation in the same observed workspace and revision supersedes that invocation, not the entire checklist. Identity uses a digest rather than exporting raw arguments. Read the full report to inspect older observations that lack a workspace binding.

To keep Legacy's bounded continuation but disable its generic post-edit reminder, set `completion.requireVerificationAfterEdits` to `false` after explicitly enabling Legacy. Known failures, explicit goals and checklist obligations are separate. Observer never sends the focus report, prompts, or automatic retries to Codex.

## Diagnose hook availability

Run `ce_cli.py doctor` from the project, or add `--project /path/to/project` to select its root. Without that flag, doctor inspects the nearest Git root (or the current directory outside Git). Add `--json` for machine-readable checks and next actions.

- `user_hooks_bridge` and `project_hooks_bridge` report local registration. `codex_plugin_registration` reports whether CE is enabled in the user configuration. A `PASS` on these checks is configuration evidence only.
- `hook_trust` is separate. Review CE in Codex CLI (`/hooks`) or Desktop (**Settings > Hooks**) for the relevant scope; doctor does not grant or infer approval.
- `hook_runtime` is `UNKNOWN` without scope-specific evidence. A configured handler, a session file, or no logged errors does not prove a hook ran. Doctor does not launch a model request.
- Report-level `ok` means no hard diagnostic check failed, not that trust or execution was verified.

- With an older bridge warning, re-register each known user/project bridge and review its trust in Codex. CE does not scan other projects. Unknown or modified cached CE Skills are reported, not removed; back up/review them or use an isolated CODEX_HOME before native replacement.
