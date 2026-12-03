"""Persistent task, turn, and hook state, isolated by session."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from . import MARKETPLACE_NAME, PLUGIN_NAME
from .paths import codex_home, data_dir, session_file, sessions_dir, validate_session_id

_SECRETS = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
    r"[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)"
    r"|\b(?:sk-[\w-]+|AIza[\w-]+|ghp_[\w-]+)"
    r"|\bBearer[ \t]+[^\s'\";,<>]+"
    r"""|\b(?:password|token)\s*=\s*(?:"[^"]*"|'[^']*'|[^\s;,&]+)""",
    re.IGNORECASE,
)
_SESSION_JSON = re.compile(r"[0-9a-f]{64}\.json")
_EVIDENCE_VERSION = 2
_TASK_LISTS = (
    "acceptance_criteria", "completed_items", "pending_items", "decisions",
    "modified_files", "verifications", "blockers",
)
TOKEN_KEYS = (
    "input_tokens", "cached_input_tokens", "output_tokens",
    "reasoning_output_tokens", "total_tokens",
)


def redact_text(value: str) -> str:
    return _SECRETS.sub("[REDACTED]", value)


def short_text(value: str, limit: int = 500) -> str:
    """Redact and flatten a message before applying its storage limit."""
    return " ".join(redact_text(value).split())[:limit]


def fingerprint(value) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def new_task() -> dict:
    return {
        "task_id": None, "goal": "", **{key: [] for key in _TASK_LISTS},
        "status": "idle", "created_at": None, "updated_at": None,
        "acceptance_revision": 0, "acceptance_prompt_key": None,
    }


def new_turn(turn_id: str | None = None, total_continuations: int = 0) -> dict:
    return {
        "turn_id": turn_id, "edits_in_turn": 0, "code_edits_in_turn": 0,
        "unverified_edits": 0, "commands_after_last_edit": 0,
        "verification_prompted_at_edits": None, "verification_epoch": 0,
        "last_verification_passed": None, "last_verification_summary": "",
        "last_verification_version": 0,
        "last_model_status": None, "last_model_error": "", "interrupted": False,
        "continuations_in_turn": 0, "total_continuations": total_continuations,
        "consecutive_failures": 0, "last_progress_snapshot": None, "tool_calls_in_turn": 0,
    }


def new_metrics() -> dict:
    counters = (
        "model_requests", "model_failures", "model_cancellations",
        "model_latency_ms_total", "tool_calls", "tool_failures", "blocked_repeats",
        "nudges", "continuations", "hook_calls", "hook_ms_total",
    )
    return {
        **dict.fromkeys(counters, 0),
        "token_usage": dict.fromkeys(TOKEN_KEYS, 0),
    }


def new_session(session_id: str, cwd: str = "") -> dict:
    return {
        "session_id": validate_session_id(session_id), "cwd": cwd,
        "mode": "interactive", "native_goal_active": False, "task": new_task(),
        "turn_state": new_turn(),
        "guard_state": {
            "recent_calls": [], "fail_streaks": {}, "read_counts": {}, "poll_counts": {},
        },
        "subagents": {}, "metrics": new_metrics(),
    }


def resolve_runtime_data_dir(explicit_data_dir=None) -> Path:
    """Share the installed plugin ledger with CE's CLI and hook bridges."""
    if explicit_data_dir or any(os.environ.get(key, "").strip() for key in (
        "CODEX_ENHANCED_DATA", "PLUGIN_DATA", "CLAUDE_PLUGIN_DATA",
    )):
        return data_dir(explicit_data_dir)
    # Codex supplies PLUGIN_DATA only to the bundled hook registration.
    plugins = codex_home() / "plugins"
    if (plugins / "cache" / MARKETPLACE_NAME / PLUGIN_NAME).is_dir():
        return data_dir(plugins / "data" / f"{PLUGIN_NAME}-{MARKETPLACE_NAME}")
    return data_dir()


def _sanitize(value):
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [_sanitize(item) for item in value]
    if isinstance(value, dict):
        return {redact_text(key): _sanitize(item) for key, item in value.items()}
    return value


