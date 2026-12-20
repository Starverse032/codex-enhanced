#!/usr/bin/env python3
"""Pure-stdlib stdio MCP server for Antigravity subagents, session reading, and UI."""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import json
import logging
from pathlib import Path
import sys
import threading
import time
from typing import Any

sys.dont_write_bytecode = True
SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from ce import VERSION  # noqa: E402
from ce.antigravity_backend import cancel_run, set_desktop_sync, status_run, submit_run, wait_run  # noqa: E402
from ce.antigravity_sessions import (  # noqa: E402
    collect_monitor_snapshot,
    format_panel_summary_text,
    list_antigravity_sessions,
    read_session_detail,
    render_monitor_html,
)
from ce.codex_auto_compact import start_auto_compact_watcher  # noqa: E402
from ce.config import VALID_BACKENDS, VALID_EFFORTS, VALID_MODES, load_config, redact, save_auto_compact_config  # noqa: E402
from ce.doctor import run_doctor  # noqa: E402

VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
PANEL_URI = "ui://codex-enhanced/antigravity-monitor.html"
PANEL_MIME = "text/html;profile=mcp-app"
LINE_LIMIT = 1024 * 1024
SIDEBAR_ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="none">'
    '<path d="M10 2.5C10.9 7.2 12.8 9.1 17.5 10C12.8 10.9 10.9 12.8 10 17.5'
    'C9.1 12.8 7.2 10.9 2.5 10C7.2 9.1 9.1 7.2 10 2.5Z" '
    'stroke="currentColor" stroke-width="1.33" stroke-linejoin="round"/>'
    "</svg>"
)
SIDEBAR_ICON_URI = "data:image/svg+xml;base64," + base64.b64encode(SIDEBAR_ICON_SVG.encode("utf-8")).decode("ascii")
SIDEBAR_ICONS = [{"src": SIDEBAR_ICON_URI, "mimeType": "image/svg+xml"}]

STRING = {"type": "string", "minLength": 1}
OPTIONAL_STRING = {"type": "string"}
BOOL = {"type": "boolean"}
STRINGS = {"type": "array", "items": STRING}


def integer(minimum: int, maximum: int) -> dict[str, Any]:
    return {"type": "integer", "minimum": minimum, "maximum": maximum}


def choice(values: tuple[str, ...]) -> dict[str, Any]:
    vals = [v for v in values if v]
    return {"type": "string", "enum": vals}


RUN_FIELDS = {
    "workdir": STRING,
    "task": STRING,
    "backend": choice(VALID_BACKENDS),
    "model": OPTIONAL_STRING,
    "effort": choice(VALID_EFFORTS),
    "mode": choice(VALID_MODES),
    "sandbox": BOOL,
    "resume": OPTIONAL_STRING,
    "project_id": OPTIONAL_STRING,
    "lane": OPTIONAL_STRING,
    "title": OPTIONAL_STRING,
    "timeout": integer(1, 3600),
    "add_dirs": STRINGS,
    "sync_desktop": BOOL,
}
RUN_PATH = {"run_dir": STRING}

PANEL_FIELDS = {
    "scope": choice(("current", "all")),
    "workdir": OPTIONAL_STRING,
    "run_dir": OPTIONAL_STRING,
    "conversation_id": OPTIONAL_STRING,
    "search": OPTIONAL_STRING,
    "limit": integer(1, 100),
}
PANEL_DATA_FIELDS = {
    "action": choice(("snapshot", "detail")),
    **PANEL_FIELDS,
}
PANEL_SEND_FIELDS = {
    "prompt": STRING,
    "conversation_id": OPTIONAL_STRING,
    "run_dir": OPTIONAL_STRING,
    "workdir": OPTIONAL_STRING,
    "backend": choice(VALID_BACKENDS),
    "model": OPTIONAL_STRING,
    "effort": choice(VALID_EFFORTS),
    "sync_desktop": BOOL,
}

SIDEBAR_META = {
    "ui": {"resourceUri": PANEL_URI, "visibility": ["app"]},
    "openai/ui": {"entrypoints": [{"type": "global"}]},
}
THREAD_PANEL_META = {
    "ui": {"resourceUri": PANEL_URI, "visibility": ["model", "app"]},
    "openai/ui": {"entrypoints": [{"type": "thread"}]},
}
APP_ONLY_UI_META = {"ui": {"resourceUri": PANEL_URI, "visibility": ["app"]}}
MODEL_APP_META = {"ui": {"visibility": ["model", "app"]}}


