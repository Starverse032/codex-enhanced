#!/usr/bin/env python3
"""Management CLI for Codex Enhanced (CE)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from ce.config import VALID_PRESETS, intervention_mode, load_config, save_config, validate_config
from ce.doctor import run_doctor
from ce.installer import install_plugin, plugin_status, uninstall_plugin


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

    # task
    p_task = sub.add_parser("task", help="Manage CE Task Ledger for a session")
    p_task.add_argument("action", choices=["set", "update", "verify", "complete",
                                           "block", "pause", "cancel", "status", "report", "clear"])
    p_task.add_argument("--session-id", required=True)
    p_task.add_argument("--brief", action="store_true", help="Show one evidence-guided next check (task report only)")
    p_task.add_argument("--goal", default=None)
    p_task.add_argument("--criteria", action="append", default=None)
    p_task.add_argument("--criterion", action="append", default=None,
                        help="Bind task verify to an ID from task report (repeatable)")
    p_task.add_argument("--pending", action="append", default=None)
    p_task.add_argument("--done", action="append", default=None)
    p_task.add_argument("--decision", action="append", default=None)
    p_task.add_argument("--blocker", action="append", default=None)
    p_task.add_argument("--summary", default=None)
    p_task.add_argument("--passed", choices=["true", "false"], default=None)

    # config
    p_cfg = sub.add_parser("config", help="View or update CE configuration")
    cfg_sub = p_cfg.add_subparsers(dest="cfg_cmd", required=True)
    cfg_sub.add_parser("show")
    p_preset = cfg_sub.add_parser("preset")
    p_preset.add_argument("name", choices=list(VALID_PRESETS))
    p_set = cfg_sub.add_parser("set")
    p_set.add_argument("key", help="Dotted key e.g. modules.completionGate or limits.maxContinuations")
    p_set.add_argument("value")
    cfg_sub.add_parser("reset")

    # stats
    p_stats = sub.add_parser("stats", help="Show Efficiency Monitor metrics")
    p_stats.add_argument("--session-id", default=None)
    p_stats.add_argument("--all", action="store_true")

    # doctor
    p_doc = sub.add_parser("doctor", help="Run environment and hook diagnostics")
    p_doc.add_argument("--codex-home", default=None)
    p_doc.add_argument("--project", default=None,
                       help="Inspect .codex/hooks.json at this project root (default: current project)")
    p_doc.add_argument("--json", action="store_true", dest="as_json")

    # prune
    p_prune = sub.add_parser("prune", help="Clean expired session files")
    p_prune.add_argument("--days", type=int, default=None)
    p_prune.add_argument("--dry-run", action="store_true")

    # install / uninstall / upgrade / status
    p_inst = sub.add_parser("install", help="Install CE plugin into Codex")
    p_inst.add_argument("--codex-home", default=None)
    p_inst.add_argument("--register-user-hooks", action="store_true")
    p_inst.add_argument("--register-project-hooks", default=None)
    p_inst.add_argument("--dry-run", action="store_true")

    p_uninst = sub.add_parser("uninstall", help="Uninstall CE plugin and remove CE hooks")
    p_uninst.add_argument("--codex-home", default=None)
    p_uninst.add_argument("--unregister-project-hooks", default=None)
    p_uninst.add_argument("--keep-marketplace", action="store_true")
    p_uninst.add_argument("--dry-run", action="store_true")

    p_up = sub.add_parser("upgrade", help="Reinstall/refresh CE plugin and hooks")
    p_up.add_argument("--codex-home", default=None)
    p_up.add_argument("--register-user-hooks", action="store_true")
    p_up.add_argument("--register-project-hooks", default=None)
    p_up.add_argument("--dry-run", action="store_true")

    p_st = sub.add_parser("status", help="Show CE installation status")
    p_st.add_argument("--codex-home", default=None)

    args = parser.parse_args(argv)

    if args.cmd == "task":
        from ce.ledger import task_command

        try:
            res = task_command(
                args.action,
                args.session_id,
                goal=args.goal,
                acceptance_criteria=args.criteria,
                pending_items=args.pending,
                completed_items=args.done,
                decisions=args.decision,
                blockers=args.blocker,
                summary=args.summary,
                passed=(args.passed == "true") if args.passed is not None else None,
                criterion_ids=args.criterion, brief=args.brief,
                explicit_data_dir=args.data_dir,
            )
        except ValueError as exc:
            p_task.error(str(exc))
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "config":
        cfg, warns, path = load_config(args.data_dir)
        if args.cfg_cmd == "show":
            print(json.dumps({"mode": intervention_mode(cfg), "config": cfg, "warnings": warns,
                              "path": str(path)}, indent=2, ensure_ascii=False))
            return 0
        if args.cfg_cmd == "preset":
            new_cfg, _ = validate_config({
                "preset": args.name,
                "modules": {"modelIntervention": intervention_mode(cfg) == "legacy"},
            })
            saved = save_config(new_cfg, args.data_dir)
            print(json.dumps({"saved": str(saved), "preset": args.name,
                              "mode": intervention_mode(new_cfg), "config": new_cfg},
                             indent=2, ensure_ascii=False))
            return 0
        if args.cfg_cmd == "reset":
            new_cfg, _ = validate_config({})
            saved = save_config(new_cfg, args.data_dir)
            print(json.dumps({"reset": str(saved), "config": new_cfg}, indent=2, ensure_ascii=False))
            return 0
        if args.cfg_cmd == "set":
            parts = args.key.split(".")
            if len(parts) != 2 or parts[0] not in cfg:
                raise SystemExit(f"invalid key {args.key!r}; expected <section>.<key>")
            cfg[parts[0]][parts[1]] = _parse_value(args.value)
            saved = save_config(cfg, args.data_dir)
            print(json.dumps({"saved": str(saved), "key": args.key, "value": cfg[parts[0]][parts[1]]}, indent=2, ensure_ascii=False))
            return 0

    if args.cmd == "stats":
        from ce.monitor import format_stats

        res = format_stats(session_id=args.session_id, all_sessions=args.all, explicit_data_dir=args.data_dir)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "doctor":
        rep = run_doctor(explicit_codex_home=args.codex_home, explicit_data_dir=args.data_dir,
                         explicit_project=args.project)
        if args.as_json:
            print(json.dumps(rep, indent=2, ensure_ascii=False))
        else:
            for c in rep["checks"]:
                print(f"[{c['status']}] {c['name']} - {c['detail']}")
                if c.get("next_action"):
                    print(f"  Next: {c['next_action']}")
        return 0 if rep["ok"] else 1

    if args.cmd == "prune":
        from ce.ledger import prune_sessions

        cfg, _, _ = load_config(args.data_dir)
        days = args.days if args.days is not None else cfg["limits"]["retentionDays"]
        res = prune_sessions(days=days, dry_run=args.dry_run, explicit_data_dir=args.data_dir)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "install":
        res = install_plugin(
            explicit_codex_home=args.codex_home,
            register_user_hooks=args.register_user_hooks,
            register_project_hooks=args.register_project_hooks,
            dry_run=args.dry_run,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res['ok'] else 1

    if args.cmd == "uninstall":
        res = uninstall_plugin(
            explicit_codex_home=args.codex_home,
            unregister_project_hooks=args.unregister_project_hooks,
            remove_marketplace=not args.keep_marketplace,
            dry_run=args.dry_run,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "upgrade":
        res = install_plugin(
            explicit_codex_home=args.codex_home,
            register_user_hooks=args.register_user_hooks,
            register_project_hooks=args.register_project_hooks,
            dry_run=args.dry_run,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res['ok'] else 1

    if args.cmd == "status":
        print(json.dumps(plugin_status(explicit_codex_home=args.codex_home), indent=2, ensure_ascii=False))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
