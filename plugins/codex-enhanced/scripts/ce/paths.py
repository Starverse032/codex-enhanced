"""Path resolution and safety helpers for Codex Enhanced."""
from __future__ import annotations

import hashlib
import ntpath
import os
from pathlib import Path

from . import MARKETPLACE_NAME, PLUGIN_NAME


def plugin_root() -> Path:
    """Return the installed or source plugin root directory."""
    for env_key in ("PLUGIN_ROOT", "CLAUDE_PLUGIN_ROOT"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return Path(val).expanduser().resolve()
    return Path(__file__).resolve().parents[2]


def repo_root() -> Path:
    """Return the repository root when running from a source checkout."""
    return plugin_root().parents[1]


def data_dir(explicit: str | Path | None = None) -> Path:
    """Resolve the writable data directory for CE state, config, and metrics."""
    if explicit:
        return Path(explicit).expanduser().resolve()
    for env_key in ("CODEX_ENHANCED_DATA", "PLUGIN_DATA", "CLAUDE_PLUGIN_DATA"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return Path(val).expanduser().resolve()
    return (Path.home() / ".codex-enhanced").resolve()


def codex_home(explicit: str | Path | None = None) -> Path:
    """Resolve CODEX_HOME (or ~/.codex) without modifying it."""
    if explicit:
        return Path(explicit).expanduser().resolve()
    val = os.environ.get("CODEX_HOME", "").strip()
    if val:
        return Path(val).expanduser().resolve()
    return (Path.home() / ".codex").resolve()


def resolve_runtime_data_dir(
    explicit: str | Path | None = None, *, explicit_codex_home: str | Path | None = None,
) -> Path:
    """Resolve shared runtime data dir for both installed hooks and CLI."""
    if explicit or any(
        os.environ.get(k, "").strip()
        for k in ("CODEX_ENHANCED_DATA", "PLUGIN_DATA", "CLAUDE_PLUGIN_DATA")
    ):
        return data_dir(explicit)
    plugins = codex_home(explicit_codex_home) / "plugins"
    if (plugins / "cache" / MARKETPLACE_NAME / PLUGIN_NAME).is_dir():
        return data_dir(plugins / "data" / f"{PLUGIN_NAME}-{MARKETPLACE_NAME}")
    return data_dir()


def defaults_file() -> Path:
    return plugin_root() / "config" / "defaults.json"


def config_file(explicit_data_dir: str | Path | None = None) -> Path:
    override = os.environ.get("CODEX_ENHANCED_CONFIG", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return resolve_runtime_data_dir(explicit_data_dir) / "config.json"


def sessions_dir(explicit_data_dir: str | Path | None = None) -> Path:
    return data_dir(explicit_data_dir) / "sessions"


def validate_session_id(session_id: str) -> str:
    """Validate and sanitize a session identifier."""
    if not isinstance(session_id, str):
        raise ValueError("session_id must be a string")
    cleaned = session_id.strip()
    if not cleaned or len(cleaned) > 256 or not session_id.isprintable():
        raise ValueError("session_id must be a nonempty printable string <= 256 chars")
    if cleaned in {".", ".."} or "/" in cleaned or "\\" in cleaned or ntpath.splitdrive(cleaned)[0]:
        raise ValueError("session_id must not be a path")
    return cleaned


def session_file(session_id: str, explicit_data_dir: str | Path | None = None) -> Path:
    """Return a safe, traversal-proof session JSON path."""
    sid = validate_session_id(session_id)
    digest = hashlib.sha256(sid.encode("utf-8")).hexdigest()
    root = sessions_dir(explicit_data_dir).resolve()
    target = (root / f"{digest}.json").resolve()
    if target.parent == root:
        return target
    # Windows may retain an extended-path prefix while another writer replaces the file.
    try:
        if target.parent.samefile(root):
            return target
    except OSError:
        pass
    raise ValueError("unsafe session path resolution")


def is_within(child: Path, parent: Path) -> bool:
    """Return True if child resolves strictly inside parent."""
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False
