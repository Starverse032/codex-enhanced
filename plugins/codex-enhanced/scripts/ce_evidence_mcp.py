
#!/usr/bin/env python3
"""Read-only stdio MCP adapter for one explicitly scoped CE task."""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
import sys
from uuid import UUID

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ce import MARKETPLACE_NAME, PLUGIN_NAME
from ce.evidence_binding import is_bound
from ce.focus import focus_report
from ce.ledger import acceptance_rows, short_text, workspace_key
from ce.paths import session_file, validate_session_id

TOOL = {
    "name": "validation_evidence",
    "description": "Read Codex Enhanced's existing verification evidence for this task: which checks already cover a criterion, what failed or is stale, and the next unresolved criterion. Useful for ambiguous failures or before repeating a check. Does not run checks.",
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
}
VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}
MAX_STATE = 4 * 1024 * 1024


def report(workspace: Path | None, data: Path, session: str, *, native_call: str | None = None, native_turn: str | None = None) -> dict:
    try:
        path = session_file(session, data)
        # Ledger writers publish by atomic replacement. Read one snapshot without
        # the normal ledger lock/recovery path, which may create or rename files.
        with path.open("rb") as file:
            raw = file.read(MAX_STATE + 1)
        if len(raw) > MAX_STATE:
            raise ValueError("snapshot too large")
        state = json.loads(raw)
        scope = workspace_key({"cwd": str(workspace)}) if workspace is not None else workspace_key(state)
        if not scope or state["session_id"] != session or workspace_key(state) != scope:
            raise ValueError("snapshot scope mismatch")
        if native_call is not None and not is_bound(state, native_call, native_turn):
            return {"status": "unavailable", "reason": "native_call_unbound"}
        brief = focus_report(state)
        task = state["task"]
        # Keep older entries so they are visible as stale, but don't reuse
        # observations from a different workspace or unrelated task.
        checks = [
            row for row in task["verifications"]
            if isinstance(row, dict) and row.get("workspace_key") == scope
            and (row.get("kind") == "manual" or (row.get("kind") == "tool"
                 and workspace_key({"cwd": row.get("cwd")}) == scope))
        ]
        rows = []
        for row in acceptance_rows({**task, "verifications": checks})[:16]:
            evidence = row.get("evidence") or {}
            verdict = {"verified": "pass", "failed": "fail"}.get(row["status"])
            source = evidence.get("source")
            rows.append({
                "criterion": short_text(row["text"], 160),
                "state": f"{source}_{verdict}" if verdict and source in ("tool", "manual") else "unknown",
                "reason": row.get("reason"),
            })
        next_row = None
        if task["status"] == "active" and not task["blockers"]:
            candidates = [r for r in rows if r["state"] != "tool_pass"]
            if candidates:
                next_row = next((r for r in candidates if r["state"] == "tool_fail"), candidates[0])
        return {
            "status": "available",
            "revision": brief["revision"],
            "criteria": rows,
            "open_tool_failures": brief["evidence"]["open_tool_failures"],
            "next_unresolved": next_row,
            "scope": "Current CE task revision, not a source revision guarantee. Only explicitly bound evidence is shown; existing CI requirements are unchanged.",
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return {"status": "unavailable", "reason": "no_readable_scoped_snapshot"}


def native_report(data: Path | None, metadata: object) -> dict:
    # Only the Codex stdio request envelope supplies these IDs; the function
    # accepts no model-supplied arguments. Do not fall back to cwd, newest
    # modified ledger records, process globals, or the model's prompt.
    if data is None or not isinstance(metadata, dict):
        return {"status": "unavailable", "reason": "native_session_unbound"}
    thread = metadata.get("threadId")
    if not isinstance(thread, str) or len(thread) != 36 or metadata.get("sessionId") != thread:
        return {"status": "unavailable", "reason": "native_session_unbound"}
    try:
        parsed = UUID(thread)
        if str(parsed) != thread or parsed.int == 0:
            raise ValueError
    except ValueError:
        return {"status": "unavailable", "reason": "native_session_unbound"}
    call = metadata.get("callId")
    turn_meta = metadata.get("x-codex-turn-metadata")
    turn = turn_meta.get("turn_id") if isinstance(turn_meta, dict) else None
    if not isinstance(call, str) or not call or not isinstance(turn, str) or not turn:
        return {"status": "unavailable", "reason": "native_call_unbound"}
    roots = [data]
    # Portable bundles get an opaque CODEX_HOME/plugins/data/agent-plugins/<hash>
    # directory. On hosts that skip bundled hooks the installed legacy user
    # bridge uses CE's fixed sibling directory instead. Never scan other data
    # stores; a candidate still needs the same current native call and session.
    if re.fullmatch(r"[0-9a-f]{64}", data.name) and tuple(data.parts[-4:-1]) == ("plugins", "data", "agent-plugins"):
        parent = data.parent.parent
        bridge = parent / f"{PLUGIN_NAME}-{MARKETPLACE_NAME}"
        if bridge.resolve() == bridge:
            roots.append(bridge)
    found = [v for root in roots
             if (v := report(None, root, thread, native_call=call, native_turn=turn))["status"] == "available"]
    return found[0] if len(found) == 1 else {"status": "unavailable", "reason": "native_call_unbound"}


def dispatch(message: dict, read_report):
    if not isinstance(message, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
    if "id" not in message:
        return None
    packet = {"jsonrpc": "2.0", "id": message["id"]}
    method = message.get("method")
    params = message.get("params", {})
    error = None
    if not isinstance(params, dict):
        error = (-32602, "Invalid params")
    elif method == "initialize":
        version = params.get("protocolVersion")
        packet["result"] = {
            "protocolVersion": version if isinstance(version, str) and version in VERSIONS else "2025-06-18",
            "serverInfo": {"name": "codex-enhanced-evidence", "version": "0.1.0"},
            "capabilities": {"tools": {}},
        }
    elif method == "ping":
        packet["result"] = {}
    elif method == "tools/list":
        packet["result"] = {"tools": [TOOL]}
    elif method == "tools/call":
        if params.get("name") != TOOL["name"] or params.get("arguments", {}) != {}:
            error = (-32602, "One read-only tool; no arguments are accepted")
        else:
            evidence = read_report(params.get("_meta"))
            packet["result"] = {"content": [{"type": "text", "text": json.dumps(evidence, ensure_ascii=True)}],
                                "structuredContent": evidence}
    else:
        error = (-32601, "Method not found")
    if error:
        packet["error"] = {"code": error[0], "message": error[1]}
    return packet


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--session-id")
    parser.add_argument("--native", action="store_true", help="Use only Codex-provided metadata and plugin data")
    args = parser.parse_args()
    if args.native:
        if args.workspace is not None or args.data_dir is not None or args.session_id is not None:
            parser.error("--native cannot be combined with manual session or path overrides")
        root = os.environ.get("PLUGIN_DATA")
        data = Path(root).resolve() if root and Path(root).is_absolute() else None

        def read_report(meta):
            return native_report(data, meta)
    else:
        if args.workspace is None or args.data_dir is None or not args.session_id:
            parser.error("provide --native or all three manual binding arguments")
        session = validate_session_id(args.session_id)
        workspace, data = args.workspace.resolve(strict=True), args.data_dir.resolve()
        if not workspace.is_dir():
            parser.error("workspace must be a directory")

        def read_report(_meta):
            return report(workspace, data, session)
    stream = sys.stdin.buffer
    while line := stream.readline(65537):
        if len(line) > 65536:
            return  # Refuse oversized frames without buffering the rest.
        try:
            result = dispatch(json.loads(line), read_report)
        except (ValueError, RecursionError):
            result = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        if result is not None:
            print(json.dumps(result, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()

