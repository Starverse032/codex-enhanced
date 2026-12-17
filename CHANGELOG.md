# Changelog

All notable changes to Codex Enhanced (CE) are documented here.

## [3.0.0-preview.1] - 2026-12-17 (pre-release)

- **Pure-Tool Architecture (Zero Hooks & Zero Prompts)**: Removed `hooks/`, `manual-skills/`, `ce_hook.py`, `ce_evidence_mcp.py`, and all prompt-injection / execution-guard / stop-gate modules. Added `requires_local_executor: true` in `plugin.json`. Install and uninstall automatically clean up legacy `ce_hook.py` entries from `$CODEX_HOME/hooks.json`.
- **Antigravity Subagent Tools**: Added stdio MCP server `antigravity` (`antigravity_run`, `antigravity_start`, `antigravity_wait`, `antigravity_status`, `antigravity_cancel`, `antigravity_list_sessions`, `antigravity_read_session`, `antigravity_doctor`) with verbatim prompt passthrough.
- **Official Desktop Sync & CLI Fallback**: Added `desktop-sidecar` backend (communicating via `~/.agent-bridge/bridge-v1.sqlite3` with Antigravity Efficiency's official Sidecar) and official `agy --input-format stream-json --output-format stream-json` fallback.
- **Google Material Design 3 Sidebar UI**: Added `antigravity_sidebar` (`openai/ui` `global`) and `antigravity_panel` (`openai/ui` `thread`) backed by `ui://codex-enhanced/antigravity-monitor.html` with full session timeline, transcript reading, and follow-up composer.

## [2.0.0-preview.4] - 2026-12-04 (pre-release)

- Bundle the optional validation-evidence tool. Read only the native Codex caller’s exact task ledger, with no per-project registration or session ID entry.
- Missing or mismatched native identity or tool observation returns unavailable. Observer hooks only record the exact scoped tool call; continuation and native approval policy are unchanged.

## [2.0.0-preview.3] - 2026-12-04 (local preview)

- Added a project- and task-scoped, optional read-only MCP evidence reader. The model chooses whether to call it; install and hooks do not register it or inject prompts.

## [2.0.0-preview.2] - 2026-12-03 (pre-release)

- Added an optional read-only `task report --brief` view. It selects one outcome to check, one failure to narrow, or an existing result to inspect, rather than asking for a batch of tests.
- Current workspace/revision evidence is kept separate from manual attestations, old observations and child runs. A different passing invocation or unknown exit cannot resolve a known failing invocation in the brief.
- Kept Observer hooks silent and the legacy continuation path opt-in. Documented how to keep continuation without the generic post-edit verification reminder. No automatic test execution, changes to CI, or model prompting in the new feature.
- Full desktop/real-model validation is separate from release packaging.

## [2.0.0-preview.1] - 2026-12-03 (local preview)

- Observer is the default: no CE hook context, denial, rewriting, continuation, or automatic tests. Legacy behavior requires explicit modules.modelIntervention opt-in; older expanded configuration does not opt in.
- Task reports preserve scoped observations, including actual failures, and leave unchecked/unscoped/legacy results unknown. Manual attestations remain separate.
- Automatic plugin skills/onboarding removed; explicit-only workflow files are shipped outside the discovery directory.
- Upgrade audits CE's own skill cache without deleting its contents, warns about native cache replacement, and does not launch a native update over modified or unknown legacy skills. Re-register older CE bridges.

## [1.0.2] - 2026-12-01

### Fixed
- Prevented `Completion Gate` from repeatedly asking `"Run a relevant verification..."` on non-test tasks (e.g., PowerShell/Node ops scripts, hash checks, and documentation edits):
  - Doc-only edits (`.md`, `.txt`, `.rst`, `.adoc`, `.csv`, `.tsv`, `.log`) no longer require test runs.
  - Added recognition for hash/syntax verification commands (`Get-FileHash`, `sha256sum`, `shasum`, `certutil -hashfile`, `py_compile`, `node --check`).
  - Post-edit non-read shell commands that exit `0` count toward post-edit check coverage, and CE now prompts for verification at most once per edit batch.

## [1.0.1] - 2026-11-29

### Changed
- Unified runtime config/data directory resolution (`resolve_runtime_data_dir()` in `paths.py`) so `ce_cli.py config` and `doctor` operate on the exact same directory used by installed hooks.
- Strengthened default `balanced` preset (`maxContinuations: 3`, `requireVerificationAfterEdits: true`, `blockOnExplicitPartialProgress: true`) so edits without verification and explicit partial-progress stops are caught automatically while preserving Q&A pass-through.

## [1.0.0] - 2026-11-29

### Added
- Native Codex plugin package (`plugin.json` with `extensions.com.openai` + `.agents/plugins/marketplace.json`).
- 13-event lifecycle hook dispatcher (`ce_hook.py` + `hooks/hooks.json`) with strict per-event official Codex wire schema enforcement and SQLite-mutex event deduplication.
- Intent Engine & Dynamic Context (`context.py`): zero-noise pass-through for simple Q&A, concise task-adaptive guidance, compaction/resume Goal Anchor, and `AGENTS.md` overlap avoidance.
- Conservative Completion Gate (`completion.py`): deterministic continuation checks with hard-stop guards for user interrupts, cancellations, blockers, API failures, native `/goal`, delegated orchestrators, and stagnation.
- Execution Guard (`guard.py`): normalized tool fingerprinting, file-edit streak reset, repeat-failure recovery, redundant read/poll nudges.
- Task Ledger (`ledger.py`): per-session isolated state with atomic writes, secret redaction, corruption recovery, and retention pruning.
- Efficiency Monitor (`monitor.py`): local tracking of model requests, official token usage, tool calls, continuations, and hook latency.
- Antigravity `codex-subagent` & native `/goal` compatibility (`subagent.py`, `goals.py`).
- CLI (`ce_cli.py`), environment diagnostics (`doctor.py`), safe reversible hook-bridge installer (`installer.py`, `install.ps1`, `install.sh`), and 4 lightweight skills (`ce-setup`, `ce-deliver`, `ce-recover`, `ce-doctor`).
