#!/usr/bin/env python3
"""Detached worker entrypoint for running one Antigravity subagent task."""
from __future__ import annotations

from pathlib import Path
import sys

sys.dont_write_bytecode = True
SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from ce.antigravity_backend import execute_worker  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        sys.stderr.write("usage: antigravity_worker.py <run_dir>\n")
        return 2
    return execute_worker(Path(args[0]).expanduser().resolve())


if __name__ == "__main__":
    raise SystemExit(main())
