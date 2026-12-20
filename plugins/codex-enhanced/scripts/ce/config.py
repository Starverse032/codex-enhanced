"""Configuration loading and validation for Codex Enhanced."""
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from .paths import config_file, defaults_file

VALID_BACKENDS = ("auto", "desktop", "cli")
VALID_EFFORTS = ("", "low", "medium", "high", "xhigh", "max")
VALID_MODES = ("", "default", "accept-edits", "auto", "plan")
VALID_LOG_LEVELS = ("debug", "info", "warning", "error")


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_defaults() -> dict[str, Any]:
    return json.loads(defaults_file().read_text(encoding="utf-8"))


def validate_config(cfg: Any) -> tuple[dict[str, Any], list[str]]:
    base = load_defaults()
    warnings: list[str] = []
    if not isinstance(cfg, dict):
        return base, ["config root must be a JSON object; fell back to defaults"]

    merged = copy.deepcopy(base)
    ag_in = cfg.get("antigravity")
    if isinstance(ag_in, dict):
        for key, item in ag_in.items():
            if key not in merged["antigravity"]:
                warnings.append(f"unknown config key antigravity.{key}; ignored")
                continue
            if key == "backend":
                if item not in VALID_BACKENDS:
                    warnings.append(f"invalid antigravity.backend {item!r}; kept {merged['antigravity']['backend']!r}")
                    continue
            elif key == "effort":
                if item not in VALID_EFFORTS:
                    warnings.append(f"invalid antigravity.effort {item!r}; kept {merged['antigravity']['effort']!r}")
                    continue
            elif key == "mode":
                if item not in VALID_MODES:
                    warnings.append(f"invalid antigravity.mode {item!r}; kept {merged['antigravity']['mode']!r}")
                    continue
            elif key == "sandbox":
                if type(item) is not bool:
                    warnings.append("antigravity.sandbox must be boolean")
                    continue
            elif key == "maxParallelRuns":
                if type(item) is not int or not (1 <= item <= 20):
                    warnings.append("antigravity.maxParallelRuns must be 1..20")
                    continue
            elif key == "defaultTimeoutSeconds":
                if type(item) is not int or not (1 <= item <= 3600):
                    warnings.append("antigravity.defaultTimeoutSeconds must be 1..3600")
                    continue
            elif not isinstance(item, str):
                warnings.append(f"antigravity.{key} must be string")
                continue
            merged["antigravity"][key] = item
    elif ag_in is not None:
        warnings.append("config.antigravity must be an object; ignored")

    auto_in = cfg.get("autoCompact")
    if isinstance(auto_in, dict):
        for key, item in auto_in.items():
            if key not in merged["autoCompact"]:
                warnings.append(f"unknown config key autoCompact.{key}; ignored")
                continue
            if key == "enabled":
                if type(item) is not bool:
                    warnings.append("autoCompact.enabled must be boolean")
                    continue
            elif key == "thresholdPercent":
                if type(item) is not int or not (50 <= item <= 95):
                    warnings.append("autoCompact.thresholdPercent must be 50..95")
                    continue
            elif key == "cooldownSeconds":
                if type(item) is not int or not (10 <= item <= 3600):
                    warnings.append("autoCompact.cooldownSeconds must be 10..3600")
                    continue
            elif key == "pollIntervalSeconds":
                if type(item) is not int or not (2 <= item <= 60):
                    warnings.append("autoCompact.pollIntervalSeconds must be 2..60")
                    continue
            merged["autoCompact"][key] = item
    elif auto_in is not None:
        warnings.append("config.autoCompact must be an object; ignored")

    log_in = cfg.get("logging")
    if isinstance(log_in, dict):
        for key, item in log_in.items():
            if key not in merged["logging"]:
                warnings.append(f"unknown config key logging.{key}; ignored")
                continue
            if key == "level" and item not in VALID_LOG_LEVELS:
                warnings.append("invalid logging.level")
                continue
            if key == "redactSensitive" and type(item) is not bool:
                warnings.append("logging.redactSensitive must be boolean")
                continue
            merged["logging"][key] = item
    elif log_in is not None:
        warnings.append("config.logging must be an object; ignored")

    return merged, warnings


def load_config(explicit_data_dir: str | Path | None = None) -> tuple[dict[str, Any], list[str], Path]:
    path = config_file(explicit_data_dir)
    if not path.is_file():
        cfg, warnings = validate_config({})
        return cfg, warnings, path
    try:
        user_cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        cfg, _ = validate_config({})
        return cfg, [f"failed to read {path}: {exc}; fell back to defaults"], path
    cfg, warnings = validate_config(user_cfg)
    return cfg, warnings, path


def save_config(cfg: dict[str, Any], explicit_data_dir: str | Path | None = None) -> Path:
    clean, warnings = validate_config(cfg)
    if warnings:
        raise ValueError("; ".join(warnings))
    path = config_file(explicit_data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=".config-", suffix=".tmp", delete=False
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(json.dumps(clean, indent=2, ensure_ascii=False) + "\n")
        os.replace(tmp_path, path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
    return path


def save_auto_compact_config(
    *,
    enabled: bool | None = None,
    threshold_percent: int | None = None,
    explicit_data_dir: str | Path | None = None,
) -> dict[str, Any]:
    path = config_file(explicit_data_dir)
    current: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                current = loaded
        except (OSError, ValueError):
            current = {}
    merged, _ = validate_config(current)
    if enabled is not None:
        if type(enabled) is not bool:
            raise ValueError("enabled must be boolean")
        merged["autoCompact"]["enabled"] = enabled
    if threshold_percent is not None:
        if type(threshold_percent) is not int or not (50 <= threshold_percent <= 95):
            raise ValueError("threshold_percent must be an integer between 50 and 95")
        merged["autoCompact"]["thresholdPercent"] = threshold_percent
    saved_path = save_config(merged, explicit_data_dir=explicit_data_dir)
    return {
        "status": "ok",
        "autoCompact": merged["autoCompact"],
        "config_path": str(saved_path),
    }


_SENSITIVE_KEY = re.compile(r"(?:token|secret|password|credential|auth(?:orization)?|api[-_]?key|cookie)", re.I)
_SENSITIVE_TEXT = (
    re.compile(r"\b(?:sk-(?:proj-|svcacct-)?[a-z0-9_-]{8,}|gh[pousr]_[a-z0-9_]{8,}|github_pat_[a-z0-9_]{8,}|AIza[a-z0-9_-]{12,}|AKIA[A-Z0-9]{16}|eyJ[a-z0-9_-]+\.[a-z0-9_-]+\.[a-z0-9_-]+)\b", re.I),
    re.compile(r"\bBearer\s+[^\s,;]+", re.I),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r'\b(?:authorization|token|secret|password|credential|api[-_ ]?key|cookie)\s*[:=]\s*(?:"[^"]*"|\'[^\']*\'|[^\s,;]+)', re.I),
    re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+@"),
)


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if _SENSITIVE_KEY.search(key) else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str):
        out = value
        for pat in _SENSITIVE_TEXT:
            out = pat.sub("[REDACTED]", out)
        return out
    return value
