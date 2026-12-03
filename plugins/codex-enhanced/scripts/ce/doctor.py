"""Environment diagnostics for Codex Enhanced (CE)."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import MARKETPLACE_NAME, PLUGIN_NAME, __version__
from .config import intervention_mode, load_config
from .paths import codex_home, plugin_root, resolve_runtime_data_dir, sessions_dir
from .skill_layout import inspect_cached_skills

CE_HOOK_MARKER = "ce_hook.py"
_CACHE_HOOK_VERSION = re.compile(
    rf"plugins[/\\]cache[/\\]{re.escape(MARKETPLACE_NAME)}[/\\]"
    rf"{re.escape(PLUGIN_NAME)}[/\\]([0-9A-Za-z.+-]+)[/\\]scripts[/\\]ce_hook\.py",
    re.IGNORECASE,
)
_CE_HOOK_COMMAND = re.compile(rf"(?<![\w.-]){re.escape(CE_HOOK_MARKER)}(?![\w.-])", re.IGNORECASE)


def find_codex_binary() -> Path | None:
    """Locate local codex binary without modifying system state."""
    env_bin = os.environ.get("CODEX_CLI_PATH", "").strip()
    if env_bin:
        p = Path(env_bin)
        if p.is_file():
            return p
    which = shutil.which("codex")
    if which:
        p = Path(which).resolve()
        if p.is_file():
            return p
    if os.name == "nt":
        shell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if shell.is_file():
            try:
                ps = subprocess.run(
                    [
                        str(shell),
                        "-NoProfile",
                        "-NonInteractive",
                        "-Command",
                        "(Get-AppxPackage -Name OpenAI.Codex | Sort-Object Version -Descending | Select-Object -First 1).InstallLocation",
                    ],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if ps.returncode == 0:
                    loc = ps.stdout.strip()
                    if loc:
                        exe = Path(loc) / "app" / "resources" / "codex.exe"
                        if exe.is_file():
                            return exe
            except (OSError, subprocess.TimeoutExpired):
                pass
        win_apps = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "WindowsApps"
        if win_apps.is_dir():
            try:
                candidates = sorted(win_apps.glob("OpenAI.Codex_*/app/resources/codex.exe"), reverse=True)
                for c in candidates:
                    if c.is_file():
                        return c
            except OSError:
                pass
        local_bin = Path.home() / "AppData/Local/OpenAI/Codex/bin/codex.exe"
        if local_bin.is_file():
            return local_bin
    else:
        for candidate in ("/usr/local/bin/codex", "/opt/homebrew/bin/codex"):
            p = Path(candidate)
            if p.is_file():
                return p
    return None


def _run_codex_probe(codex_bin: Path, args: list[str], home: Path) -> tuple[int, str, str]:
    env = os.environ.copy()
    env["CODEX_HOME"] = str(home)
    try:
        proc = subprocess.run(
            [str(codex_bin), *args],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)


def _check_manifest(root: Path) -> dict[str, Any]:
    manifest_path = root / "plugin.json"
    if not manifest_path.is_file():
        return {"name": "manifest", "status": "FAIL", "detail": f"missing {manifest_path}"}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"name": "manifest", "status": "FAIL", "detail": f"invalid JSON: {exc}"}
    required = ("name", "version", "description")
    missing = [k for k in required if not data.get(k)]
    if missing:
        return {"name": "manifest", "status": "FAIL", "detail": f"missing fields: {', '.join(missing)}"}
    return {"name": "manifest", "status": "PASS", "detail": f"{data['name']} v{data['version']}"}


def _check_hooks_file(root: Path) -> dict[str, Any]:
    hooks_path = root / "hooks" / "hooks.json"
    if not hooks_path.is_file():
        return {"name": "plugin_hooks_file", "status": "FAIL", "detail": f"missing {hooks_path}"}
    try:
        data = json.loads(hooks_path.read_text(encoding="utf-8"))
        hooks = data.get("hooks", {})
        if not isinstance(hooks, dict) or not hooks:
            return {"name": "plugin_hooks_file", "status": "FAIL", "detail": "hooks object empty"}
        for ev in ("Interrupt", "SessionEnd"):
            for group in hooks.get(ev, []):
                for handler in group.get("hooks", []):
                    t = handler.get("timeout", 600)
                    if t > 3:
                        return {"name": "plugin_hooks_file", "status": "WARN", "detail": f"{ev} timeout {t}s > 3s max"}
        return {"name": "plugin_hooks_file", "status": "PASS", "detail": f"{len(hooks)} events configured"}
    except (OSError, ValueError) as exc:
        return {"name": "plugin_hooks_file", "status": "FAIL", "detail": str(exc)}


def _check_skills(root: Path, c_home: Path) -> dict[str, Any]:
    cache = inspect_cached_skills(c_home)
    try:
        data = json.loads((root / "plugin.json").read_text(encoding="utf-8"))
        ext = data.get("extensions", {}).get("com.openai", {})
        bundled = (root / "skills").exists() or (root / "skills").is_symlink() or bool(ext.get("onboardingSkill"))
    except (OSError, AttributeError, ValueError):
        bundled = True
    current_prefix = f"plugins/cache/{MARKETPLACE_NAME}/{PLUGIN_NAME}/{__version__}/"
    current_stock = any(path.startswith(current_prefix) for path in cache["stock"])
    if bundled or current_stock or cache["retained"]:
        return {
            "name": "skills", "status": "WARN",
            "detail": "Review possible legacy CE skill discovery; absence of automatic CE skill metadata was not verified.",
            "evidence": {"bundled_or_unverified": bundled, **cache},
            "next_action": "Review retained copies with upgrade --dry-run; the CE audit never deletes cached skills.",
        }
    if cache["stock"]:
        return {
            "name": "skills", "status": "INFO",
            "detail": ("This CE bundle registers no skills. Stock older cache entries were observed "
                       "but their presence does not show that Codex loads them."),
            "evidence": cache,
        }
    return {
        "name": "skills", "status": "PASS",
        "detail": ("No auto-discovered skills in this CE bundle, and no legacy skill files detected "
                   "in its managed cache. Manual workflows are not registered."),
    }


def _project_root(explicit_project: str | Path | None) -> Path:
    if explicit_project is not None:
        return Path(explicit_project).expanduser().resolve()
    cwd = Path.cwd()
    return next((p for p in (cwd, *cwd.parents) if (p / ".git").exists()), cwd)


def _check_hook_bridge(hooks_path: Path, scope: str) -> dict[str, Any]:
    """Inspect a local configuration file, without running its commands."""
    evidence: dict[str, Any] = {"path": str(hooks_path)}
    check: dict[str, Any] = {
        "name": f"{scope}_hooks_bridge", "scope": scope, "evidence": evidence,
    }
    cached_versions: set[str] = set()
    try:
        document = json.loads(hooks_path.read_text(encoding="utf-8"))
        if not isinstance(document, dict) or not isinstance(document.get("hooks", {}), dict):
            raise ValueError("expected a hooks object")
        count = 0
        events: list[str] = []
        for event, groups in document.get("hooks", {}).items():
            if not isinstance(groups, list):
                raise ValueError("expected hook groups")
            event_count = 0
            for group in groups:
                if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                    raise ValueError("expected hook handlers")
                for handler in group["hooks"]:
                    if not isinstance(handler, dict):
                        raise ValueError("invalid hook handler")
                    commands = (handler.get("command"), handler.get("commandWindows"))
                    for command in commands:
                        if isinstance(command, str):
                            cached_versions.update(_CACHE_HOOK_VERSION.findall(command))
                    if any(isinstance(command, str) and _CE_HOOK_COMMAND.search(command)
                           for command in commands):
                        event_count += 1
            if event_count:
                events.append(event)
                count += event_count
    except FileNotFoundError:
        count, events = 0, []
    except (OSError, ValueError, RecursionError):
        return {
            **check, "status": "WARN",
            "detail": f"CE hook registration not verified: cannot read valid hook configuration at {hooks_path}",
            "next_action": "Check that this hooks.json is readable and uses Codex's hook configuration format.",
        }

    evidence.update({"handlers": count, "events": sorted(events), "cached_versions": sorted(cached_versions)})
    if count:
        return {
            **check, "status": "PASS",
            "detail": f"{count} configured handler(s) referencing {CE_HOOK_MARKER} in {hooks_path} (configuration only)",
        }
    return {**check, "status": "INFO", "detail": f"no CE hook handlers found in {hooks_path}"}


def run_doctor(
    explicit_codex_home: str | Path | None = None,
    explicit_data_dir: str | Path | None = None,
    *,
    explicit_project: str | Path | None = None,
) -> dict[str, Any]:
    """Run non-destructive environment and installation diagnostics."""
    root = plugin_root()
    c_home = codex_home(explicit_codex_home)
    d_dir = resolve_runtime_data_dir(explicit_data_dir, explicit_codex_home=c_home)
    checks: list[dict[str, Any]] = [
        _check_manifest(root),
        _check_hooks_file(root),
        _check_skills(root, c_home),
    ]

    # Config & writable data dir
    cfg, cfg_warns, cfg_path = load_config(d_dir)
    mode = intervention_mode(cfg)
    checks.append({
        "name": "mode", "status": "INFO",
        "detail": (
            "Observer: this CE runtime records facts; no CE hook context, denial, or continuation."
            if mode == "observer" else
            "Legacy intervention explicitly enabled; selected CE context, denials, and continuations can affect the model."
        ),
        "evidence": {"mode": mode, "model_intervention": mode == "legacy"},
        "next_action": "Check and re-register any bridges left by an older installation; this check does not certify their runtime.",
    })
    if cfg_warns:
        checks.append({"name": "config", "status": "WARN", "detail": "; ".join(cfg_warns)})
    else:
        checks.append({"name": "config", "status": "PASS", "detail": f"mode={mode}; preset={cfg['preset']} ({cfg_path})"})

    try:
        d_dir.mkdir(parents=True, exist_ok=True)
        probe_file = d_dir / ".write_probe"
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink(missing_ok=True)
        checks.append({"name": "data_dir", "status": "PASS", "detail": str(d_dir)})
    except OSError as exc:
        checks.append({"name": "data_dir", "status": "FAIL", "detail": f"not writable: {exc}"})

    # Codex CLI & feature flags
    codex_bin = find_codex_binary()
    plugin_hooks_supported: bool | None = None
    if codex_bin is None:
        checks.append({"name": "codex_cli", "status": "WARN", "detail": "codex binary not found"})
    else:
        rc, ver_out, ver_err = _run_codex_probe(codex_bin, ["--version"], c_home)
        if rc == 0:
            checks.append({"name": "codex_cli", "status": "PASS", "detail": f"{ver_out} ({codex_bin})"})
        else:
            checks.append({"name": "codex_cli", "status": "WARN", "detail": ver_err or "probe failed"})

        rc_f, feat_out, _ = _run_codex_probe(codex_bin, ["features", "list"], c_home)
        if rc_f == 0:
            hooks_line = next((ln for ln in feat_out.splitlines() if re.match(r"^hooks\s", ln)), "")
            ph_line = next((ln for ln in feat_out.splitlines() if re.match(r"^plugin_hooks\s", ln)), "")
            if "false" in hooks_line:
                checks.append({"name": "codex_hooks_feature", "status": "FAIL", "detail": hooks_line})
            elif hooks_line:
                checks.append({"name": "codex_hooks_feature", "status": "PASS", "detail": hooks_line})
            if ph_line:
                plugin_hooks_supported = "true" in ph_line.split()[-1].lower()
                checks.append({
                    "name": "codex_plugin_hooks_feature",
                    "status": "PASS" if plugin_hooks_supported else "INFO",
                    "detail": ph_line + ("" if plugin_hooks_supported else " (bundled hooks not reported enabled)"),
                })

    # Check CODEX_HOME config.toml & hooks.json
    cfg_toml_path = c_home / "config.toml"
    toml_text = ""
    if cfg_toml_path.is_file():
        try:
            toml_text = cfg_toml_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            toml_text = ""

    plugin_enabled = bool(re.search(r'\[plugins\."codex-enhanced@[^"]+"\]\s*enabled\s*=\s*true', toml_text))
    checks.append({
        "name": "codex_plugin_registration",
        "scope": "plugin",
        "status": "PASS" if plugin_enabled else "INFO",
        "detail": "enabled in config.toml (configuration only)" if plugin_enabled
                  else f"no enabled CE entry verified in {cfg_toml_path}",
        "evidence": {"path": str(cfg_toml_path), "enabled_entry_found": plugin_enabled},
    })

    user_hooks_path = c_home / "hooks.json"
    project_hooks_path = _project_root(explicit_project) / ".codex" / "hooks.json"
    user_bridge = _check_hook_bridge(user_hooks_path, "user")
    if project_hooks_path.parent.resolve() == c_home:
        project_bridge: dict[str, Any] = {
            "name": "project_hooks_bridge", "scope": "project", "status": "INFO",
            "detail": "same configuration path as the user bridge; not counted again",
            "evidence": {"path": str(project_hooks_path)},
        }
    else:
        project_bridge = _check_hook_bridge(project_hooks_path, "project")
    checks.extend((user_bridge, project_bridge))
    old_targets = {
        check["scope"]: sorted(set(check["evidence"].get("cached_versions", [])) - {__version__})
        for check in (user_bridge, project_bridge)
    }
    old_targets = {scope: versions for scope, versions in old_targets.items() if versions}
    if old_targets:
        checks.append({
            "name": "older_hook_bridges", "status": "WARN",
            "detail": "Some configured bridges name a different CE cache version; silence/runtime is not verified for these handlers.",
            "evidence": {"versions_by_scope": old_targets},
            "next_action": "Re-register each listed bridge for this version, then review and trust it in Codex; check other projects separately.",
        })

    configured_scopes = [bridge["scope"] for bridge in (user_bridge, project_bridge) if bridge["status"] == "PASS"]
    if plugin_enabled:
        configured_scopes.append("plugin")
    checks.append({
        "name": "hook_trust", "status": "UNKNOWN",
        "detail": "Hook approval for CE was not verified. Registration and unrelated approvals do not establish trust.",
        "evidence": {"configured_scopes": configured_scopes},
        "next_action": (
            "Review the CE handlers for the intended scope in Codex /hooks or Desktop Settings > Hooks."
            if configured_scopes else
            "If you want CE hooks, configure the intended user or project scope, then review them in Codex."
        ),
    })
    checks.append({
        "name": "hook_runtime", "status": "UNKNOWN",
        "detail": "No scope-specific execution was observed by this check. This does not imply a hook failed.",
        "evidence": {"configured_scopes": configured_scopes},
        "next_action": "After reviewing trust, check for CE hook activity in a normal session for that scope.",
    })

    # Check potential overlaps
    agents_md = c_home / "AGENTS.md"
    if agents_md.is_file():
        checks.append({"name": "global_agents_md", "status": "INFO", "detail": f"present ({agents_md}); Observer does not inject style rules; legacy can avoid duplicates"})
    goals_db = c_home / "goals_1.sqlite"
    if goals_db.is_file():
        checks.append({"name": "native_goals_db", "status": "INFO", "detail": f"present ({goals_db}); CE Completion Gate yields to active /goal"})

    # Check recent hook errors & session anomalies
    err_log = d_dir / "errors.log"
    if err_log.is_file():
        lines = [ln for ln in err_log.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        if lines:
            checks.append({"name": "hook_errors", "status": "WARN", "detail": f"{len(lines)} logged error(s); latest: {lines[-1][:140]}"})
    else:
        checks.append({"name": "hook_errors", "status": "PASS", "detail": "0 logged errors"})

    s_dir = sessions_dir(d_dir)
    session_count = len(list(s_dir.glob("*.json"))) if s_dir.is_dir() else 0
    checks.append({"name": "sessions", "status": "INFO", "detail": f"{session_count} tracked session file(s)"})

    ok = all(c["status"] != "FAIL" for c in checks)
    return {"ok": ok, "mode": mode, "plugin_root": str(root), "codex_home": str(c_home),
            "data_dir": str(d_dir), "checks": checks}
