
"""Match the host's MCP invocation to its passive native tool lifecycle."""
from __future__ import annotations

import time

from .ledger import fingerprint, redact_text, workspace_key

TOOL_NAME = "mcp__ce_evidence__validation_evidence"
_RECEIPTS = "_evidence_mcp_calls"
_TTL = 300


def call_key(value: object) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= 256 and value.isascii() and value.isprintable():
        return fingerprint(value)
    return None


def observe(event: str, payload: dict, state: dict) -> None:
    if event in {"Stop", "Interrupt", "SessionEnd"} and not payload.get("agent_id"):
        turn = payload.get("turn_id")
        if event == "SessionEnd" or (isinstance(turn, str) and redact_text(turn) == state["turn_state"]["turn_id"]):
            state.pop(_RECEIPTS, None)
        return
    if event not in {"PreToolUse", "PostToolUse"} or payload.get("tool_name") != TOOL_NAME or payload.get("agent_id"):
        return
    key = call_key(payload.get("tool_use_id"))
    turn = payload.get("turn_id")
    if not key or not isinstance(turn, str) or not turn or redact_text(turn) != state["turn_state"]["turn_id"]:
        return
    if event == "PostToolUse":
        state.get(_RECEIPTS, {}).pop(key, None)
        return
    cwd = payload.get("workspace_cwd") or payload.get("cwd")
    scope = workspace_key({"cwd": cwd})
    if not scope or scope != workspace_key(state) or payload.get("tool_input") != {}:
        return
    old = state.get(_RECEIPTS, {})
    now = time.time()
    retained = {k: v for k, v in old.items() if isinstance(v, dict)
                and isinstance(v.get("at"), (int, float)) and 0 <= now - v["at"] <= _TTL}
    receipt = {
        "at": now, "turn": state["turn_state"]["turn_id"], "scope": scope,
        "task": state["task"].get("task_id"), "revision": state["task"].get("acceptance_revision"),
    }
    retained[key] = receipt
    state[_RECEIPTS] = dict(list(retained.items())[-24:])


def is_bound(state: dict, call: object, native_turn: object) -> bool:
    key = call_key(call)
    if not key:
        return False
    row = state.get(_RECEIPTS, {}).get(key)
    if not isinstance(row, dict):
        return False
    at = row.get("at")
    return (isinstance(at, (int, float)) and 0 <= time.time() - at <= _TTL
            and isinstance(native_turn, str) and bool(native_turn)
            and row.get("turn") == redact_text(native_turn) == state["turn_state"]["turn_id"]
            and bool(row.get("scope")) and row["scope"] == workspace_key(state)
            and row.get("task") == state["task"].get("task_id")
            and row.get("revision") == state["task"].get("acceptance_revision"))

