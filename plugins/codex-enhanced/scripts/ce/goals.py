"""Native Codex goal commands and optional read-only goal status lookup."""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing

from .paths import codex_home, validate_session_id

_GOAL_COMMAND = re.compile(r"^/goal(?:\s+(\S+))?(?=\s|$)", re.IGNORECASE)
_INACTIVE_STATUSES = {"paused", "complete", "blocked", "usage_limited", "budget_limited"}


def apply_goal_prompt(session: dict, prompt: str) -> bool:
    """Update native goal ownership and report whether a goal command was found."""
    if not isinstance(prompt, str):
        return False
    match = _GOAL_COMMAND.match(prompt.lstrip())
    if match is None:
        return False
    command = (match.group(1) or "").casefold()
    session["native_goal_active"] = command not in {"pause", "clear"}
    return True


def probe_native_goal(thread_id: str) -> bool | None:
    """Read a known goal status without creating or updating the Codex database."""
    try:
        thread_id = validate_session_id(thread_id)
        uri = (codex_home() / "goals_1.sqlite").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.1)) as db:
            row = db.execute(
                "SELECT status FROM thread_goals WHERE thread_id = ? LIMIT 1",
                (thread_id,),
            ).fetchone()
        status = row[0] if row else None
        if status == "active":
            return True
        if status in _INACTIVE_STATUSES:
            return False
    except (OSError, RuntimeError, sqlite3.Error, ValueError):
        pass
    return None
