"""Environment diagnostics for Codex Enhanced (CE)."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .config import load_config
from .paths import codex_home, plugin_root, resolve_runtime_data_dir, sessions_dir

CE_HOOK_MARKER = "ce_hook.py"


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


def _check_skills(root: Path) -> dict[str, Any]:
    skills_dir = root / "skills"
    if not skills_dir.is_dir():
        return {"name": "skills", "status": "WARN", "detail": "no skills directory"}
    found = [p.parent.name for p in skills_dir.glob("*/SKILL.md")]
    if not found:
        return {"name": "skills", "status": "WARN", "detail": "no SKILL.md files found"}
    return {"name": "skills", "status": "PASS", "detail": ", ".join(sorted(found))}


def _count_ce_hooks(hooks_path: Path) -> int:
    if not hooks_path.is_file():
        return 0
    try:
        data = json.loads(hooks_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    count = 0
    for groups in (data.get("hooks") or {}).values():
        if not isinstance(groups, list):
            continue
        for grp in groups:
            for h in (grp.get("hooks") or []):
                cmd = f"{h.get('command', '')} {h.get('commandWindows', '')}"
                if CE_HOOK_MARKER in cmd:
                    count += 1
    return count


def run_doctor(explicit_codex_home: str | Path | None = None, explicit_data_dir: str | Path | None = None) -> dict[str, Any]:
    """Run non-destructive environment and installation diagnostics."""
    root = plugin_root()
    c_home = codex_home(explicit_codex_home)
    d_dir = resolve_runtime_data_dir(explicit_data_dir)
    checks: list[dict[str, Any]] = [
        _check_manifest(root),
        _check_hooks_file(root),
        _check_skills(root),
    ]

    # Config & writable data dir
    cfg, cfg_warns, cfg_path = load_config(d_dir)
    if cfg_warns:
        checks.append({"name": "config", "status": "WARN", "detail": "; ".join(cfg_warns)})
    else:
        checks.append({"name": "config", "status": "PASS", "detail": f"preset={cfg['preset']} ({cfg_path})"})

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
                    "detail": ph_line + ("" if plugin_hooks_supported else " (use --register-user-hooks bridge)"),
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
        "status": "PASS" if plugin_enabled else "INFO",
        "detail": "enabled in config.toml" if plugin_enabled else f"not yet enabled in {cfg_toml_path}",
    })

    user_hooks_path = c_home / "hooks.json"
    ce_user_hooks = _count_ce_hooks(user_hooks_path)
    if ce_user_hooks > 0:
        trusted_count = len(re.findall(r"\[hooks\.state\.'[^']*hooks\.json:", toml_text))
        checks.append({
            "name": "user_hooks_bridge",
            "status": "PASS",
            "detail": f"{ce_user_hooks} CE hook handler(s) in {user_hooks_path} (trusted entries in config.toml: {trusted_count})",
        })
    else:
        checks.append({
            "name": "user_hooks_bridge",
            "status": "INFO",
            "detail": f"no CE hooks registered in {user_hooks_path}",
        })

    # Check potential overlaps
    agents_md = c_home / "AGENTS.md"
    if agents_md.is_file():
        checks.append({"name": "global_agents_md", "status": "INFO", "detail": f"present ({agents_md}); CE avoids repeating overlapping style rules"})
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
    return {"ok": ok, "plugin_root": str(root), "codex_home": str(c_home), "data_dir": str(d_dir), "checks": checks}
