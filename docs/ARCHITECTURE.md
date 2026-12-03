# Architecture

Codex Enhanced (CE) is a native Codex plugin (`plugin.json` + `hooks/hooks.json` + `.agents/plugins/marketplace.json`) backed by a pure Python 3.10+ standard-library runtime.

## Component Overview

```text
Codex Runtime (Desktop / CLI / codex exec)
  │
  ├─► Lifecycle Hooks (ce_hook.py --source plugin|user-hooks|project-hooks)
  │     ├─► hooks.py        Wire-schema validator, event dedup, fail-open guard
  │     ├─► subagent.py     Delegation & Antigravity codex-subagent detector
  │     ├─► goals.py        Native /goal & goals_1.sqlite compatibility
  │     ├─► context.py      Intent Engine & Dynamic Context (zero-noise Q&A)
  │     ├─► guard.py        Execution Guard (repeat failure, edit-reset, polling)
  │     ├─► completion.py   Conservative Completion Gate (Stop / SubagentStop)
  │     ├─► monitor.py      Efficiency Monitor (requests, tokens, hook latency)
  │     └─► ledger.py       Per-session Task Ledger (SQLite mutex + redaction)
  │
  ├─► Management CLI (ce_cli.py)
  │     └─► task / config / stats / doctor / prune / install / uninstall
  │
  └─► Documentation for explicit skills (manual-skills/)
        ├─► ce-setup        Onboarding & hook trust walkthrough
        ├─► ce-deliver      End-to-end delivery with Task Ledger tracking
        ├─► ce-recover      Compaction / interrupt / failure-loop recovery
        └─► ce-doctor       Diagnostics & efficiency inspection
```

## Key Design Decisions

1. **Hook-First, Zero-Daemon Architecture**: Every hook invocation runs as a short-lived Python process (< 100 ms typical) communicating over stdin/stdout JSON. No background daemon, external API key, or extra LLM call is required.
2. **Fail-Open Reliability**: Any internal exception or malformed stdin exits `0` with `{}` and logs a sanitized one-line entry to `errors.log`, ensuring CE never breaks Codex.
3. **Observer by Default**: All hook responses are empty objects. The runtime disables action-generating branches before recording facts and checks the mode again at the output boundary. Legacy intervention requires explicit, literal modules.modelIntervention consent. In Legacy mode, per-event wire schemas still apply:
   - `Stop` / `SubagentStop`: outputs only `{}` or `{"decision": "block", "reason": "..."}` (never `hookSpecificOutput`).
   - `PreToolUse`: never outputs `continue`, `stopReason`, or `suppressOutput`.
   - `Interrupt`: outputs only `{}` or `{"systemMessage": "..."}` (timeout capped at `2`s).
   - `SessionEnd`, `PreModelRequest`, `PostModelRequest`: advisory/telemetry only (`{}`).
4. **Event Deduplication**: `ledger.is_duplicate_event()` deduplicates identical `(turn_id, event_name, tool_use_id/agent_id/prompt_hash)` deliveries within `dedupWindowSeconds` so plugin-bundled hooks and user-level `hooks.json` never double-fire.
5. **Dual-Mode Hook Registration**: CE ships standard plugin-bundled `hooks/hooks.json` in `plugin.json` (`extensions.com.openai.hooks`). On Codex builds where `plugin_hooks` is disabled (verified on `codex-cli 0.171.0-alpha.13.2`), `ce_cli.py install --register-user-hooks` safely merges CE handlers into `$CODEX_HOME/hooks.json` with timestamped backups and clean CE-only removal on `uninstall`.

6. **Evidence is not an acceptance claim**: Bash text without trustworthy terminal metadata is inconclusive in either direction. Manual observations are labeled; original legacy records are retained, but legacy machine booleans alone cannot verify a criterion or a current turn.
