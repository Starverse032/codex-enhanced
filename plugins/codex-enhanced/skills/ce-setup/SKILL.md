---
name: ce-setup
description: Set up Codex Enhanced (CE), register lifecycle hooks, verify trust, choose a preset, and run diagnostics.
---

# Codex Enhanced Setup

Use this skill when the user wants to install, enable, configure, or verify Codex Enhanced (CE).

## Steps

1. Run `python "${PLUGIN_ROOT}/scripts/ce_cli.py" doctor` (or `python plugins/codex-enhanced/scripts/ce_cli.py doctor` in source checkouts) to inspect Codex CLI version, `[features].hooks`, `plugin_hooks`, and existing hooks.
2. Explain the preset options briefly and let the user keep `balanced` (default) unless they ask for `light` (no Task Ledger / Completion Gate) or `persistent` (higher continuation cap and mandatory verification after edits):
   - `python "${PLUGIN_ROOT}/scripts/ce_cli.py" config preset <light|balanced|persistent>`
3. If `codex_plugin_hooks_feature` reports `plugin_hooks removed false` (or hooks are not yet registered in `$CODEX_HOME/hooks.json`), offer to run:
   - `python "${PLUGIN_ROOT}/scripts/ce_cli.py" install --register-user-hooks`
   Note: this preserves existing user hooks (creating a timestamped backup) and requires the user to review and trust the new hooks in Codex CLI (`/hooks`) or Codex Desktop (**Settings > Hooks**).
4. Re-run `doctor` and report the verified status concisely.
