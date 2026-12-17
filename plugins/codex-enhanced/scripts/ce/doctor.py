"""Environment and packaging diagnostics for Codex Enhanced."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

from . import MARKETPLACE_NAME, PLUGIN_NAME, __version__
from .antigravity_backend import find_agy_binary, probe_agy
from .antigravity_sessions import render_monitor_html
from .bridge_store import bridge_dir, read_heartbeat
from .config import load_config
from .paths import antigravity_data_roots, codex_home, plugin_root, resolve_runtime_data_dir

CE_HOOK_MARKER = "ce_hook.py"


def find_codex_binary() -> Path | None:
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
                if ps.returncode == 0 and ps.stdout.strip():
                    exe = Path(ps.stdout.strip()) / "app" / "resources" / "codex.exe"
                    if exe.is_file():
                        return exe
            except (OSError, subprocess.TimeoutExpired):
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


def _check_manifest(root: Path) -> dict[str, Any]:
    manifest_path = root / "plugin.json"
    if not manifest_path.is_file():
        return {"name": "manifest", "status": "FAIL", "detail": f"missing {manifest_path}"}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"name": "manifest", "status": "FAIL", "detail": f"invalid JSON: {exc}"}
    missing = [k for k in ("name", "version", "description") if not data.get(k)]
    if missing:
        return {"name": "manifest", "status": "FAIL", "detail": f"missing fields: {', '.join(missing)}"}
    ext = (data.get("extensions") or {}).get("com.openai") or {}
    if "hooks" in ext:
        return {"name": "manifest", "status": "FAIL", "detail": "pure-tool plugin must not declare extensions.com.openai.hooks"}
    if ext.get("requires_local_executor") is not True:
        return {"name": "manifest", "status": "FAIL", "detail": "extensions.com.openai.requires_local_executor must be true"}
    return {"name": "manifest", "status": "PASS", "detail": f"{data['name']} v{data['version']}"}


def _check_hygiene(root: Path) -> dict[str, Any]:
    forbidden = (
        root / "hooks",
        root / "skills",
        root / "manual-skills",
        root / "scripts" / "ce_hook.py",
        root / "scripts" / "ce_evidence_mcp.py",
    )
    present = [str(p.relative_to(root)) for p in forbidden if p.exists()]
    if present:
        return {"name": "pure_tool_hygiene", "status": "FAIL", "detail": f"unexpected prompt/hook files: {', '.join(present)}"}
    return {"name": "pure_tool_hygiene", "status": "PASS", "detail": "zero hooks, skills, or prompt templates"}


def _check_mcp_config(root: Path) -> dict[str, Any]:
    mcp_path = root / "mcp.json"
    if not mcp_path.is_file():
        return {"name": "mcp_config", "status": "FAIL", "detail": f"missing {mcp_path}"}
    try:
        data = json.loads(mcp_path.read_text(encoding="utf-8"))
        srv = (data.get("mcpServers") or {}).get("antigravity")
        if not isinstance(srv, dict) or srv.get("type") != "stdio":
            return {"name": "mcp_config", "status": "FAIL", "detail": "expected mcpServers.antigravity stdio entry"}
        target = root / "scripts" / "mcp_server.py"
        if not target.is_file():
            return {"name": "mcp_config", "status": "FAIL", "detail": f"missing {target}"}
        return {"name": "mcp_config", "status": "PASS", "detail": "antigravity stdio MCP configured"}
    except (OSError, ValueError) as exc:
        return {"name": "mcp_config", "status": "FAIL", "detail": str(exc)}


def _check_panel(root: Path) -> dict[str, Any]:
    try:
        html = render_monitor_html(root)
        if "__MCP_EXT_APPS__" not in html or not html.lstrip().startswith("<!DOCTYPE html>"):
            return {"name": "monitor_ui", "status": "FAIL", "detail": "invalid bundled panel HTML"}
        return {"name": "monitor_ui", "status": "PASS", "detail": f"ui://codex-enhanced/antigravity-monitor.html ({len(html.encode('utf-8')) // 1024} KiB)"}
    except (OSError, ValueError) as exc:
        return {"name": "monitor_ui", "status": "FAIL", "detail": str(exc)}


def run_doctor(
    *,
    explicit_codex_home: str | Path | None = None,
    explicit_data_dir: str | Path | None = None,
    probe_mcp: bool = False,
) -> dict[str, Any]:
    root = plugin_root()
    c_home = codex_home(explicit_codex_home)
    d_dir = resolve_runtime_data_dir(explicit_data_dir, explicit_codex_home=c_home)
    checks: list[dict[str, Any]] = [
        {"name": "python", "status": "PASS" if sys.version_info >= (3, 10) else "FAIL", "detail": sys.version.split()[0]},
        _check_manifest(root),
        _check_hygiene(root),
        _check_mcp_config(root),
        _check_panel(root),
    ]

    cfg, warnings, cfg_path = load_config(d_dir)
    if warnings:
        checks.append({"name": "config", "status": "WARN", "detail": "; ".join(warnings)})
    else:
        checks.append({"name": "config", "status": "PASS", "detail": str(cfg_path)})

    bdir = bridge_dir((cfg.get("antigravity") or {}).get("bridgeDir") or None)
    hb = read_heartbeat("antigravity-desktop-sidecar", explicit_dir=bdir)
    sidecar_alive = bool(hb and hb.get("alive"))
    if sidecar_alive:
        checks.append({"name": "antigravity_desktop_sidecar", "status": "PASS", "detail": f"alive (pid={hb['pid']}, dir={bdir})"})
    else:
        checks.append({"name": "antigravity_desktop_sidecar", "status": "INFO", "detail": f"offline ({bdir}) · enable antigravity-efficiency/bridge in Antigravity for Desktop sync"})

    try:
        agy_bin = find_agy_binary()
        ver = probe_agy(agy_bin)
        checks.append({"name": "agy_cli", "status": "PASS", "detail": f"{ver} ({agy_bin})"})
    except (OSError, ValueError) as exc:
        checks.append({
            "name": "agy_cli",
            "status": "INFO" if sidecar_alive else "WARN",
            "detail": f"{exc} (needed as fallback when Desktop sidecar is offline)",
        })

    brain_dirs = [str(r / "brain") for r in antigravity_data_roots() if (r / "brain").is_dir()]
    checks.append({
        "name": "antigravity_transcripts",
        "status": "PASS" if brain_dirs else "INFO",
        "detail": ", ".join(brain_dirs) if brain_dirs else "no local brain/ directories found yet",
    })

    codex_bin = find_codex_binary()
    checks.append({
        "name": "codex_cli",
        "status": "PASS" if codex_bin else "INFO",
        "detail": str(codex_bin) if codex_bin else "codex binary not detected on PATH",
    })

    if probe_mcp:
        mcp_script = root / "scripts" / "mcp_server.py"
        cmds = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "ui://codex-enhanced/antigravity-monitor.html"}},
        ]
        payload = "".join(json.dumps(c) + "\n" for c in cmds).encode("utf-8")
        try:
            proc = subprocess.run(
                [sys.executable, "-I", "-B", str(mcp_script)],
                input=payload,
                capture_output=True,
                timeout=10,
            )
            lines = [json.loads(line) for line in proc.stdout.decode("utf-8").splitlines() if line.strip()]
            ok_mcp = proc.returncode == 0 and len(lines) == 3 and len(lines[1]["result"]["tools"]) == 12
            checks.append({
                "name": "mcp_handshake",
                "status": "PASS" if ok_mcp else "FAIL",
                "detail": f"{len(lines[1]['result']['tools'])} tools" if ok_mcp else f"exit={proc.returncode}",
            })
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            checks.append({"name": "mcp_handshake", "status": "FAIL", "detail": str(exc)})

    ok = all(row["status"] != "FAIL" for row in checks)
    return {
        "ok": ok,
        "version": __version__,
        "plugin": PLUGIN_NAME,
        "marketplace": MARKETPLACE_NAME,
        "codex_home": str(c_home),
        "data_dir": str(d_dir),
        "bridge_dir": str(bdir),
        "checks": checks,
    }
