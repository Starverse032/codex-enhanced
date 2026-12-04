"""Codex lifecycle dispatch and event-specific wire outputs."""
from __future__ import annotations

import time

from . import completion, context, goals, guard, monitor, subagent
from .config import hook_config, intervention_mode, load_config
from .ledger import (
    is_duplicate_event, new_task, new_turn, redact_text, resolve_runtime_data_dir,
    session_transaction, short_text,
)

from .evidence_binding import observe as observe_evidence_call

EVENTS = frozenset({
    "SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest", "PostToolUse",
    "PreModelRequest", "PostModelRequest", "SubagentStart", "SubagentStop", "PreCompact",
    "PostCompact", "Stop", "Interrupt", "SessionEnd",
})
_CONTEXT_EVENTS = {"SessionStart", "UserPromptSubmit", "SubagentStart", "PreToolUse", "PostToolUse"}


def _wire_output(event: str, result: dict) -> dict:
    """Allow only the fields CE emits for each event."""
    if event in {"Stop", "SubagentStop"}:
        reason = result.get("reason")
        if result.get("decision") == "block" and isinstance(reason, str) and reason:
            return {"decision": "block", "reason": reason}
        return {}
    if event == "Interrupt":
        message = result.get("systemMessage")
        return {"systemMessage": message} if isinstance(message, str) and message else {}
    if event == "PreToolUse":
        specific = result.get("hookSpecificOutput", {})
        reason = specific.get("permissionDecisionReason")
        if specific.get("permissionDecision") == "deny" and isinstance(reason, str) and reason:
            return {"hookSpecificOutput": {
                "hookEventName": event, "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }}
    message = result.get("additionalContext")
    if event in _CONTEXT_EVENTS and isinstance(message, str) and message:
        return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": message}}
    return {}


def _begin_turn(event: str, payload: dict, session: dict) -> None:
    if payload.get("agent_id"):
        return
    turn = session["turn_state"]
    turn_id = payload.get("turn_id")
    if (event in {"PreModelRequest", "PostModelRequest", "PreCompact", "PostCompact", "PostToolUse"}
            and turn["turn_id"] is not None):
        # Tool results can arrive after a later turn begins; they cannot start
        # a new root turn when an earlier lifecycle event has already done so.
        return
    if isinstance(turn_id, str) and turn_id:
        turn_id = redact_text(turn_id)
        if turn_id == turn["turn_id"] or turn_id in session.get("_retired_turns", ()):
            return
    elif event == "UserPromptSubmit":
        turn_id = None
    else:
        return
    if turn["turn_id"] is not None:
        session["_retired_turns"] = (session.get("_retired_turns", []) + [turn["turn_id"]])[-32:]
    session["_turn_generation"] = session.get("_turn_generation", 0) + 1
    session["turn_state"] = new_turn(turn_id, turn["total_continuations"])


def _agent_event(event: str, payload: dict, session: dict, cfg: dict) -> dict:
    agent_id = payload.get("agent_id")
    if not isinstance(agent_id, str) or not agent_id:
        return {}
    agent_id = redact_text(agent_id)
    agents = session["subagents"]
    if event == "SubagentStart":
        agents[agent_id] = {
            "agent_type": short_text(str(payload.get("agent_type") or "unknown"), 100),
            "status": "running",
            "started_at": time.time(),
        }
        scoped = subagent.ExecutionContext("delegated_orchestrated", True, True, reason="native subagent")
        message = context.build_session_start_context({}, session, cfg, scoped)
        return {"additionalContext": message} if message else {}
    # Subagents and their parent share the ledger. The parent Stop hook owns continuation.
    if agent_id in agents:
        status = payload.get("status")
        agents[agent_id]["status"] = status if status in {"failed", "cancelled"} else "completed"
    return {}


def _native_goal(event: str, payload: dict, session: dict, cfg: dict) -> None:
    if not cfg["modules"]["nativeGoalCompat"] or payload.get("agent_id"):
        return
    if event == "UserPromptSubmit" and goals.apply_goal_prompt(session, payload.get("prompt")):
        return
    if event in {"SessionStart", "Stop"} and cfg["compatibility"]["detectNativeGoalSqlite"]:
        active = goals.probe_native_goal(payload.get("thread_id") or payload["session_id"])
        if active is not None:
            session["native_goal_active"] = active


def _handle(event: str, payload: dict, session: dict, cfg: dict,
            exec_ctx: subagent.ExecutionContext) -> dict:
    modules = cfg["modules"]
    _begin_turn(event, payload, session)
    if event in {"Stop", "Interrupt"}:
        turn_id = payload.get("turn_id")
        current = session["turn_state"]["turn_id"]
        if isinstance(turn_id, str) and turn_id and current is not None and redact_text(turn_id) != current:
            return {}
    _native_goal(event, payload, session, cfg)
    if event == "SessionStart":
        if (payload.get("source") == "clear" and not payload.get("agent_id")
                and session["task"]["status"] == "active"):
            session["task"] = new_task()
        return {"additionalContext": context.build_session_start_context(payload, session, cfg, exec_ctx)}
    if event == "UserPromptSubmit":
        return {"additionalContext": context.build_user_prompt_context(payload, session, cfg, exec_ctx)}
    if event == "PreToolUse":
        return guard.handle_pre_tool_use(payload, session, cfg)
    if event == "PostToolUse":
        outcome = guard.tool_outcome(payload)
        monitor.record_tool_call(session, outcome is False, enabled=modules["efficiencyMonitor"])
        return guard.handle_post_tool_use(payload, session, cfg, outcome=outcome)
    if event == "Stop":
        return completion.evaluate_stop(payload, session, cfg, exec_ctx)
    if event == "PreModelRequest":
        monitor.record_pre_model_request(payload, session, enabled=modules["efficiencyMonitor"])
    elif event == "PostModelRequest":
        monitor.record_post_model_request(payload, session, enabled=modules["efficiencyMonitor"])
    elif event in {"SubagentStart", "SubagentStop"} and modules["subagentCompat"]:
        return _agent_event(event, payload, session, cfg)
    elif event == "Interrupt":
        session["turn_state"]["interrupted"] = True
    elif event == "SessionEnd" and not payload.get("agent_id"):
        session.pop("_model_requests", None)
        session.pop("_tool_starts", None)
        for agent in session["subagents"].values():
            if agent["status"] == "running":
                agent["status"] = "cancelled"
    # PermissionRequest and compaction notifications are observed without a decision.
    return {}


def _log_error(event_name: str, error: Exception, explicit_data_dir) -> None:
    try:
        root = resolve_runtime_data_dir(explicit_data_dir)
        root.mkdir(parents=True, exist_ok=True)
        detail = short_text(f"{event_name} {type(error).__name__}: {error}", 600)
        with (root / "errors.log").open("a", encoding="utf-8", errors="backslashreplace") as stream:
            stream.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {detail}\n")
    except Exception:
        # An unavailable ledger or log directory must never break the calling hook.
        pass


def dispatch(event_name: str, payload: dict, source: str = "unknown", explicit_data_dir=None) -> dict:
    """Run one event under the session mutex, returning an official hook response."""
    started = time.perf_counter()
    try:
        if event_name not in EVENTS or not isinstance(payload, dict):
            return {}
        initial = subagent.detect_execution_context(payload)
        if initial.disabled or not payload.get("session_id"):
            return {}
        explicit_data_dir = resolve_runtime_data_dir(explicit_data_dir)
        configured, _, _ = load_config(explicit_data_dir)
        legacy = intervention_mode(configured) == "legacy"
        cfg = hook_config(configured)
        with session_transaction(payload["session_id"], explicit_data_dir) as session:
            if source in {"plugin", "user-hooks"}:
                observe_evidence_call(event_name, payload, session)
            if is_duplicate_event(session, event_name, payload,
                                  cfg["compatibility"]["dedupWindowSeconds"], source=source):
                return {}
            compatible = cfg["modules"]["subagentCompat"]
            child = bool(payload.get("agent_id"))
            if compatible and child:
                exec_ctx = subagent.ExecutionContext(
                    "delegated_orchestrated", True, True, reason="native subagent"
                )
            elif compatible:
                exec_ctx = subagent.detect_execution_context(payload, previous_mode=session["mode"])
            else:
                exec_ctx = subagent.ExecutionContext()
            if not child:
                session["mode"] = exec_ctx.mode
                if event_name in {"SessionStart", "UserPromptSubmit"} or not session["cwd"]:
                    # Native tool payloads expose the tool's effective cwd,
                    # which can belong to a different project or worktree.
                    cwd = payload.get("workspace_cwd") or payload.get("cwd")
                    if isinstance(cwd, str) and cwd:
                        session["cwd"] = redact_text(cwd)
            observed = _handle(event_name, payload, session, cfg, exec_ctx)
            # A future handler cannot accidentally give Observer model-visible behavior.
            result = _wire_output(event_name, observed) if legacy else {}
            if cfg["modules"]["efficiencyMonitor"]:
                monitor.record_hook_runtime(session, (time.perf_counter() - started) * 1000)
            return result
    except Exception as exc:
        _log_error(event_name, exc, explicit_data_dir)
        return {}
