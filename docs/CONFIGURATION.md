# Configuration Reference

CE reads configuration from (in precedence order):
1. `CODEX_ENHANCED_CONFIG` (explicit file path)
2. `<data_dir>/config.json` (where `<data_dir>` is `CODEX_ENHANCED_DATA` > `PLUGIN_DATA` > `CLAUDE_PLUGIN_DATA` > `~/.codex-enhanced`)
3. Built-in `plugins/codex-enhanced/config/defaults.json`

## Presets

Switch presets at any time:
```bash
python plugins/codex-enhanced/scripts/ce_cli.py config preset <light|balanced|persistent>
```

| Preset | `completionGate` | `taskLedger` | `maxContinuations` | `requireVerificationAfterEdits` | `blockRepeatFailures` |
|---|---|---|---|---|---|
| `light` | `false` | `false` | `0` | `false` | `false` |
| `balanced` (default) | `true` | `true` | `2` | `false` | `true` |
| `persistent` | `true` | `true` | `5` | `true` | `true` |

## Per-Module Toggles & Limits

Modify individual keys without editing JSON manually:
```bash
python plugins/codex-enhanced/scripts/ce_cli.py config set modules.completionGate false
python plugins/codex-enhanced/scripts/ce_cli.py config set limits.maxContinuations 3
python plugins/codex-enhanced/scripts/ce_cli.py config reset
```

### Sections
- `modules`: `intentEngine`, `dynamicContext`, `completionGate`, `executionGuard`, `taskLedger`, `efficiencyMonitor`, `subagentCompat`, `nativeGoalCompat` (all boolean).
- `limits`:
  - `maxContinuations` (`0–20`, default `2`)
  - `delegatedMaxContinuations` (`0–5`, default `0`)
  - `delegatedExecMaxContinuations` (`0–5`, default `1`)
  - `maxConsecutiveFailures` (`1–10`, default `3`)
  - `maxTaskMinutes` (`1–480`, default `45`)
  - `maxIdenticalFailedRetries` (`1–10`, default `3`)
  - `maxRedundantReads` (`2–15`, default `3`)
  - `maxPollingLoops` (`2–20`, default `5`)
  - `retentionDays` (`1–365`, default `14`)
  - `maxContextChars` (`200–8000`, default `1800`)
- `completion`: `requireVerificationAfterEdits`, `blockOnPendingTaskLedger`, `blockOnUnfinishedSubagents`, `blockOnFailingVerification`.
- `guard`: `blockRepeatFailures`, `nudgeRedundantReads`, `nudgePollingLoops`.
- `compatibility`: `detectNativeGoalSqlite` (boolean), `dedupWindowSeconds` (number, default `2.0`).