def definition(
    name: str,
    description: str,
    properties: dict[str, Any],
    required: tuple[str, ...] = (),
    *,
    readonly: bool = False,
    title: str | None = None,
    icons: list[dict[str, Any]] | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": list(required),
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": readonly,
            "destructiveHint": False,
            "idempotentHint": readonly,
            "openWorldHint": False,
        },
    }
    if title:
        spec["title"] = title
    if icons is not None:
        spec["icons"] = icons
    if meta is not None:
        spec["_meta"] = meta
    return spec


TOOLS: dict[str, dict[str, Any]] = {
    t["name"]: t
    for t in (
        definition(
            "antigravity_run",
            "Synchronously execute an Antigravity subagent task and return its result.",
            RUN_FIELDS,
            ("workdir", "task"),
            meta=MODEL_APP_META,
        ),
        definition(
            "antigravity_start",
            "Start an Antigravity subagent task in the background and return the run handle.",
            RUN_FIELDS,
            ("workdir", "task"),
            meta=MODEL_APP_META,
        ),
        definition(
            "antigravity_wait",
            "Wait up to timeout seconds for a background Antigravity run.",
            {**RUN_PATH, "timeout": integer(0, 300)},
            ("run_dir",),
            readonly=True,
            meta=MODEL_APP_META,
        ),
        definition(
            "antigravity_status",
            "Query status and progress of an Antigravity run directory.",
            RUN_PATH,
            ("run_dir",),
            readonly=True,
            meta=MODEL_APP_META,
        ),
        definition(
            "antigravity_cancel",
            "Cancel a running Antigravity subagent task.",
            RUN_PATH,
            ("run_dir",),
            meta=MODEL_APP_META,
        ),
        definition(
            "antigravity_list_sessions",
            "List Antigravity subagent and Desktop sessions in a workspace.",
            {"workdir": OPTIONAL_STRING, "scope": choice(("current", "all")), "limit": integer(1, 200)},
            readonly=True,
            meta=MODEL_APP_META,
        ),
        definition(
            "antigravity_read_session",
            "Read turns and metadata from an Antigravity subagent or Desktop session.",
            {
                "conversation_id": OPTIONAL_STRING,
                "run_dir": OPTIONAL_STRING,
                "workdir": OPTIONAL_STRING,
                "max_turns": integer(1, 100),
                "include_tool_calls": BOOL,
            },
            readonly=True,
            meta=MODEL_APP_META,
        ),
        definition(
            "antigravity_doctor",
            "Inspect Antigravity bridge sidecar, agy CLI, and monitor UI availability.",
            {"refresh": BOOL},
            readonly=True,
            meta=MODEL_APP_META,
        ),
        definition(
            "antigravity_sidebar",
            "Global sidebar view for monitoring Antigravity subagent sessions.",
            PANEL_FIELDS,
            readonly=True,
            title="Antigravity 监控",
            icons=SIDEBAR_ICONS,
            meta=SIDEBAR_META,
        ),
        definition(
            "antigravity_panel",
            "Open the Antigravity subagent monitor panel beside the conversation.",
            PANEL_FIELDS,
            readonly=True,
            title="Antigravity 子 Agent",
            icons=SIDEBAR_ICONS,
            meta=THREAD_PANEL_META,
        ),
        definition(
            "antigravity_panel_data",
            "Read live Antigravity snapshot and session detail for the monitor UI.",
            PANEL_DATA_FIELDS,
            ("action",),
            readonly=True,
            meta=APP_ONLY_UI_META,
        ),
        definition(
            "antigravity_panel_send",
            "Send a follow-up message to an Antigravity subagent from the monitor UI.",
            PANEL_SEND_FIELDS,
            ("prompt",),
            meta=APP_ONLY_UI_META,
        ),
        definition(
            "antigravity_sync_desktop",
            "Show or hide an Antigravity subagent conversation in the Antigravity Desktop sidebar.",
            {
                "conversation_id": STRING,
                "synced": BOOL,
                "run_dir": OPTIONAL_STRING,
            },
            ("conversation_id",),
            meta=MODEL_APP_META,
        ),
        definition(
            "antigravity_set_auto_compact",
            "Toggle global automatic post-turn context compaction for Codex Desktop threads.",
            {
                "enabled": BOOL,
                "threshold_percent": integer(50, 95),
            },
            meta=MODEL_APP_META,
        ),
    )
}


