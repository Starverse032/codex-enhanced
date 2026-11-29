"""Detect execution mode using only hook payloads and environment markers."""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

MODES = {"interactive", "delegated_orchestrated", "delegated_exec"}
_MARKERS = (
    "CODEX_SUBAGENT_STATE_DIR", "CODEX_SUBAGENT_TASK_ID",
    "CODEX_SUBAGENT_RUN_DIR", "CODEX_SUBAGENT_LANE",
    "ANTIGRAVITY_EFFICIENCY_STATE_DIR", "ANTIGRAVITY_EFFICIENCY_TASK_ID",
    "ANTIGRAVITY_EFFICIENCY_RUN_DIR", "ANTIGRAVITY_EFFICIENCY_LANE",
)
_PROMPT_MARKER = re.compile(r"\[CE:delegated\]|\bdelegated_orchestrated\b", re.IGNORECASE)


@dataclass(frozen=True)
class ExecutionContext:
    mode: str = "interactive"
    is_delegated: bool = False
    is_orchestrated: bool = False
    disabled: bool = False
    reason: str = "interactive default"


def _context(mode: str, reason: str) -> ExecutionContext:
    return ExecutionContext(mode, mode != "interactive", mode == "delegated_orchestrated",
                            False, reason)


def detect_execution_context(payload: dict | None = None, env: Mapping[str, str] | None = None,
                             *, previous_mode: str | None = None) -> ExecutionContext:
    payload = {} if payload is None else payload
    env = os.environ if env is None else env
    if env.get("CODEX_ENHANCED_DISABLED") == "1":
        return ExecutionContext(disabled=True, reason="CODEX_ENHANCED_DISABLED")
    override = env.get("CODEX_ENHANCED_MODE")
    if override in MODES:
        return _context(override, "CODEX_ENHANCED_MODE")
    for marker in _MARKERS:
        if env.get(marker):
            return _context("delegated_orchestrated", marker)
    prompt = payload.get("prompt")
    if isinstance(prompt, str) and _PROMPT_MARKER.search(prompt[:8192]):
        return _context("delegated_orchestrated", "prompt marker")
    if previous_mode == "delegated_orchestrated":
        return _context(previous_mode, "session delegation")
    if payload.get("permission_mode") == "dontAsk" or env.get("CODEX_EXEC") == "1":
        return _context("delegated_exec", "non-interactive execution")
    if previous_mode == "delegated_exec" and not payload.get("permission_mode"):
        return _context(previous_mode, "session delegation")
    return ExecutionContext()
