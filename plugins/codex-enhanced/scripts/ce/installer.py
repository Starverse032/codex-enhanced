"""Safe, reversible installation and hook-bridge management for Codex Enhanced."""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from . import MARKETPLACE_NAME, PLUGIN_NAME
from .doctor import CE_HOOK_MARKER, find_codex_binary
from .paths import codex_home, plugin_root, repo_root
from .skill_layout import inspect_cached_skills

_UNSAFE_CMD_CHARS = re.compile(r'[%&|\^"<>\n\r\x00]')


def _is_ce_handler(handler: dict[str, Any]) -> bool:
    if not isinstance(handler, dict):
        return False
    cmd = f"{handler.get('command', '')} {handler.get('commandWindows', '')}"
    return CE_HOOK_MARKER in cmd


def _strip_ce_entries(doc: dict[str, Any]) -> dict[str, Any]:
    hooks = doc.get("hooks")
    if not isinstance(hooks, dict):
        return doc
    cleaned_events: dict[str, Any] = {}
    for event_name, groups in hooks.items():
        if not isinstance(groups, list):
            continue
        kept_groups = []
        for grp in groups:
            if not isinstance(grp, dict):
                continue
            handlers = grp.get("hooks")
            if not isinstance(handlers, list):
                kept_groups.append(grp)
                continue
            kept_handlers = [h for h in handlers if not _is_ce_handler(h)]
            if kept_handlers:
                new_grp = dict(grp)
                new_grp["hooks"] = kept_handlers
                kept_groups.append(new_grp)
        if kept_groups:
            cleaned_events[event_name] = kept_groups
    out = dict(doc)
    out["hooks"] = cleaned_events
    return out


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        st = path.lstat()
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    file_attrs = getattr(st, "st_file_attributes", 0)
    return bool(file_attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _reject_unsafe_links(target: Path, stop_at: Path | None = None) -> None:
    cur = target
    while True:
        if _is_reparse_or_symlink(cur):
            raise ValueError(f"refusing to write through symlink/reparse point: {cur}")
        if stop_at is not None and cur == stop_at:
            break
        if cur.parent == cur:
            break
        cur = cur.parent


def _resolve_python_executable() -> Path:
    exe = Path(sys.executable).resolve()
    if not exe.is_file():
        raise RuntimeError(f"Python executable not found: {exe}")
    return exe


def _format_windows_command(py_exe: Path, hook_script: Path, source_tag: str) -> str:
    py_str = str(py_exe)
    script_str = str(hook_script)
    for label, val in (("python", py_str), ("hook script", script_str), ("source", source_tag)):
        if _UNSAFE_CMD_CHARS.search(val):
            raise ValueError(f"unsafe characters in {label} path for Windows cmd.exe: {val!r}")
    if any(ch.isspace() for ch in py_str):
        py_ps = py_str.replace("'", "''")
        script_ps = script_str.replace("'", "''")
        return (
            "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass "
            f"-Command \"& '{py_ps}' -I -B '{script_ps}' --source {source_tag}\""
        )
    # Unquoted absolute Python path avoids cmd.exe /c outer-quote stripping and CWD hijacking.
    return f'{py_str} -I -B "{script_str}" --source {source_tag}'


def _format_posix_command(hook_script: Path, source_tag: str) -> str:
    script_posix = str(hook_script).replace("\\", "/")
    return f"python3 -I -B {shlex.quote(script_posix)} --source {shlex.quote(source_tag)}"


def _build_ce_hook_entries(hook_script: Path, source_tag: str) -> dict[str, Any]:
    template_path = plugin_root() / "hooks" / "hooks.json"
    raw = json.loads(template_path.read_text(encoding="utf-8"))
    py_exe = _resolve_python_executable()
    cmd_posix = _format_posix_command(hook_script, source_tag)
    cmd_win = _format_windows_command(py_exe, hook_script, source_tag)
    out: dict[str, Any] = {}
    for event_name, groups in raw.get("hooks", {}).items():
        new_groups = []
        for grp in groups:
            new_grp = dict(grp)
            new_handlers = []
            for h in grp.get("hooks", []):
                nh = dict(h)
                nh["command"] = cmd_posix
                nh["commandWindows"] = cmd_win
                new_handlers.append(nh)
            new_grp["hooks"] = new_handlers
            new_groups.append(new_grp)
        out[event_name] = new_groups
    return out


def _backup_file(path: Path) -> Path | None:
    if not path.is_file():
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(f"{path.name}.ce-backup-{stamp}.bak")
    shutil.copy2(path, backup)
    return backup


def _atomic_write_json(target: Path, data: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    _reject_unsafe_links(target, stop_at=target.parent.parent)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=target.parent, prefix=".hooks-", suffix=".tmp", delete=False
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        os.replace(tmp_path, target)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def merge_hooks_file(
    target_hooks_json: Path,
    hook_script: Path,
    source_tag: str = "user-hooks",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Safely merge CE hooks into target hooks.json without disturbing other hooks."""
    _reject_unsafe_links(target_hooks_json, stop_at=target_hooks_json.parent.parent)
    existing: dict[str, Any] = {"hooks": {}}
    if target_hooks_json.is_file():
        existing = json.loads(target_hooks_json.read_text(encoding="utf-8"))
        if not isinstance(existing, dict):
            existing = {"hooks": {}}
    cleaned = _strip_ce_entries(existing)
    merged_hooks = dict(cleaned.get("hooks") or {})
    ce_entries = _build_ce_hook_entries(hook_script, source_tag)
    for ev, groups in ce_entries.items():
        cur = list(merged_hooks.get(ev) or [])
        cur.extend(groups)
        merged_hooks[ev] = cur
    cleaned["hooks"] = merged_hooks

    backup = None
    if not dry_run:
        backup = _backup_file(target_hooks_json)
        _atomic_write_json(target_hooks_json, cleaned)
    return {
        "action": "register_hooks",
        "target": str(target_hooks_json),
        "hook_script": str(hook_script),
        "events": sorted(ce_entries.keys()),
        "backup": str(backup) if backup else None,
        "dry_run": dry_run,
    }


def unmerge_hooks_file(target_hooks_json: Path, dry_run: bool = False) -> dict[str, Any]:
    """Remove only CE hook entries from target hooks.json, preserving all others."""
    _reject_unsafe_links(target_hooks_json, stop_at=target_hooks_json.parent.parent)
    if not target_hooks_json.is_file():
        return {"action": "unregister_hooks", "target": str(target_hooks_json), "changed": False, "dry_run": dry_run}
    existing = json.loads(target_hooks_json.read_text(encoding="utf-8"))
    cleaned = _strip_ce_entries(existing)
    changed = cleaned != existing
    backup = None
    if changed and not dry_run:
        backup = _backup_file(target_hooks_json)
        _atomic_write_json(target_hooks_json, cleaned)
    return {
        "action": "unregister_hooks",
        "target": str(target_hooks_json),
        "changed": changed,
        "backup": str(backup) if backup else None,
        "dry_run": dry_run,
    }


def _run_codex_cli(codex_bin: Path, args: list[str], c_home: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["CODEX_HOME"] = str(c_home)
    return subprocess.run(
        [str(codex_bin), *args],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=45,
    )


def install_plugin(
    explicit_codex_home: str | Path | None = None,
    register_user_hooks: bool = False,
    register_project_hooks: str | Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Install CE into Codex via native marketplace + plugin CLI, with optional hook bridge."""
    c_home = codex_home(explicit_codex_home)
    mkt_root = repo_root()
    if not (mkt_root / ".agents" / "plugins" / "marketplace.json").is_file():
        raise FileNotFoundError(f"marketplace.json not found under {mkt_root}")

    codex_bin = find_codex_binary()
    if codex_bin is None:
        raise RuntimeError("Codex binary not found; install Codex or set CODEX_CLI_PATH")

    bridge_requested = bool(register_user_hooks or register_project_hooks)
    report: dict[str, Any] = {
        "ok": True,
        "codex_home": str(c_home),
        "marketplace_root": str(mkt_root),
        "hooks_bridge_registered": bridge_requested,
        "dry_run": dry_run,
        "steps": [],
        "next_steps": [
            "Review and trust CE hooks in Codex CLI (/hooks) or Codex Desktop (Settings > Hooks)."
            if bridge_requested
            else "If your Codex build has plugin_hooks disabled, re-run with --register-user-hooks to activate lifecycle hooks."
        ],
    }

    skill_audit = inspect_cached_skills(c_home)
    report["steps"].append({"step": "legacy_ce_skill_audit", "read_only": True, **skill_audit})
    if skill_audit["stock"] or skill_audit["retained"]:
        report["next_steps"].append(
            "CE's skill audit is read-only. The native Codex installer can replace/prune its "
            "own version cache; keep the old release separately if you need rollback."
        )
    if skill_audit["retained"]:
        report["native_update_blocked"] = True
        report["next_steps"].append(
            "Unknown, modified, or linked legacy CE skills were kept. Review/back up those paths "
            "before an in-place native update, or use a separate CODEX_HOME."
        )
        if not dry_run:
            report["ok"] = False
            return report

    installed_plugin_path = plugin_root()
    if not dry_run:
        c_home.mkdir(parents=True, exist_ok=True)
        r1 = _run_codex_cli(codex_bin, ["plugin", "marketplace", "add", str(mkt_root), "--json"], c_home)
        if r1.returncode != 0:
            raise RuntimeError(f"marketplace add failed: {r1.stderr or r1.stdout}")
        report["steps"].append({"step": "marketplace_add", "output": json.loads(r1.stdout)})

        r2 = _run_codex_cli(codex_bin, ["plugin", "add", f"{PLUGIN_NAME}@{MARKETPLACE_NAME}", "--json"], c_home)
        if r2.returncode != 0:
            raise RuntimeError(f"plugin add failed: {r2.stderr or r2.stdout}")
        add_info = json.loads(r2.stdout)
        report["steps"].append({"step": "plugin_add", "output": add_info})
        if add_info.get("installedPath"):
            installed_plugin_path = Path(add_info["installedPath"])
    else:
        report["steps"].append({"step": "marketplace_add", "dry_run": True})
        report["steps"].append({"step": "plugin_add", "dry_run": True})

    hook_script = installed_plugin_path / "scripts" / "ce_hook.py"
    if register_user_hooks:
        res = merge_hooks_file(c_home / "hooks.json", hook_script, source_tag="user-hooks", dry_run=dry_run)
        report["steps"].append(res)
    if register_project_hooks:
        proj_hooks = Path(register_project_hooks).expanduser().resolve() / ".codex" / "hooks.json"
        res = merge_hooks_file(proj_hooks, hook_script, source_tag="project-hooks", dry_run=dry_run)
        report["steps"].append(res)

    report["next_steps"].append(
        "Upgrading? Re-register every previous CE user/project bridge against this version, "
        "then review those hooks again; old bridges can still target the previous runtime."
    )
    return report


def uninstall_plugin(
    explicit_codex_home: str | Path | None = None,
    unregister_project_hooks: str | Path | None = None,
    remove_marketplace: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Cleanly remove CE plugin, marketplace entry, and CE-owned hook bridge entries."""
    c_home = codex_home(explicit_codex_home)
    report: dict[str, Any] = {"ok": True, "codex_home": str(c_home), "dry_run": dry_run, "steps": []}

    report["steps"].append(unmerge_hooks_file(c_home / "hooks.json", dry_run=dry_run))
    if unregister_project_hooks:
        proj_hooks = Path(unregister_project_hooks).expanduser().resolve() / ".codex" / "hooks.json"
        report["steps"].append(unmerge_hooks_file(proj_hooks, dry_run=dry_run))

    codex_bin = find_codex_binary()
    if codex_bin and not dry_run:
        r1 = _run_codex_cli(codex_bin, ["plugin", "remove", f"{PLUGIN_NAME}@{MARKETPLACE_NAME}", "--json"], c_home)
        report["steps"].append({"step": "plugin_remove", "rc": r1.returncode, "output": r1.stdout or r1.stderr})
        if r1.returncode != 0 and "not installed" not in (r1.stderr + r1.stdout).lower():
            report["ok"] = False
        if remove_marketplace:
            r2 = _run_codex_cli(codex_bin, ["plugin", "marketplace", "remove", MARKETPLACE_NAME, "--json"], c_home)
            report["steps"].append({"step": "marketplace_remove", "rc": r2.returncode, "output": r2.stdout or r2.stderr})
            if r2.returncode != 0 and "not found" not in (r2.stderr + r2.stdout).lower():
                report["ok"] = False
    elif dry_run:
        report["steps"].append({"step": "plugin_remove", "dry_run": True})
        if remove_marketplace:
            report["steps"].append({"step": "marketplace_remove", "dry_run": True})

    return report


def plugin_status(explicit_codex_home: str | Path | None = None) -> dict[str, Any]:
    c_home = codex_home(explicit_codex_home)
    cfg_toml = c_home / "config.toml"
    enabled = False
    if cfg_toml.is_file():
        txt = cfg_toml.read_text(encoding="utf-8", errors="replace")
        enabled = bool(re.search(rf'\[plugins\."{re.escape(PLUGIN_NAME)}@{re.escape(MARKETPLACE_NAME)}"\]\s*enabled\s*=\s*true', txt))
    user_hooks = c_home / "hooks.json"
    hooks_registered = False
    if user_hooks.is_file():
        try:
            data = json.loads(user_hooks.read_text(encoding="utf-8"))
            hooks_registered = any(
                _is_ce_handler(h)
                for groups in (data.get("hooks") or {}).values()
                if isinstance(groups, list)
                for g in groups
                if isinstance(g, dict)
                for h in (g.get("hooks") or [])
            )
        except (OSError, ValueError):
            hooks_registered = False
    return {
        "codex_home": str(c_home),
        "plugin_enabled": enabled,
        "user_hooks_registered": hooks_registered,
    }