def validate(value: Any, spec: dict[str, Any]) -> None:
    kind = spec["type"]
    if kind == "object":
        if (
            not isinstance(value, dict)
            or (set(value.keys()) - set(spec["properties"].keys()))
            or (set(spec["required"]) - set(value.keys()))
        ):
            raise ValueError("invalid tool argument names or missing required arguments")
        for key, child in value.items():
            validate(child, spec["properties"][key])
    elif kind == "string":
        if (
            not isinstance(value, str)
            or "\0" in value
            or (spec.get("minLength", 0) >= 1 and not value.strip())
            or ("enum" in spec and value not in spec["enum"])
        ):
            raise ValueError("invalid string argument")
    elif kind == "integer":
        if type(value) is not int or not (spec["minimum"] <= value <= spec["maximum"]):
            raise ValueError("integer outside supported range")
    elif kind == "boolean":
        if type(value) is not bool:
            raise ValueError("expected boolean")
    elif kind == "array":
        if not isinstance(value, list) or len(value) > 256:
            raise ValueError("invalid array")
        for item in value:
            validate(item, spec["items"])


def _extract_parent_thread_id(meta: Any) -> str:
    if not isinstance(meta, dict):
        return ""
    for key in ("threadId", "sessionId", "conversationId"):
        val = meta.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


