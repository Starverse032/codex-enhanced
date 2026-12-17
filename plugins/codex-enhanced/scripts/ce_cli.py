#!/usr/bin/env python3
"""Management and Antigravity subagent CLI for Codex Enhanced."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from ce.antigravity_backend import cancel_run, status_run, submit_run, wait_run  # noqa: E402
from ce.antigravity_sessions import list_antigravity_sessions, read_session_detail  # noqa: E402
from ce.config import VALID_BACKENDS, load_config, load_defaults, save_config  # noqa: E402
from ce.doctor import run_doctor  # noqa: E402
from ce.installer import install_plugin, plugin_status, uninstall_plugin  # noqa: E402


def _parse_value(raw: str) -> Any:
    low = raw.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        return raw


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ce_cli.py", description="Codex Enhanced CLI")
    parser.add_argument("--data-dir", default=None, help="Override CE data directory")
    sub = parser.add_subparsers(dest="cmd", required=True)

    for act in ("run", "start"):
        p_act = sub.add_parser(act, help=f"{act.capitalize()} an Antigravity subagent task")
        p_act.add_argument("--workdir", required=True)
        p_act.add_argument("--task", required=True)
        p_act.add_argument("--backend", choices=list(VALID_BACKENDS), default="")
        p_act.add_argument("--model", default="")
        p_act.add_argument("--effort", default="")
        p_act.add_argument("--mode", default="")
        p_act.add_argument("--sandbox", action="store_true", default=None)
        p_act.add_argument("--resume", default="")
        p_act.add_argument("--project-id", default="")
        p_act.add_argument("--lane", default="")
        p_act.add_argument("--title", default="")
        p_act.add_argument("--timeout", type=int, default=None)
        p_act.add_argument("--add-dir", action="append", default=[])

    p_wait = sub.add_parser("wait", help="Wait for an Antigravity run_dir")
    p_wait.add_argument("run_dir")
    p_wait.add_argument("--timeout", type=int, default=60)

    p_st_run = sub.add_parser("run-status", help="Query status of an Antigravity run_dir")
    p_st_run.add_argument("run_dir")

    p_cancel = sub.add_parser("cancel", help="Cancel a running Antigravity task")
    p_cancel.add_argument("run_dir")

    p_list = sub.add_parser("list-sessions", help="List Antigravity sessions")
    p_list.add_argument("--workdir", default=None)
    p_list.add_argument("--limit", type=int, default=40)

    p_read = sub.add_parser("read-session", help="Read an Antigravity session transcript")
    p_read.add_argument("--conversation-id", default="")
    p_read.add_argument("--run-dir", default="")
    p_read.add_argument("--workdir", default=None)
    p_read.add_argument("--max-turns", type=int, default=30)
    p_read.add_argument("--include-tool-calls", action="store_true")

    p_cfg = sub.add_parser("config", help="View or update CE configuration")
    cfg_sub = p_cfg.add_subparsers(dest="cfg_cmd", required=True)
    cfg_sub.add_parser("show")
    p_set = cfg_sub.add_parser("set")
    p_set.add_argument("key", help="Dotted key e.g. antigravity.backend or antigravity.model")
    p_set.add_argument("value")
    cfg_sub.add_parser("reset")

    p_doc = sub.add_parser("doctor", help="Run environment and MCP diagnostics")
    p_doc.add_argument("--codex-home", default=None)
    p_doc.add_argument("--probe-mcp", action="store_true")
    p_doc.add_argument("--json", action="store_true", dest="as_json")

    p_inst = sub.add_parser("install", help="Install CE plugin into Codex")
    p_inst.add_argument("--codex-home", default=None)
    p_inst.add_argument("--dry-run", action="store_true")

    p_uninst = sub.add_parser("uninstall", help="Uninstall CE plugin and strip legacy hooks")
    p_uninst.add_argument("--codex-home", default=None)
    p_uninst.add_argument("--unregister-project-hooks", default=None)
    p_uninst.add_argument("--keep-marketplace", action="store_true")
    p_uninst.add_argument("--dry-run", action="store_true")

    p_st = sub.add_parser("status", help="Show CE installation and bridge status")
    p_st.add_argument("--codex-home", default=None)

    args = parser.parse_args(argv)

    if args.cmd in ("run", "start"):
        res = submit_run(
            workdir=args.workdir,
            task=args.task,
            backend=args.backend,
            model=args.model,
            effort=args.effort,
            mode=args.mode,
            sandbox=args.sandbox,
            resume=args.resume,
            project_id=args.project_id,
            lane=args.lane,
            title=args.title,
            timeout=args.timeout,
            add_dirs=args.add_dir,
            state_dir=args.data_dir,
            wait=(args.cmd == "run"),
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("status") in ("ok", "running") else 1

    if args.cmd == "wait":
        res = wait_run(args.run_dir, timeout_s=args.timeout)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("status") == "ok" else 1

    if args.cmd == "run-status":
        print(json.dumps(status_run(args.run_dir), indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "cancel":
        print(json.dumps(cancel_run(args.run_dir), indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "list-sessions":
        rows = list_antigravity_sessions(workdir=args.workdir, scope="all", limit=args.limit, state_dir=args.data_dir)
        print(json.dumps({"sessions": rows}, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "read-session":
        detail = read_session_detail(
            scope="all",
            workdir=args.workdir,
            run_dir=args.run_dir,
            conversation_id=args.conversation_id,
            max_turns=args.max_turns,
            include_tool_calls=args.include_tool_calls,
            state_dir=args.data_dir,
        )
        print(json.dumps(detail, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "config":
        if args.cfg_cmd == "show":
            cfg, warnings, path = load_config(args.data_dir)
            print(json.dumps({"path": str(path), "config": cfg, "warnings": warnings}, indent=2, ensure_ascii=False))
            return 0
        if args.cfg_cmd == "reset":
            path = save_config(load_defaults(), args.data_dir)
            print(json.dumps({"reset": True, "path": str(path)}, indent=2))
            return 0
        if args.cfg_cmd == "set":
            cfg, _, _ = load_config(args.data_dir)
            parts = args.key.split(".")
            if len(parts) != 2 or parts[0] not in cfg or parts[1] not in cfg[parts[0]]:
                print(f"Unknown config key: {args.key}", file=sys.stderr)
                return 2
            cfg[parts[0]][parts[1]] = _parse_value(args.value)
            path = save_config(cfg, args.data_dir)
            print(json.dumps({"updated": args.key, "value": cfg[parts[0]][parts[1]], "path": str(path)}, indent=2))
            return 0

    if args.cmd == "doctor":
        rep = run_doctor(explicit_codex_home=args.codex_home, explicit_data_dir=args.data_dir, probe_mcp=args.probe_mcp)
        if args.as_json:
            print(json.dumps(rep, indent=2, ensure_ascii=False))
        else:
            for item in rep["checks"]:
                print(f"[{item['status']:4s}] {item['name']}: {item['detail']}")
        return 0 if rep["ok"] else 1

    if args.cmd == "install":
        rep = install_plugin(explicit_codex_home=args.codex_home, dry_run=args.dry_run)
        print(json.dumps(rep, indent=2, ensure_ascii=False))
        return 0 if rep.get("ok") else 1

    if args.cmd == "uninstall":
        rep = uninstall_plugin(
            explicit_codex_home=args.codex_home,
            unregister_project_hooks=args.unregister_project_hooks,
            remove_marketplace=not args.keep_marketplace,
            dry_run=args.dry_run,
        )
        print(json.dumps(rep, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "status":
        print(json.dumps(plugin_status(args.codex_home), indent=2, ensure_ascii=False))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
