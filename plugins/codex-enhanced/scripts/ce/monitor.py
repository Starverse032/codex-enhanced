"""Local metrics from hook events and provider-reported token usage."""
from __future__ import annotations

import math
import time

from .ledger import (
    TOKEN_KEYS, list_sessions, load_session, model_request_key, new_metrics, redact_text, short_text,
)


def _nonnegative_int(value) -> int | None:
    if type(value) is int and value >= 0:
        return value
    if type(value) is float and math.isfinite(value) and value >= 0:
        return round(value)
    return None


def record_pre_model_request(payload: dict, session: dict, *, enabled: bool = True) -> None:
    if not enabled:
        return
    session["metrics"]["model_requests"] += 1
    pending = session.setdefault("_model_requests", {})
    if len(pending) >= 64:
        oldest = min(pending, key=lambda key: pending[key]["started_at"])
        del pending[oldest]
    pending[model_request_key(payload)] = {
        "started_at": time.time(),
        "model": short_text(str(payload.get("model") or ""), 120),
    }


def record_post_model_request(payload: dict, session: dict, *, enabled: bool = True) -> None:
    raw_status = payload.get("status")
    status = raw_status.casefold() if isinstance(raw_status, str) else ""
    if status not in {"completed", "failed", "cancelled"}:
        status = None
    raw_error = payload.get("error")
    error = short_text(raw_error) if isinstance(raw_error, str) else ""
    # Native child sampling shares the parent session ID and cannot replace its stop status.
    turn = session["turn_state"]
    turn_id = payload.get("turn_id")
    current_turn = not turn_id or (
        isinstance(turn_id, str) and redact_text(turn_id) == turn["turn_id"]
    )
    if (not payload.get("agent_id") and current_turn
            and payload.get("kind") in {None, "sampling"}):
        if status == "failed":
            turn["consecutive_failures"] += 1
        elif status == "completed" and turn["last_model_status"] == "failed":
            turn["consecutive_failures"] = 0
        turn["last_model_status"] = status
        turn["last_model_error"] = error
    if not enabled:
        return
    metrics = session["metrics"]
    if status == "failed":
        metrics["model_failures"] += 1
    elif status == "cancelled":
        metrics["model_cancellations"] += 1
    start = session.get("_model_requests", {}).pop(model_request_key(payload), None)
    latency = _nonnegative_int(payload.get("latency_ms"))
    if latency is None and start is not None:
        latency = round(max(0, time.time() - start["started_at"]) * 1000)
    if latency is not None:
        metrics["model_latency_ms_total"] += latency
    session["_last_model_request"] = {
        "model": start["model"] if start else short_text(str(payload.get("model") or ""), 120),
        "started_at": start["started_at"] if start else None,
        "status": status,
        "error": error,
        "latency_ms": latency,
    }
    usage = payload.get("token_usage")
    if isinstance(usage, dict):
        for key in TOKEN_KEYS:
            count = usage.get(key)
            if type(count) is int and count >= 0:
                metrics["token_usage"][key] += count


def record_tool_call(session: dict, failed: bool, *, enabled: bool = True) -> None:
    # Completion uses the observed tool count as part of its progress snapshot.
    session["metrics"]["tool_calls"] += 1
    if failed and enabled:
        session["metrics"]["tool_failures"] += 1


def record_hook_runtime(session: dict, elapsed_ms: float) -> None:
    metrics = session["metrics"]
    metrics["hook_calls"] += 1
    metrics["hook_ms_total"] += max(0, round(elapsed_ms))


def _aggregate(sessions: list[dict]) -> dict:
    totals = new_metrics()
    for session in sessions:
        metrics = session["metrics"]
        for key, value in metrics.items():
            if key == "token_usage":
                for token in TOKEN_KEYS:
                    totals[key][token] += value[token]
            elif key in totals:
                totals[key] += value
    return totals


def format_stats(session_id: str | None = None, all_sessions: bool = False,
                 explicit_data_dir=None) -> dict:
    """Return structured totals with a display summary for one or all sessions.

    Without a selector, report the most recently updated saved session.
    """
    if all_sessions or session_id is None:
        sessions = list_sessions(explicit_data_dir)
        if not all_sessions:
            sessions = sessions[:1]
    else:
        sessions = [load_session(session_id, explicit_data_dir)]
    selected_id = sessions[0]["session_id"] if len(sessions) == 1 and not all_sessions else None
    totals = _aggregate(sessions)
    result = {"session_id": selected_id, "session_count": len(sessions), "metrics": totals}
    if not sessions:
        return {**result, "summary": "No Codex Enhanced sessions recorded."}
    scope = f"Session {short_text(selected_id)}" if selected_id else f"{len(sessions)} sessions"
    lines = [
        f"Codex Enhanced — {scope}",
        f"Model requests {totals['model_requests']:,} | failures {totals['model_failures']:,} "
        f"| cancellations {totals['model_cancellations']:,}",
        f"Tools {totals['tool_calls']:,} | failures {totals['tool_failures']:,} "
        f"| repeats blocked {totals['blocked_repeats']:,} | nudges {totals['nudges']:,}",
        f"Continuations {totals['continuations']:,} | hooks {totals['hook_calls']:,} "
        f"({totals['hook_ms_total']:,} ms) | model latency {totals['model_latency_ms_total']:,} ms",
        "Reported tokens — " + " | ".join(
            f"{key.removesuffix('_tokens').replace('_', ' ')} {count:,}"
            for key, count in totals["token_usage"].items()
        ),
    ]
    return {**result, "summary": "\n".join(lines)}
