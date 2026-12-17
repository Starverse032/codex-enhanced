"""Safe installation and legacy hook cleanup for Codex Enhanced."""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from . import MARKETPLACE_NAME, PLUGIN_NAME
from .antigravity_backend import find_agy_binary
from .bridge_store import is_sidecar_alive
from .doctor import CE_HOOK_MARKER, find_codex_binary
from .paths import codex_home, plugin_root, repo_root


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


def unmerge_hooks_file(target_hooks_json: Path, dry_run: bool = False) -> dict[str, Any]:
    """Remove legacy CE hook entries from target hooks.json, preserving all others."""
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


def _pin_installed_python_command(
    installed_path: Path,
    python_exe: str | None = None,
    codex_home_dir: Path | None = None,
) -> dict[str, Any]:
    """Configure bare-command launcher and host env in cached mcp.json."""
    target = installed_path / "mcp.json"
    exe = Path(python_exe or sys.executable).resolve()
    if not target.is_file():
        return {"step": "pin_python_command", "target": str(target), "command": str(exe), "changed": False}
    try:
        valid_exe = exe.is_file() and exe.stat().st_size > 0
    except OSError:
        valid_exe = False

    doc = json.loads(target.read_text(encoding="utf-8"))
    servers = doc.get("mcpServers")
    if not isinstance(servers, dict):
        return {"step": "pin_python_command", "target": str(target), "command": str(exe), "changed": False}
    srv = servers.get("antigravity")
    if not isinstance(srv, dict):
        return {"step": "pin_python_command", "target": str(target), "command": str(exe), "changed": False}

    changed = False
    current = str(srv.get("command") or "").strip()
    launcher = installed_path / "scripts" / "mcp_launcher.cmd"
    if os.name == "nt":
        if launcher.is_file():
            desired_args = ["/d", "/s", "/c", "call", r"scripts\mcp_launcher.cmd"]
            if current != "cmd.exe":
                srv["command"] = "cmd.exe"
                changed = True
            if srv.get("args") != desired_args:
                srv["args"] = desired_args
                changed = True
    elif current == "python":
        srv["command"] = "python3"
        changed = True

    env_map = dict(srv.get("env")) if isinstance(srv.get("env"), dict) else {}
    home_str = str(Path.home())
    desired_env = {
        "PYTHONDONTWRITEBYTECODE": "1",
        "HOME": home_str,
    }
    if os.name == "nt":
        desired_env["USERPROFILE"] = home_str
    if valid_exe:
        desired_env["CE_PYTHON"] = str(exe)
    if codex_home_dir is not None:
        desired_env["CODEX_HOME"] = str(codex_home_dir)
    for k, v in desired_env.items():
        if env_map.get(k) != v:
            env_map[k] = v
            changed = True
    if changed:
        srv["env"] = env_map
        _atomic_write_json(target, doc)

    return {
        "step": "pin_python_command",
        "target": str(target),
        "command": str(srv.get("command") or ""),
        "env_keys": sorted(env_map.keys()),
        "changed": changed,
    }