class Service:
    def __init__(self) -> None:
        self.closed = threading.Event()
        self._diag_lock = threading.Lock()
        self._diag_cache: tuple[float, dict[str, Any]] | None = None

    def doctor(self, refresh: bool = False) -> dict[str, Any]:
        with self._diag_lock:
            if not refresh and self._diag_cache and (time.monotonic() - self._diag_cache[0]) < 60:
                return self._diag_cache[1]
            res = run_doctor()
            self._diag_cache = (time.monotonic(), res)
            return res

    def tool(self, name: str, fields: dict[str, Any], meta: Any = None) -> dict[str, Any]:
        validate(fields, TOOLS[name]["inputSchema"])
        if name == "antigravity_doctor":
            return self.doctor(bool(fields.get("refresh", False)))

        cfg, _, _ = load_config()
        ag_cfg = cfg["antigravity"]
        bridge_dir = ag_cfg.get("bridgeDir") or None
        state_dir = ag_cfg.get("stateDir") or None
        parent_thread = _extract_parent_thread_id(meta)

        if name in ("antigravity_run", "antigravity_start"):
            return submit_run(
                workdir=fields["workdir"],
                task=fields["task"],
                backend=fields.get("backend") or "",
                model=fields.get("model") or "",
                effort=fields.get("effort") or "",
                mode=fields.get("mode") or "",
                sandbox=fields.get("sandbox"),
                resume=fields.get("resume") or "",
                project_id=fields.get("project_id") or "",
                lane=fields.get("lane") or "",
                title=fields.get("title") or "",
                timeout=fields.get("timeout"),
                add_dirs=fields.get("add_dirs"),
                parent_thread_id=parent_thread,
                sync_desktop=fields.get("sync_desktop"),
                state_dir=state_dir,
                bridge_dir=bridge_dir,
                wait=(name == "antigravity_run"),
                stop_event=self.closed,
            )

        if name == "antigravity_sync_desktop":
            return set_desktop_sync(
                fields["conversation_id"],
                synced=bool(fields.get("synced", True)),
                run_dir=fields.get("run_dir") or "",
                state_dir=state_dir,
                bridge_dir=bridge_dir,
            )

        if name == "antigravity_set_auto_compact":
            return save_auto_compact_config(
                enabled=fields.get("enabled"),
                threshold_percent=fields.get("threshold_percent"),
            )

        if name == "antigravity_wait":
            return wait_run(fields["run_dir"], timeout_s=fields.get("timeout", 60), stop_event=self.closed)
        if name == "antigravity_status":
            return status_run(fields["run_dir"])
        if name == "antigravity_cancel":
            return cancel_run(fields["run_dir"])

        if name == "antigravity_list_sessions":
            rows = list_antigravity_sessions(
                workdir=fields.get("workdir") or None,
                parent_thread_id=parent_thread,
                scope=fields.get("scope") or "all",
                limit=fields.get("limit", 40),
                state_dir=state_dir,
                bridge_dir=bridge_dir,
            )
            return {"sessions": rows}

        if name == "antigravity_read_session":
            cid = (fields.get("conversation_id") or "").strip()
            rdir = (fields.get("run_dir") or "").strip()
            if not cid and not rdir:
                raise ValueError("provide conversation_id or run_dir")
            return read_session_detail(
                scope="all",
                workdir=fields.get("workdir") or None,
                run_dir=rdir,
                conversation_id=cid,
                max_turns=fields.get("max_turns", 30),
                include_tool_calls=bool(fields.get("include_tool_calls", False)),
                state_dir=state_dir,
                bridge_dir=bridge_dir,
            )

        if name in ("antigravity_sidebar", "antigravity_panel", "antigravity_panel_data"):
            scope = fields.get("scope") or ("all" if name == "antigravity_sidebar" else ("current" if parent_thread else "all"))
            if fields.get("action") == "detail":
                return read_session_detail(
                    scope=scope,
                    parent_thread_id=parent_thread,
                    workdir=fields.get("workdir") or None,
                    run_dir=fields.get("run_dir") or "",
                    conversation_id=fields.get("conversation_id") or "",
                    state_dir=state_dir,
                    bridge_dir=bridge_dir,
                )
            snap = collect_monitor_snapshot(
                scope=scope,
                parent_thread_id=parent_thread,
                workdir=fields.get("workdir") or None,
                search=fields.get("search") or "",
                limit=fields.get("limit", 40),
                state_dir=state_dir,
                bridge_dir=bridge_dir,
            )
            snap["auto_compact"] = cfg["autoCompact"]
            if name == "antigravity_panel_data":
                return snap
            return {"snapshot": snap, "detail": None}

        if name == "antigravity_panel_send":
            cid = (fields.get("conversation_id") or "").strip()
            rdir = (fields.get("run_dir") or "").strip()
            workdir = (fields.get("workdir") or "").strip()
            if not cid and not rdir:
                raise ValueError("select an Antigravity session before sending a follow-up")
            detail = read_session_detail(
                scope="all",
                run_dir=rdir,
                conversation_id=cid,
                state_dir=state_dir,
                bridge_dir=bridge_dir,
            )
            run_info = detail["run"]
            target_cid = cid or str(run_info.get("conversation_id") or "")
            target_workdir = workdir or str(run_info.get("workdir") or "")
            req_backend = str(fields.get("backend") or "").strip().lower()
            if not target_workdir and not (target_cid and req_backend != "cli"):
                raise ValueError("target session has no recorded workdir")
            sub = submit_run(
                workdir=target_workdir,
                task=fields["prompt"],
                backend=fields.get("backend") or "",
                model=fields.get("model") or str(run_info.get("model") or ""),
                effort=fields.get("effort") or "",
                resume=target_cid,
                lane=str(run_info.get("lane") or ""),
                parent_thread_id=parent_thread or str(run_info.get("parent_thread_id") or ""),
                sync_desktop=fields["sync_desktop"] if "sync_desktop" in fields else bool(run_info.get("desktop_synced")),
                state_dir=state_dir,
                bridge_dir=bridge_dir,
                wait=False,
                stop_event=self.closed,
            )
            return {**sub, "ok": True}

        raise ValueError(f"unsupported tool: {name}")

    def call(self, params: dict[str, Any], version: str) -> dict[str, Any]:
        name = params.get("name")
        fields = params.get("arguments")
        if fields is None:
            fields = {}
        meta = params.get("_meta")
        if not isinstance(name, str) or name not in TOOLS:
            raise ValueError("unknown MCP tool")
        try:
            result = self.tool(name, fields, meta=meta)
            failed = result.get("status") in ("error", "failed", "lost", "timeout")
        except (ValueError, TypeError, OSError, RuntimeError) as exc:
            result, failed = {"status": "error", "errors": [str(exc)]}, True
        result = redact(result)
        if name in ("antigravity_panel", "antigravity_sidebar") and not failed and isinstance(result.get("snapshot"), dict):
            text_out = format_panel_summary_text(result["snapshot"])
        else:
            text_out = json.dumps(result, ensure_ascii=False)
        wrapped: dict[str, Any] = {
            "content": [{"type": "text", "text": text_out}],
            "isError": failed,
        }
        if version >= "2025-06-18":
            wrapped["structuredContent"] = result
        return wrapped