@contextmanager
def _mutex(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(root / "ledger.lock.sqlite3", timeout=1.0, isolation_level=None)
    try:
        db.execute("BEGIN IMMEDIATE")
        yield
    finally:
        # The database provides only a lock. Closing releases it even after an exception.
        db.close()


def _fill_missing(state: dict, defaults: dict) -> None:
    for key, value in defaults.items():
        if key not in state:
            state[key] = value
        elif isinstance(value, dict):
            if not isinstance(state[key], dict):
                raise ValueError(f"invalid session field {key}")
            _fill_missing(state[key], value)
        elif isinstance(value, (list, str, bool, int)) and type(state[key]) is not type(value):
            raise ValueError(f"invalid session field {key}")


def _read_session(path: Path, session_id: str | None = None) -> dict | None:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            raise ValueError("session is not an object")
        stored_id = validate_session_id(state.get("session_id"))
        if session_id is not None and stored_id != redact_text(session_id):
            raise ValueError("session ID mismatch")
        _fill_missing(state, new_session(stored_id))
        turn = state["turn_state"]
        if turn["last_verification_version"] != _EVIDENCE_VERSION:
            # Older cached booleans are not proof for this runtime. Preserve
            # the original history below for human review, not for a gate.
            turn["last_verification_passed"] = None
            turn["last_verification_summary"] = ""
        return state
    except FileNotFoundError:
        return None
    except (ValueError, RecursionError):
        os.replace(path, path.with_suffix(f".corrupt-{uuid4().hex}"))
        return None


def _write_session(path: Path, state: dict) -> None:
    # Exclusive creation avoids following a stale link and permits independent recovery
    # after a process is killed between writing and replacing the session file.
    tmp = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        with tmp.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(_sanitize(state), stream, ensure_ascii=True, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def session_transaction(session_id: str, explicit_data_dir=None):
    """Load, mutate, and save a session while holding the ledger mutex."""
    session_id = validate_session_id(session_id)
    path = session_file(session_id, resolve_runtime_data_dir(explicit_data_dir))
    with _mutex(path.parent):
        state = _read_session(path, session_id) or new_session(session_id)
        before = json.dumps(state, sort_keys=True)
        yield state
        if json.dumps(state, sort_keys=True) != before:
            _write_session(path, state)


def load_session(session_id: str, explicit_data_dir=None) -> dict:
    """Return a session snapshot, or fresh state if there is no saved session."""
    path = session_file(session_id, resolve_runtime_data_dir(explicit_data_dir))
    if not path.parent.is_dir():
        return new_session(session_id)
    with _mutex(path.parent):
        return _read_session(path, validate_session_id(session_id)) or new_session(session_id)


def _session_files(root: Path):
    return sorted(
        path for path in root.iterdir()
        if _SESSION_JSON.fullmatch(path.name) and not path.is_symlink() and path.is_file()
    )


def list_sessions(explicit_data_dir=None) -> list[dict]:
    root = sessions_dir(resolve_runtime_data_dir(explicit_data_dir))
    if not root.is_dir():
        return []
    with _mutex(root):
        paths = sorted(_session_files(root), key=lambda path: path.stat().st_mtime_ns, reverse=True)
        return [state for path in paths if (state := _read_session(path))]


def prune_sessions(days, dry_run: bool = False, explicit_data_dir=None) -> list[str]:
    """Return the stale session paths selected for removal as JSON-ready strings."""
    if type(days) not in (int, float) or not math.isfinite(days) or days < 0:
        raise ValueError("days must be a finite non-negative number")
    root = sessions_dir(resolve_runtime_data_dir(explicit_data_dir))
    if not root.is_dir():
        return []
    cutoff = time.time() - days * 86400
    with _mutex(root):
        stale = [path for path in _session_files(root) if path.stat().st_mtime < cutoff]
        if not dry_run:
            for path in stale:
                path.unlink(missing_ok=True)
        return [str(path) for path in stale]


def model_request_key(payload: dict) -> str:
    return fingerprint((
        payload.get("thread_id") or payload.get("agent_id"),
        payload.get("turn_id"), payload.get("kind"), payload.get("request_id"),
        payload.get("attempt_number"), payload.get("model"),
    ))


def is_duplicate_event(session: dict, event_name: str, payload: dict, window_sec: float,
                       *, source: str = "unknown") -> bool:
    """Check and record a deduplication key inside the session transaction."""
    if window_sec <= 0:
        return False
    identity = payload.get("tool_use_id")
    idless = event_name in {"PermissionRequest", "PreCompact", "PostCompact",
                            "PreModelRequest", "PostModelRequest"}
    if event_name in {"PreModelRequest", "PostModelRequest"} and payload.get("request_id"):
        identity = model_request_key(payload)
    elif event_name == "UserPromptSubmit":
        identity = (payload.get("agent_id"), payload.get("prompt_hash") or payload.get("prompt"))
    elif not idless:
        identity = identity or payload.get("agent_id") or payload.get("prompt_hash")
    idless = idless and identity is None
    if identity is None:
        # Retain only a hash. Lifecycle payloads can contain assistant text and tool results.
        identity = payload
    if event_name == "Stop":
        turn = session["turn_state"]
        turn_id = payload.get("turn_id")
        edits = turn["edits_in_turn"]
        if isinstance(turn_id, str) and turn_id and redact_text(turn_id) != turn["turn_id"]:
            edits = 0
        identity = (identity, session["metrics"]["tool_calls"], edits,
                    len(session["task"]["completed_items"]))
    key = fingerprint((payload.get("turn_id"), event_name, identity))
    now = time.time()
    seen = session.setdefault("_recent_events", {})
    for old_key, entry in list(seen.items()):
        if not 0 <= now - entry["at"] <= window_sec:
            del seen[old_key]
    entry = seen.get(key)
    if entry is not None:
        # Hooks without IDs can legitimately repeat through the same registration.
        # Pair identical payloads from the two registrations once per occurrence.
        if not idless or source == "unknown" or entry["source"] == "unknown":
            return True
        if entry["source"] != source:
            del seen[key]
            return True
    if len(seen) >= 512:
        del seen[min(seen, key=lambda item: seen[item]["at"])]
    seen[key] = {"at": now, "source": source}
    return False


def _criterion_specs(task: dict) -> list[tuple[str, str]]:
    """Keep public IDs stable across checklist reorderings and turn changes."""
    return [
        ("ac-" + fingerprint((task.get("task_id"), text))[:12], text)
        for text in task["acceptance_criteria"] if isinstance(text, str) and text
    ]


def _valid_evidence_version(check: dict) -> bool:
    if check.get("evidence_version") == _EVIDENCE_VERSION:
        return True
    # The previous structured CLI required explicit passed + criteria IDs for
    # bound manual notes. Preserve this as an attestation, never as a tool run.
    return (check.get("kind") == "manual" and bool(check.get("criterion_ids"))
            and type(check.get("task_revision")) is int and type(check.get("passed")) is bool)


def acceptance_rows(task: dict) -> list[dict]:
    """Project each criterion from the newest eligible, explicitly bound observation."""
    revision = task.get("acceptance_revision", 0)
    current, stale, untrusted = {}, set(), set()
    for check in reversed(task["verifications"]):
        if not isinstance(check, dict) or check.get("eligible") is not True:
            continue
        bindings = check.get("criterion_ids")
        if not isinstance(bindings, list):
            continue
        for key in bindings:
            if not isinstance(key, str):
                continue
            if not _valid_evidence_version(check):
                untrusted.add(key)
            elif check.get("task_revision") == revision:
                current.setdefault(key, check)
            else:
                stale.add(key)

    rows = []
    for key, text in _criterion_specs(task):
        check = current.get(key)
        status = "unknown"
        evidence = None
        reason = ("stale_evidence" if key in stale else
                  "legacy_without_provenance" if key in untrusted else "no_bound_evidence")
        if check is not None:
            outcome = check.get("passed")
            status = "verified" if outcome is True else "failed" if outcome is False else "unknown"
            reason = "result_unobserved" if status == "unknown" else None
            evidence = {
                "source": check.get("kind", "tool"),
                "summary": check.get("summary", ""),
                "at": check.get("at"),
            }
        rows.append({"id": key, "text": text, "status": status, "reason": reason, "evidence": evidence})
    return rows


def _report_observations(task: dict) -> list[dict]:
    """Keep recent command and manual observations separate from acceptance."""
    observations = []
    revision = task.get("acceptance_revision", 0)
    for check in task["verifications"][-20:]:
        if not isinstance(check, dict):
            continue
        passed = check.get("passed")
        reason = None
        if not _valid_evidence_version(check):
            reason = "legacy_without_provenance"
        elif check.get("eligible") is not True:
            reason = "outside_current_scope"
        elif check.get("task_revision") != revision:
            reason = "stale_evidence"
        elif type(passed) is not bool:
            reason = "result_unobserved"
        status = "unknown" if reason else "passed" if passed is True else "failed"
        observations.append({
            "status": status, "reason": reason,
            "source": check.get("kind", "legacy"),
            "summary": check.get("summary", ""), "at": check.get("at"),
            "cwd": check.get("cwd"), "revision": check.get("task_revision"),
        })
    return observations


def _acceptance_report(task: dict) -> dict:
    rows = acceptance_rows(task)
    counts = {"verified": 0, "failed": 0, "unknown": 0}
    for row in rows:
        counts[row["status"]] += 1
    return {
        "schema_version": 1,
        "task_id": task["task_id"],
        "status": task["status"],
        "acceptance_revision": task["acceptance_revision"],
        "criteria": rows,
        "counts": counts,
        "observations": _report_observations(task),
        "unbound_checks": sum(
            1 for check in task["verifications"]
            if isinstance(check, dict) and not check.get("criterion_ids")
        ),
    }


def workspace_key(session: dict) -> str | None:
    """Bind brief-report evidence to this host's workspace, without exporting its path."""
    value = session.get("cwd")
    if not isinstance(value, str) or not os.path.isabs(value):
        return None
    return fingerprint(os.path.normcase(os.path.normpath(value)))


def record_verification(session: dict, passed: bool | None, summary: str, *,
                        agent_id: str | None = None, turn_id: str | None = None,
                        tool_use_id: str | None = None, cwd: str | None = None,
                        verification_epoch: int | None = None, kind: str = "tool",
                        criterion_ids=None, eligible: bool = True, check_key: str | None = None) -> None:
    """Record an observation; only a current parent result can update its turn."""
    if passed is not None and type(passed) is not bool:
        raise ValueError("passed must be boolean or unknown")
    summary = short_text(summary)
    turn = session["turn_state"]
    task = session["task"]
    is_current = (eligible is True and not agent_id
                  and (turn_id is None or isinstance(turn_id, str)
                       and redact_text(turn_id) == turn["turn_id"])
                  and (verification_epoch is None or type(verification_epoch) is int
                       and verification_epoch == turn.get("verification_epoch", 0)))
    bindings = []
    if criterion_ids:
        known = {key for key, _ in _criterion_specs(task)}
        bindings = [key for key in _task_items(criterion_ids) if key in known]

    # A human/agent note cannot replace the outcome of a machine check.
    if is_current and passed is not None and kind == "tool":
        turn["last_verification_version"] = _EVIDENCE_VERSION
        turn["last_verification_passed"] = passed
        turn["last_verification_summary"] = summary
        if passed:
            turn["unverified_edits"] = 0

    now = time.time()
    check = {
        "passed": passed, "summary": summary, "at": now, "kind": kind,
        "evidence_version": _EVIDENCE_VERSION, "workspace_key": workspace_key(session),
        "criterion_ids": bindings, "eligible": bool(is_current),
        "task_revision": task.get("acceptance_revision", 0),
    }
    if kind == "tool" and check_key is not None:
        check["check_key"] = check_key
    for key, val in (("agent_id", agent_id), ("turn_id", turn_id),
                     ("tool_use_id", tool_use_id), ("cwd", cwd)):
        if isinstance(val, str) and val:
            check[key] = short_text(val, 300 if key != "cwd" else 800)
    if verification_epoch is not None:
        check["verification_epoch"] = verification_epoch
    task["verifications"].append(check)
    del task["verifications"][:-100]
    if task["status"] == "active" and is_current:
        task["updated_at"] = now


def _task_items(value: str | list[str]) -> list[str]:
    values = [value] if isinstance(value, str) else value
    if not isinstance(values, (list, tuple)) or any(not isinstance(item, str) for item in values):
        raise ValueError("task items must be strings")
    return list(dict.fromkeys(short_text(item, 2000) for item in values if item.strip()))


def task_command(action: str, session_id: str, *, goal: str | None = None,
                 acceptance_criteria=None, pending_items=None, completed_items=None,
                 decisions=None, modified_files=None, blockers=None, summary: str | None = None,
                 passed: bool | None = None, cwd: str | None = None,
                 criterion_ids=None, explicit_data_dir=None, brief: bool = False) -> dict:
    """Apply an explicit task command and return the resulting task snapshot.

    Set starts a fresh task. Update replaces supplied lists and removes completed
    items from pending work. Supplying an empty blockers list clears blockers.
    """
    if brief and action != "report":
        raise ValueError("--brief can only be used with task report")
    if criterion_ids is not None and action != "verify":
        raise ValueError("--criterion can only be used with task verify")
    if action in {"status", "report"}:
        session = load_session(session_id, explicit_data_dir)
        if brief:
            from .focus import focus_report
            return focus_report(session)
        task = session["task"]
        return _acceptance_report(task) if action == "report" else task
    statuses = {"complete": "completed", "pause": "paused", "cancel": "cancelled"}
    if action not in {"set", "update", "verify", "block", "clear", *statuses}:
        raise ValueError("unknown task action")
    values = {
        "acceptance_criteria": acceptance_criteria, "pending_items": pending_items,
        "completed_items": completed_items, "decisions": decisions,
        "modified_files": modified_files, "blockers": blockers,
    }
    updates = {key: _task_items(value) for key, value in values.items() if value is not None}
    with session_transaction(session_id, explicit_data_dir) as session:
        task = session["task"]
        if cwd is not None:
            session["cwd"] = redact_text(cwd)
        now = time.time()
        if action == "clear":
            session["task"] = new_task()
            return session["task"]
        if action == "set":
            if not goal or not goal.strip():
                raise ValueError("setting a task requires a goal")
            task = session["task"] = new_task()
            task.update(task_id=uuid4().hex, created_at=now, status="active")
        elif task["status"] == "idle":
            raise ValueError("no task has been set")
        if action in {"set", "update"}:
            if goal is not None:
                task["goal"] = short_text(goal, 3000)
            task.update(updates)
            done = set(task["completed_items"])
            task["pending_items"] = [item for item in task["pending_items"] if item not in done]
            if "modified_files" in updates:
                task["modified_files"] = task["modified_files"][-100:]
        elif action == "verify":
            if passed is not None and type(passed) is not bool:
                raise ValueError("passed must be boolean")
            bindings = None
            if criterion_ids is not None:
                bindings = _task_items(criterion_ids)
                known = {key for key, _ in _criterion_specs(task)}
                if not bindings or any(key not in known for key in bindings):
                    raise ValueError("Unknown acceptance criterion; use task report to find its ID")
                if passed is None:
                    raise ValueError("A criterion-bound check needs an explicit --passed true or false")
                if not isinstance(summary, str) or not summary.strip():
                    raise ValueError("A criterion-bound check needs a --summary describing the evidence")
            default_summary = {True: "Passed", False: "Failed", None: "Outcome not recorded"}[passed]
            record_verification(session, passed, summary or default_summary,
                                kind="manual", criterion_ids=bindings)
        elif action == "block":
            reasons = updates.get("blockers") or _task_items(summary or "")
            if not reasons:
                raise ValueError("blocking a task requires a blocker")
            task["blockers"] = list(dict.fromkeys(task["blockers"] + reasons))
        else:
            task["status"] = statuses[action]
        task["updated_at"] = now
        return task
