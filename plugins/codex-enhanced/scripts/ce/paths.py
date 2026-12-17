"""Path resolution and safety helpers for Codex Enhanced."""
from __future__ import annotations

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
    """Resolve the writable data directory for CE state, runs, and config."""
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
    """Resolve shared runtime data dir for both installed plugins and CLI."""
    if explicit or any(
        os.environ.get(k, "").strip()
        for k in ("CODEX_ENHANCED_DATA", "PLUGIN_DATA", "CLAUDE_PLUGIN_DATA")
    ):
        return data_dir(explicit)
    plugins = codex_home(explicit_codex_home) / "plugins"
    if (plugins / "cache" / MARKETPLACE_NAME / PLUGIN_NAME).is_dir():
        return data_dir(plugins / "data" / f"{PLUGIN_NAME}-{MARKETPLACE_NAME}")
    return data_dir()


def runs_dir(explicit_data_dir: str | Path | None = None) -> Path:
    return resolve_runtime_data_dir(explicit_data_dir) / "runs"


def defaults_file() -> Path:
    return plugin_root() / "config" / "defaults.json"


def config_file(explicit_data_dir: str | Path | None = None) -> Path:
    override = os.environ.get("CODEX_ENHANCED_CONFIG", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return resolve_runtime_data_dir(explicit_data_dir) / "config.json"


def antigravity_data_roots() -> list[Path]:
    """Return candidate Antigravity data directories (~/.gemini/antigravity, CLI, IDE)."""
    candidates: list[Path] = []
    for env_key in ("ANTIGRAVITY_APP_DATA_DIR", "ANTIGRAVITY_CLI_DATA_DIR"):
        raw = os.environ.get(env_key, "").strip()
        if raw:
            candidates.append(Path(raw).expanduser().resolve())
    gemini = Path.home() / ".gemini"
    for name in ("antigravity", "antigravity-cli", "antigravity-ide"):
        candidates.append((gemini / name).expanduser().resolve())
    unique: list[Path] = []
    seen: set[str] = set()
    for p in candidates:
        key = str(p).lower() if os.name == "nt" else str(p)
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


def antigravity_config_dir() -> Path:
    override = os.environ.get("ANTIGRAVITY_CONFIG_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".gemini" / "config").expanduser().resolve()