def main() -> None:
    logging.basicConfig(stream=sys.stderr)
    lock = threading.Lock()
    service = Service()
    start_auto_compact_watcher(service.closed)
    version = "2025-11-25"
    workers = ThreadPoolExecutor(max_workers=16)
    slots = threading.BoundedSemaphore(16)
    long_slots = threading.BoundedSemaphore(10)

    def send(identifier: Any, *, result: Any = None, error: dict[str, Any] | None = None) -> None:
        body: dict[str, Any] = {"jsonrpc": "2.0", "id": identifier}
        if error is not None:
            body["error"] = error
        else:
            body["result"] = result
        with lock:
            try:
                sys.stdout.buffer.write((json.dumps(body, ensure_ascii=True) + "\n").encode("utf-8"))
                sys.stdout.buffer.flush()
            except BrokenPipeError:
                service.closed.set()

    def invoke(identifier: Any, params: dict[str, Any], protocol: str, longer: bool) -> None:
        try:
            send(identifier, result=service.call(params, protocol))
        except ValueError as exc:
            send(identifier, error={"code": -32602, "message": str(exc)})
        except Exception:
            send(identifier, error={"code": -32603, "message": "Internal error"})
        finally:
            if longer:
                long_slots.release()
            slots.release()

    while raw := sys.stdin.buffer.readline(LINE_LIMIT + 1):
        if len(raw) > LINE_LIMIT:
            while raw and not raw.endswith(b"\n"):
                raw = sys.stdin.buffer.readline(LINE_LIMIT + 1)
            send(None, error={"code": -32700, "message": "Message exceeds limit"})
            continue
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeError):
            send(None, error={"code": -32700, "message": "Parse error"})
            continue
        if not isinstance(data, dict) or data.get("jsonrpc") != "2.0" or not isinstance(data.get("method"), str):
            send(None, error={"code": -32600, "message": "Invalid request"})
            continue
        if "id" not in data:
            continue
        identifier = data["id"]
        method = data["method"]
        params = data.get("params", {})
        if (identifier is not None and type(identifier) not in (int, str)) or not isinstance(params, dict):
            send(
                identifier if type(identifier) in (int, str) else None,
                error={"code": -32602, "message": "Invalid params"},
            )
        elif method == "initialize":
            offered = params.get("protocolVersion")
            version = offered if offered in VERSIONS else "2025-11-25"
            send(
                identifier,
                result={
                    "protocolVersion": version,
                    "capabilities": {
                        "tools": {},
                        "resources": {},
                        "extensions": {"io.modelcontextprotocol/ui": {}},
                    },
                    "serverInfo": {
                        "name": "codex-enhanced-antigravity",
                        "version": VERSION,
                        "icons": SIDEBAR_ICONS,
                    },
                },
            )
        elif method == "ping":
            send(identifier, result={})
        elif method == "tools/list":
            send(identifier, result={"tools": list(TOOLS.values())})
        elif method == "resources/list":
            send(
                identifier,
                result={
                    "resources": [
                        {
                            "uri": PANEL_URI,
                            "name": "Antigravity Subagent Monitor",
                            "description": "Monitor Antigravity subagents and Desktop-synced conversations.",
                            "mimeType": PANEL_MIME,
                        }
                    ]
                },
            )
        elif method == "resources/templates/list":
            send(identifier, result={"resourceTemplates": []})
        elif method == "resources/read":
            uri = params.get("uri")
            if uri != PANEL_URI:
                send(identifier, error={"code": -32002, "message": f"Resource not found: {uri}"})
                continue
            try:
                html = render_monitor_html()
                send(
                    identifier,
                    result={
                        "contents": [
                            {
                                "uri": PANEL_URI,
                                "mimeType": PANEL_MIME,
                                "text": html,
                                "_meta": {
                                    "ui": {"prefersBorder": False},
                                    "openai/ui": {
                                        "availableDisplayModes": ["inline", "fullscreen"],
                                        "preferredDisplayMode": "fullscreen",
                                    },
                                },
                            }
                        ]
                    },
                )
            except Exception:
                send(identifier, error={"code": -32603, "message": "Failed to load MCP App UI resource"})
        elif method == "tools/call":
            longer = params.get("name") in ("antigravity_run", "antigravity_wait")
            if not slots.acquire(blocking=False):
                send(identifier, error={"code": -32000, "message": "MCP server is busy"})
                continue
            if longer and not long_slots.acquire(blocking=False):
                slots.release()
                send(identifier, error={"code": -32000, "message": "Too many concurrent waits"})
                continue
            workers.submit(invoke, identifier, params, version, longer)
        else:
            send(identifier, error={"code": -32601, "message": "Method not found"})

    service.closed.set()
    workers.shutdown()


if __name__ == "__main__":
    main()
