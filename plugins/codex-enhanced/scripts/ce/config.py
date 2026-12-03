"""Configuration loading, preset resolution, and strict validation."""
from __future__ import annotations

import copy
import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any

from .paths import config_file, defaults_file

VALID_PRESETS = ("light", "balanced", "persistent")

LIMIT_BOUNDS: dict[str, tuple[int | float, int | float]] = {
    "maxContinuations": (0, 20),
    "delegatedMaxContinuations": (0, 5),
    "delegatedExecMaxContinuations": (0, 5),
    "maxConsecutiveFailures": (1, 10),
    "maxTaskMinutes": (1, 480),
    "maxIdenticalFailedRetries": (1, 10),
    "maxRedundantReads": (2, 15),
    "maxPollingLoops": (2, 20),
    "retentionDays": (1, 365),
    "maxContextChars": (200, 8000),
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_defaults() -> dict[str, Any]:
    path = defaults_file()
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw.pop("presets", None)
    return raw


def _load_raw_defaults() -> dict[str, Any]:
    return json.loads(defaults_file().read_text(encoding="utf-8"))


def validate_config(cfg: Any) -> tuple[dict[str, Any], list[str]]:
    """Validate config against schema and bounds; return (sanitized_cfg, warnings)."""
    raw_defaults = _load_raw_defaults()
    presets = raw_defaults.get("presets", {})
    base = {k: v for k, v in raw_defaults.items() if k != "presets"}
    warnings: list[str] = []

    if not isinstance(cfg, dict):
        return base, ["config root must be a JSON object; fell back to defaults"]

    preset_name = cfg.get("preset", base["preset"])
    if not isinstance(preset_name, str) or preset_name not in VALID_PRESETS:
        warnings.append(f"invalid preset {preset_name!r}; using {base['preset']!r}")
        preset_name = base["preset"]

    merged = _deep_merge(base, presets.get(preset_name, {}))
    merged["preset"] = preset_name

    # Apply explicit overrides on top of preset
    for section in ("modules", "limits", "completion", "guard", "compatibility"):
        val = cfg.get(section)
        if val is None:
            continue
        if not isinstance(val, dict):
            warnings.append(f"config.{section} must be an object; ignored")
            continue
        for key, item in val.items():
            if key not in merged[section]:
                warnings.append(f"unknown config key {section}.{key}; ignored")
                continue
            expected = merged[section][key]
            if isinstance(expected, bool):
                if type(item) is not bool:
                    warnings.append(f"{section}.{key} must be boolean; kept {expected}")
                    continue
            elif section == "limits":
                lo, hi = LIMIT_BOUNDS[key]
                if type(item) not in (int, float) or isinstance(item, bool) or not (lo <= item <= hi):
                    warnings.append(f"limits.{key} out of bounds [{lo}, {hi}]; kept {expected}")
                    continue
                item = int(item)
            elif isinstance(expected, (int, float)):
                if (
                    type(item) not in (int, float)
                    or isinstance(item, bool)
                    or not math.isfinite(item)
                    or item < 0
                ):
                    warnings.append(f"{section}.{key} must be finite non-negative number; kept {expected}")
                    continue
                if key == "dedupWindowSeconds" and item > 60.0:
                    warnings.append(f"{section}.{key} out of bounds [0, 60]; kept {expected}")
                    continue
                item = float(item)
            merged[section][key] = item

    return merged, warnings


def intervention_mode(cfg: dict[str, Any]) -> str:
    """One explicit, typed switch; expanded old defaults never count as opt-in."""
    return "legacy" if cfg["modules"].get("modelIntervention") is True else "observer"


def hook_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Suppress action branches, not factual observations or user preferences."""
    if intervention_mode(cfg) == "legacy":
        return cfg
    modules = dict(cfg["modules"])
    for name in ("intentEngine", "dynamicContext", "executionGuard", "completionGate"):
        modules[name] = False
    return {**cfg, "modules": modules}


def load_config(explicit_data_dir: str | Path | None = None) -> tuple[dict[str, Any], list[str], Path]:
    """Load effective config from data_dir/config.json merged with defaults."""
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
    """Validate and atomically write user config."""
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