def install_plugin(
    explicit_codex_home: str | Path | None = None,
    dry_run: bool = False,
    **_legacy_kwargs: Any,
) -> dict[str, Any]:
    """Install CE pure-tool plugin into Codex and clean up any legacy CE hooks."""
    c_home = codex_home(explicit_codex_home)
    mkt_root = repo_root()
    if not (mkt_root / ".agents" / "plugins" / "marketplace.json").is_file():
        raise FileNotFoundError(f"marketplace.json not found under {mkt_root}")

    codex_bin = find_codex_binary()
    if codex_bin is None:
        raise RuntimeError("Codex binary not found; install Codex or set CODEX_CLI_PATH")

    report: dict[str, Any] = {
        "ok": True,
        "codex_home": str(c_home),
        "marketplace_root": str(mkt_root),
        "hooks_required": False,
        "dry_run": dry_run,
        "steps": [],
        "next_steps": [
            "No hook trust approval needed. Enable antigravity-efficiency/bridge in Antigravity if you want Codex to create sessions directly inside Antigravity Desktop."
        ],
    }

    cache_dir = c_home / "plugins" / "cache" / MARKETPLACE_NAME / PLUGIN_NAME
    if not dry_run:
        c_home.mkdir(parents=True, exist_ok=True)
        r1 = _run_codex_cli(codex_bin, ["plugin", "marketplace", "add", str(mkt_root), "--json"], c_home)
        if r1.returncode != 0:
            raise RuntimeError(f"marketplace add failed: {r1.stderr or r1.stdout}")
        report["steps"].append({"step": "marketplace_add", "output": json.loads(r1.stdout)})

        if cache_dir.exists():
            rm = _run_codex_cli(codex_bin, ["plugin", "remove", f"{PLUGIN_NAME}@{MARKETPLACE_NAME}", "--json"], c_home)
            report["steps"].append({
                "step": "plugin_remove_existing",
                "returncode": rm.returncode,
                "output": rm.stdout or rm.stderr,
            })

        r2 = _run_codex_cli(codex_bin, ["plugin", "add", f"{PLUGIN_NAME}@{MARKETPLACE_NAME}", "--json"], c_home)
        if r2.returncode != 0:
            raise RuntimeError(f"plugin add failed: {r2.stderr or r2.stdout}")
        add_out = json.loads(r2.stdout)
        report["steps"].append({"step": "plugin_add", "output": add_out})

        installed_raw = add_out.get("installedPath")
        if installed_raw:
            installed_path = Path(installed_raw)
        elif cache_dir.is_dir():
            versions = sorted((p for p in cache_dir.iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime, reverse=True)
            installed_path = versions[0] if versions else cache_dir
        else:
            installed_path = cache_dir
        report["steps"].append(_pin_installed_python_command(installed_path, codex_home_dir=c_home))
    else:
        report["steps"].append({"step": "marketplace_add", "dry_run": True})
        report["steps"].append({"step": "plugin_add", "dry_run": True})

    # Clean up legacy v1/v2 CE hook entries if upgrading
    report["steps"].append(unmerge_hooks_file(c_home / "hooks.json", dry_run=dry_run))
    return report


def uninstall_plugin(
    explicit_codex_home: str | Path | None = None,
    unregister_project_hooks: str | Path | None = None,
    remove_marketplace: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Cleanly uninstall CE plugin and remove any legacy CE hook entries."""
    c_home = codex_home(explicit_codex_home)
    report: dict[str, Any] = {
        "ok": True,
        "codex_home": str(c_home),
        "dry_run": dry_run,
        "steps": [],
    }
    report["steps"].append(unmerge_hooks_file(c_home / "hooks.json", dry_run=dry_run))
    if unregister_project_hooks:
        proj_hooks = Path(unregister_project_hooks).expanduser().resolve() / ".codex" / "hooks.json"
        report["steps"].append(unmerge_hooks_file(proj_hooks, dry_run=dry_run))

    codex_bin = find_codex_binary()
    if codex_bin and not dry_run:
        r1 = _run_codex_cli(codex_bin, ["plugin", "remove", f"{PLUGIN_NAME}@{MARKETPLACE_NAME}", "--json"], c_home)
        report["steps"].append({
            "step": "plugin_remove",
            "returncode": r1.returncode,
            "output": r1.stdout or r1.stderr,
        })
        if remove_marketplace:
            r2 = _run_codex_cli(codex_bin, ["plugin", "marketplace", "remove", MARKETPLACE_NAME, "--json"], c_home)
            report["steps"].append({
                "step": "marketplace_remove",
                "returncode": r2.returncode,
                "output": r2.stdout or r2.stderr,
            })
    else:
        report["steps"].append({"step": "plugin_remove", "dry_run": dry_run, "codex_found": bool(codex_bin)})
    return report


def plugin_status(explicit_codex_home: str | Path | None = None) -> dict[str, Any]:
    c_home = codex_home(explicit_codex_home)
    cache_dir = c_home / "plugins" / "cache" / MARKETPLACE_NAME / PLUGIN_NAME
    agy_ok = False
    try:
        find_agy_binary()
        agy_ok = True
    except ValueError:
        pass
    return {
        "plugin_root": str(plugin_root()),
        "codex_home": str(c_home),
        "cache_installed": cache_dir.is_dir(),
        "sidecar_alive": is_sidecar_alive(),
        "agy_cli_available": agy_ok,
    }
