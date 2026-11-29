---
name: ce-doctor
description: Diagnose Codex Enhanced installation, hook trust, conflicts, efficiency stats, and configuration.
---

# Codex Enhanced Diagnostics

Use this skill when hooks are not firing, continuations behave unexpectedly, or the user wants to inspect CE efficiency stats and configuration.

## Steps

1. Run `python "${PLUGIN_ROOT}/scripts/ce_cli.py" doctor --json`.
2. Inspect session telemetry if relevant: `python "${PLUGIN_ROOT}/scripts/ce_cli.py" stats --all`.
3. Check for:
   - Untrusted hooks (user must approve in `/hooks` or **Settings > Hooks**).
   - `plugin_hooks` feature status (`removed false` requires `--register-user-hooks` bridge).
   - Disabled modules or `light` preset when Completion Gate was expected.
   - Logged errors in `errors.log`.
4. Report verified findings concisely and apply safe fixes only when authorized.
