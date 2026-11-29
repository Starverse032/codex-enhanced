#!/usr/bin/env python3
"""Thin CLI entry point for Codex Enhanced lifecycle hooks."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

MAX_STDIN_BYTES = 512 * 1024  # 512 KiB bound


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--source", default="plugin")
    parser.add_argument("--event", default="")
    args, _ = parser.parse_known_args(argv)

    result: dict = {}
    try:
        raw = sys.stdin.buffer.read(MAX_STDIN_BYTES + 1)
        if len(raw) <= MAX_STDIN_BYTES and raw.strip():
            payload = json.loads(raw.decode("utf-8", errors="replace"))
            if isinstance(payload, dict):
                event_name = str(payload.get("hook_event_name") or args.event or "").strip()
                if event_name:
                    from ce.hooks import dispatch

                    out = dispatch(event_name, payload, source=args.source)
                    if isinstance(out, dict):
                        result = out
    except Exception:
        # Fail-open: never break Codex execution on an internal hook error.
        result = {}

    try:
        payload_bytes = (json.dumps(result, ensure_ascii=False) + "\n").encode("utf-8")
    except Exception:
        payload_bytes = b"{}\n"
    sys.stdout.buffer.write(payload_bytes)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
