# Technical Research & Community Reference Summary

This document records verified findings from official OpenAI documentation, local Codex runtime probing, and community repositories inspected during the design of Codex Enhanced (CE).

## 1. Local Codex Runtime Verification
- **Installed Desktop Build**: `OpenAI.Codex` `26.1120.6357.0`
- **Codex CLI**: `codex-cli 0.171.0-alpha.13.2`
- **Feature Flags (`codex features list`)**:
  - `plugins`: `stable true`
  - `hooks`: `stable true`
  - `goals`: `stable true`
  - `memories`: `stable true`
  - `plugin_hooks`: `removed false`
- **Empirical Hook Findings**:
  - `codex plugin marketplace add` and `codex plugin add` natively accept root `plugin.json` (`$schema: "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"`, `extensions.com.openai`) and `.agents/plugins/marketplace.json`.
  - In `codex exec` on `0.171.0-alpha.13.2`, plugin-bundled `hooks/hooks.json` did not execute, whereas `$CODEX_HOME/hooks.json` executed `UserPromptSubmit` and `Stop` hooks cleanly.
  - On Windows, hook commands starting with a quoted executable path (`"C:\...\python.exe" "..."`) fail under `cmd.exe /c` quote stripping; commands starting with `python "<path>"` execute reliably.

## 2. Official Specifications Referenced
- **Plugins & Manifests**: `https://developers.openai.com/plugins/build/plugins` and `https://developers.openai.com/plugins/concepts/plugins` — root `plugin.json` with `extensions.com.openai`, `.agents/plugins/marketplace.json`, and local-only eligibility for plugins containing lifecycle hooks.
- **Lifecycle Hooks**: `https://learn.chatgpt.com/docs/hooks` — 13 supported events, strict per-event JSON schemas (notably `Stop` / `SubagentStop` using top-level `decision: "block"` + `reason` without `hookSpecificOutput`, `PreToolUse` disallowing `continue`/`stopReason`/`suppressOutput`, `Interrupt`/`SessionEnd` max 3s timeout), and cryptographic hash trust in `config.toml`.
- **Codex Goals**: `https://developers.openai.com/cookbook/examples/codex/using_goals_in_codex` — `/goal`, `/goal pause`, `/goal resume`, `/goal clear`, persisted thread-scoped state in `goals_1.sqlite` (`thread_goals` table).

## 3. Community Repositories Evaluated
| Repository | License | Status (verified via GitHub API) | Key Ideas | Adopted / Rejected in CE |
|---|---|---|---|---|
| `huahuadeliaoliao/long-long-run` | Apache-2.0 | Active (pushed 2026-05-05, 7 stars) | Intent-Noise Cancellation (INC), durable mainline, evidence chains, Stop guard | Adopted lightweight Task Ledger & compaction Goal Anchor; rejected heavy mandatory INC/ACTIVE ceremony for simple tasks. |
| `oxfordpierpont/auto-continue` | — | Active | Deterministic Python `UserPromptSubmit` + `Stop` hook, bounded continuation cap (6), Q&A pass-through | Adopted deterministic zero-LLM-call hook design and bounded continuation caps; replaced prose-keyword detection with structured/verification-based triggers. |
| `shanraisshan/codex-cli-hooks` | None specified | Active (pushed 2026-06-04, 75 stars) | Multi-event starter hooks in `hooks.json` | Referenced for `hooks.json` layout; built independent cross-platform Windows/POSIX dispatcher. |
| `obra/superpowers` | MIT | Active (pushed 2026-11-28, 328k+ stars) | Modular skills (`brainstorming`, `writing-plans`, `test-driven-development`, `systematic-debugging`, `verification-before-completion`) | Preserved complementarity; CE avoids duplicating Superpowers workflows. |
