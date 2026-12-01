# Changelog

All notable changes to Codex Enhanced (CE) are documented here.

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
