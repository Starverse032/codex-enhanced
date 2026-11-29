---
name: ce-recover
description: Recover cleanly from compacted sessions, interrupted runs, or repeated tool failures without blind retries.
---

# Session & Error Recovery

Use this skill when resuming after context compaction, recovering from an interrupted turn, or breaking out of repeated tool/test failures.

## Steps

1. Inspect current CE Task Ledger state:
   - `python "${PLUGIN_ROOT}/scripts/ce_cli.py" task status --session-id <id>`
2. If blocked by repeated identical failures, stop retrying the same command:
   - Read the underlying error, check environment/path/dependency assumptions, and try an alternative approach.
3. If an external blocker or missing user decision prevents completion:
   - Record the blocker (`ce_cli.py task block --session-id <id> --blocker "..."`) so the Completion Gate exits cleanly instead of forcing continuation.
4. If the user cancelled or wants to drop the task, run `ce_cli.py task cancel --session-id <id>`.
