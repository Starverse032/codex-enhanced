"""Read-only Antigravity session reader, transcript parser, and monitor snapshot builder."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import Any

from . import bridge_store
from .config import redact
from .paths import antigravity_config_dir, antigravity_data_roots, plugin_root, runs_dir

VALID_CONV_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{3,160}$")
TERMINAL_STATUSES = frozenset({"ok", "failed", "timeout", "cancelled", "lost", "error"})
PANEL_HTML_CACHE: dict[str, tuple[tuple[int, int], str]] = {}

_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*([\s\S]*?)\s*</USER_REQUEST>")
_META_TAIL_RE = re.compile(r"\n*(?:<ADDITIONAL_METADATA>|<USER_SETTINGS_CHANGE>)[\s\S]*$")


def to_epoch_seconds(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        if num > 1e12:
            return num / 1000.0
        return num if num > 0 else None
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(text).timestamp()
        except ValueError:
            return None
    return None


def short_text(value: str | None, limit: int = 200) -> str:
    if not value or not isinstance(value, str):
        return ""
    collapsed = re.sub(r"\s+", " ", value).strip()
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: max(0, limit - 1)] + "…"


def clip_text(value: str | None, limit: int = 12000) -> str:
    if not value or not isinstance(value, str):
        return ""
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 16)] + "\n...[truncated]"


def clean_user_prompt(raw: str | None) -> str:
    if not raw or not isinstance(raw, str):
        return ""
    text = raw.strip()
    m = _USER_REQ_RE.search(text)
    if m:
        return m.group(1).strip()
    return _META_TAIL_RE.sub("", text).strip()


def safe_read_json(path: Path, default: Any = None) -> Any:
    try:
        if not path.is_file() or path.stat().st_size > 4 * 1024 * 1024:
            return default
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def safe_read_text(path: Path, *, max_bytes: int = 65536) -> str:
    try:
        if not path.is_file():
            return ""
        with path.open("rb") as fh:
            return fh.read(max_bytes).decode("utf-8", "replace")
    except OSError:
        return ""


def find_transcript_file(conversation_id: str, roots: list[Path] | None = None) -> Path | None:
    cid = str(conversation_id or "").strip()
    if not cid or not VALID_CONV_ID.fullmatch(cid):
        return None
    for root in (roots if roots is not None else antigravity_data_roots()):
        candidate = root / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
        if candidate.is_file():
            return candidate
    return None


def parse_antigravity_transcript(
    conversation_id: str,
    *,
    roots: list[Path] | None = None,
    max_turns: int = 30,
    include_tool_calls: bool = False,
) -> dict[str, Any]:
    """Read-only parser for Antigravity brain/<id>/.system_generated/logs/transcript.jsonl."""
    path = find_transcript_file(conversation_id, roots=roots)
    if path is None:
        return {"found": False, "conversation_id": conversation_id, "turns": [], "model": "", "status": "unknown"}

    turns: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    last_model = ""
    last_status = "ok"
    total_usage: dict[str, int] = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0}

    def ensure_turn(ts: float | None) -> dict[str, Any]:
        nonlocal current
        if current is None:
            current = {
                "id": f"turn-{len(turns) + 1}",
                "source": "antigravity-desktop",
                "status": "ok",
                "active": False,
                "user_prompt": "",
                "prompt_timestamp": ts,
                "steps": [],
                "reasoning": "",
                "assistant_reply": "",
                "reply_timestamp": ts,
                "errors": [],
            }
            turns.append(current)
        return current

    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for idx, line in enumerate(fh):
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(item, dict):
                    continue
                etype = str(item.get("type") or "").upper()
                ts = to_epoch_seconds(item.get("created_at"))
                status_raw = str(item.get("status") or "").upper()

                if etype == "USER_INPUT":
                    prompt = clean_user_prompt(item.get("content"))
                    current = {
                        "id": f"step-{item.get('step_index', idx)}",
                        "source": "antigravity-desktop",
                        "status": "running" if status_raw == "RUNNING" else "ok",
                        "active": status_raw == "RUNNING",
                        "user_prompt": clip_text(prompt, 12000),
                        "prompt_timestamp": ts,
                        "steps": [],
                        "reasoning": "",
                        "assistant_reply": "",
                        "reply_timestamp": ts,
                        "errors": [],
                    }
                    turns.append(current)
                elif etype == "PLANNER_RESPONSE":
                    t = ensure_turn(ts)
                    model = str(item.get("model") or "").strip()
                    if model:
                        last_model = model
                    for k in ("input_tokens", "output_tokens", "cache_read_tokens"):
                        val = item.get(k)
                        if isinstance(val, int) and val >= 0:
                            total_usage[k] += val
                    thinking = str(item.get("thinking") or "").strip()
                    if thinking:
                        t["reasoning"] = short_text(thinking, 320)
                    content = str(item.get("content") or "").strip()
                    if content:
                        t["assistant_reply"] = clip_text(content, 16000)
                        t["reply_timestamp"] = ts or t["reply_timestamp"]
                    tcalls = item.get("tool_calls")
                    if include_tool_calls and isinstance(tcalls, list):
                        for tc_idx, tc in enumerate(tcalls):
                            if not isinstance(tc, dict):
                                continue
                            tname = str(tc.get("name") or "tool")
                            raw_args = json.dumps(tc.get("args") or {}, ensure_ascii=False)
                            t["steps"].append({
                                "id": f"tc-{idx}-{tc_idx}",
                                "kind": "command" if tname == "run_command" else "tool",
                                "name": tname,
                                "summary": short_text(raw_args, 140),
                                "input": clip_text(raw_args, 1000),
                                "output": "",
                                "status": "completed",
                            })
                    if status_raw == "RUNNING":
                        t["active"] = True
                        t["status"] = "running"
                        last_status = "running"
                    else:
                        t["active"] = False
                        t["status"] = "ok"
                        last_status = "ok"
                elif etype in ("ERROR", "TOOL_ERROR") and current is not None:
                    err = str(item.get("content") or item.get("error") or "").strip()
                    if err:
                        current["errors"].append(short_text(err, 300))
                        current["status"] = "failed"
                        last_status = "failed"
    except OSError:
        return {"found": False, "conversation_id": conversation_id, "turns": [], "model": "", "status": "unknown"}

    bounded = turns[-max(1, min(int(max_turns or 30), 100)) :]
    return {
        "found": True,
        "conversation_id": conversation_id,
        "transcript_path": str(path),
        "model": last_model,
        "status": last_status,
        "usage": total_usage,
        "total_turns": len(turns),
        "turns": bounded,
    }


def parse_stream_events_turn(run_dir: Path, req: dict, res: dict) -> dict[str, Any]:
    """Parse agy -p --output-format stream-json events.jsonl for one run_dir."""
    events_path = run_dir / "events.jsonl"
    steps_by_id: dict[str, dict[str, Any]] = {}
    step_order: list[str] = []
    reply_chunks: list[str] = []
    errors: list[str] = []
    conv_id = str(res.get("conversation_id") or req.get("conversation_id") or "")

    if events_path.is_file():
        try:
            with events_path.open("r", encoding="utf-8", errors="replace") as fh:
                for idx, line in enumerate(fh):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(ev, dict):
                        continue
                    etype = ev.get("event")
                    if etype == "init" and ev.get("conversation_id"):
                        conv_id = str(ev["conversation_id"])
                    elif etype == "step_update":
                        su = ev.get("step_update") or {}
                        if su.get("conversation_id"):
                            conv_id = str(su["conversation_id"])
                        stype = str(su.get("step_type") or "")
                        state = str(su.get("state") or "")
                        if stype == "agent_response" and isinstance(su.get("text_delta"), str):
                            reply_chunks.append(su["text_delta"])
                        elif stype == "tool":
                            sid = f"step-{su.get('step_index', idx)}"
                            tinfo = su.get("tool_info") or {}
                            tname = str(su.get("tool_name") or tinfo.get("name") or "tool")
                            params = tinfo.get("parameters")
                            raw_in = json.dumps(params, ensure_ascii=False) if isinstance(params, dict) else str(params or "")
                            out_txt = str(tinfo.get("output") or "")
                            err_obj = tinfo.get("error")
                            if isinstance(err_obj, dict) and err_obj.get("message"):
                                out_txt = str(err_obj["message"])
                            steps_by_id[sid] = {
                                "id": sid,
                                "kind": "command" if tname == "run_command" else "tool",
                                "name": tname,
                                "summary": short_text(raw_in, 140),
                                "input": clip_text(raw_in, 1000),
                                "output": clip_text(out_txt, 1400),
                                "status": "completed" if state == "DONE" else "running",
                            }
                            if sid not in step_order:
                                step_order.append(sid)
                    elif etype == "result":
                        r = ev.get("result") or {}
                        if r.get("error"):
                            errors.append(str(r["error"]))
        except OSError:
            pass

    prompt_txt = safe_read_text(run_dir / "prompt.md", max_bytes=16384) or str(req.get("task") or "")
    last_msg = str(res.get("final_message") or "") or safe_read_text(run_dir / "last-message.md", max_bytes=32768) or "".join(reply_chunks)
    status = str(res.get("status") or "unknown")
    active = status not in TERMINAL_STATUSES
    return {
        "id": str(res.get("run_id") or run_dir.name),
        "run_id": str(res.get("run_id") or run_dir.name),
        "run_dir": str(run_dir),
        "conversation_id": conv_id,
        "source": str(req.get("backend") or "agy-cli"),
        "lane": str(req.get("lane") or ""),
        "status": status,
        "active": active,
        "user_prompt": clip_text(prompt_txt, 12000),
        "prompt_timestamp": to_epoch_seconds(req.get("created_at")),
        "steps": [steps_by_id[k] for k in step_order[-60:]],
        "reasoning": "",
        "assistant_reply": clip_text(last_msg, 16000),
        "reply_timestamp": to_epoch_seconds(res.get("updated_at")) or to_epoch_seconds(req.get("created_at")),
        "changed_files": list(res.get("changed_files") or [])[:50],
        "errors": (list(res.get("errors") or []) + errors)[:8],
    }


def _load_local_runs(state_dir: Path | None = None) -> list[dict[str, Any]]:
    root = runs_dir(state_dir)
    if not root.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    for item in sorted(root.iterdir(), reverse=True):
        if not item.is_dir():
            continue
        req = safe_read_json(item / "request.json", {})
        res = safe_read_json(item / "result.json", {})
        if not isinstance(req, dict) or not isinstance(res, dict) or not res.get("run_id"):
            continue
        prog = safe_read_json(item / "progress.json", {})
        if not isinstance(prog, dict):
            prog = {}
        entries.append({"run_dir": item, "request": req, "result": res, "progress": prog})
    return entries


def _compute_dot(item: dict[str, Any]) -> tuple[str, str]:
    if item.get("active"):
        hint = item.get("recent_action") or item.get("phase") or "运行中"
        return "running", f"运行中 · {hint}"
    status = str(item.get("status") or "")
    if status in ("failed", "error", "timeout", "lost"):
        return "error", f"异常状态: {status}"
    if status == "ok" and (time.time() - float(item.get("updated_at") or 0)) < 1800:
        return "new", "桌面端已同步" if item.get("desktop_synced") else "刚刚完成"
    return "none", "桌面端已同步" if item.get("desktop_synced") else ("已完成" if status == "ok" else status)


def _summarize_run(entry: dict[str, Any], *, bridge_dir: str | Path | None = None) -> dict[str, Any]:
    rdir: Path = entry["run_dir"]
    req = entry["request"]
    res = entry["result"]
    prog = entry["progress"]
    conv_id = str(res.get("conversation_id") or prog.get("conversation_id") or req.get("conversation_id") or "")
    status = str(res.get("status") or "unknown")
    active = status not in TERMINAL_STATUSES
    created_at = to_epoch_seconds(req.get("created_at")) or rdir.stat().st_mtime
    updated_at = to_epoch_seconds(prog.get("updated_at")) or to_epoch_seconds(res.get("updated_at")) or created_at
    if active:
        duration_s = round(max(0.0, time.time() - created_at), 1)
    else:
        duration_s = float(res.get("duration_s") or 0.0)
    prompt_head = safe_read_text(rdir / "prompt.md", max_bytes=2048) or str(req.get("task") or "")
    title = str(req.get("title") or "").strip() or short_text(prompt_head, 72) or str(res.get("run_id") or rdir.name)[:12]
    last_msg = str(res.get("final_message") or "") or safe_read_text(rdir / "last-message.md", max_bytes=1200)
    backend = str(res.get("backend") or req.get("backend") or "agy-cli")
    if isinstance(res.get("desktop_synced"), bool):
        desktop_synced = res["desktop_synced"]
    elif isinstance(req.get("sync_desktop"), bool):
        desktop_synced = req["sync_desktop"] and backend == "desktop-sidecar"
    else:
        desktop_synced = False
    workdir = str(req.get("workdir") or "")
    project_id = str(res.get("project_id") or req.get("project_id") or "")
    if not project_id and workdir:
        project_id = bridge_store.match_antigravity_project_id(workdir, antigravity_config_dir(), explicit_dir=bridge_dir)
    out = {
        "run_id": str(res["run_id"]),
        "run_dir": str(rdir),
        "conversation_id": conv_id,
        "parent_thread_id": str(req.get("parent_thread_id") or ""),
        "display_title": title,
        "status": status,
        "active": active,
        "phase": short_text(str(prog.get("phase") or status), 80),
        "recent_action": short_text(str(prog.get("recent_action") or ""), 160),
        "completed_tool_count": int(prog.get("completed_tool_count") or 0),
        "lane": str(req.get("lane") or ""),
        "workdir": workdir,
        "workspace_key": bridge_store.normalize_workspace_key(workdir),
        "backend": backend,
        "desktop_synced": desktop_synced,
        "model": str(req.get("model") or res.get("model") or ""),
        "effort": str(req.get("effort") or ""),
        "project_id": project_id,
        "created_at": created_at,
        "updated_at": updated_at,
        "duration_s": duration_s,
        "last_message_preview": short_text(last_msg, 220),
        "changed_files": list(res.get("changed_files") or [])[:50],
        "errors": list(res.get("errors") or [])[:8],
    }
    out["dot_state"], out["dot_hint"] = _compute_dot(out)
    return out


def _enrich_from_transcript(
    item: dict[str, Any],
    *,
    roots: list[Path] | None = None,
) -> dict[str, Any]:
    cid = str(item.get("conversation_id") or "").strip()
    if not cid:
        return item
    parsed = parse_antigravity_transcript(cid, roots=roots, max_turns=40, include_tool_calls=False)
    if not parsed.get("found"):
        return item

    turns = parsed.get("turns") or []
    first_prompt = ""
    last_reply = ""
    last_turn_active = False
    max_ts = 0.0
    min_ts = 0.0
    for turn in turns:
        if not first_prompt and str(turn.get("user_prompt") or "").strip():
            first_prompt = str(turn["user_prompt"]).strip()
        if str(turn.get("assistant_reply") or "").strip():
            last_reply = str(turn["assistant_reply"]).strip()
        for key in ("prompt_timestamp", "reply_timestamp"):
            ts_val = to_epoch_seconds(turn.get(key))
            if ts_val:
                min_ts = ts_val if not min_ts else min(min_ts, ts_val)
                max_ts = max(max_ts, ts_val)
    if turns:
        last_turn_active = bool(turns[-1].get("active"))

    if (not item.get("display_title") or item.get("display_title") == cid[:12]) and first_prompt:
        item["display_title"] = short_text(first_prompt, 72)
    if not item.get("model") and parsed.get("model"):
        item["model"] = str(parsed["model"])
    if not item.get("last_message_preview") and last_reply:
        item["last_message_preview"] = short_text(last_reply, 220)
    if item.get("backend") == "antigravity-host" and item.get("status") == "running":
        pstatus = str(parsed.get("status") or "")
        if pstatus in TERMINAL_STATUSES or (last_reply and not last_turn_active):
            item["status"] = pstatus if pstatus in TERMINAL_STATUSES else "ok"
            item["active"] = False
            item["phase"] = item["status"]
    if not float(item.get("created_at") or 0) and min_ts:
        item["created_at"] = min_ts
    if max_ts and max_ts > float(item.get("updated_at") or 0):
        item["updated_at"] = max_ts

    tpath_raw = parsed.get("transcript_path")
    if tpath_raw and not float(item.get("updated_at") or 0):
        try:
            st = Path(tpath_raw).stat()
            item["updated_at"] = st.st_mtime
            if not float(item.get("created_at") or 0):
                item["created_at"] = st.st_ctime
        except OSError:
            pass

    item["dot_state"], item["dot_hint"] = _compute_dot(item)
    return item


_HEX_RUN_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def _norm_run_dir(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        return os.path.normcase(str(Path(text).expanduser().resolve()))
    except OSError:
        return os.path.normcase(text)


def list_antigravity_sessions(
    *,
    workdir: str | None = None,
    parent_thread_id: str | None = None,
    scope: str = "all",
    limit: int = 40,
    state_dir: str | Path | None = None,
    bridge_dir: str | Path | None = None,
) -> list[dict[str, Any]]:
    target_wkey = bridge_store.normalize_workspace_key(workdir) if workdir else ""
    target_parent = str(parent_thread_id or "").strip()
    entries = _load_local_runs(Path(state_dir) if state_dir else None)

    by_group: dict[str, list[dict[str, Any]]] = {}
    seen_cids: set[str] = set()
    seen_run_dirs: set[str] = set()
    for entry in entries:
        summary = _summarize_run(entry, bridge_dir=bridge_dir)
        if scope == "current":
            if not target_parent or summary["parent_thread_id"] != target_parent:
                continue
        if target_wkey and summary["workspace_key"] != target_wkey:
            continue
        cid = summary["conversation_id"]
        if cid:
            seen_cids.add(cid)
        nrdir = _norm_run_dir(summary["run_dir"])
        if nrdir:
            seen_run_dirs.add(nrdir)
        gkey = cid or summary["run_dir"]
        by_group.setdefault(gkey, []).append(summary)

    sessions: list[dict[str, Any]] = []
    for members in by_group.values():
        members.sort(key=lambda item: (item["active"], item["updated_at"]), reverse=True)
        rep = dict(members[0])
        rep["run_count"] = len(members)
        rep["created_at"] = min(m["created_at"] for m in members)
        sessions.append(rep)

    # Also merge Antigravity sessions recorded in shared bridge_store
    bridge_rows = bridge_store.list_sessions(
        host="antigravity",
        workspace_key=target_wkey or None,
        parent_host="codex" if scope == "current" else None,
        parent_session_id=target_parent if (scope == "current" and target_parent) else None,
        limit=limit,
        explicit_dir=bridge_dir,
    )
    bridge_real_by_rdir = {
        _norm_run_dir(row.get("run_dir") or "")
        for row in bridge_rows
        if row.get("run_dir") and not _HEX_RUN_ID_RE.fullmatch(str(row.get("session_id") or ""))
    }
    for row in bridge_rows:
        cid = str(row.get("session_id") or "").strip()
        if not cid or cid in seen_cids:
            continue
        if scope == "current" and (not target_parent or row.get("parent_session_id") != target_parent):
            continue
        nrdir = _norm_run_dir(row.get("run_dir") or "")
        if nrdir and nrdir in seen_run_dirs:
            continue
        if nrdir and _HEX_RUN_ID_RE.fullmatch(cid):
            continue
        if nrdir and cid in bridge_real_by_rdir:
            continue
        seen_cids.add(cid)
        if nrdir:
            seen_run_dirs.add(nrdir)
        row_backend = str(row.get("backend") or "antigravity-host")
        item = {
            "run_id": cid,
            "run_dir": row.get("run_dir") or "",
            "conversation_id": cid,
            "parent_thread_id": row.get("parent_session_id") or "",
            "display_title": row.get("title") or cid[:12],
            "status": row.get("status") or "ok",
            "active": row.get("status") == "running",
            "phase": row.get("status") or "ok",
            "recent_action": "",
            "completed_tool_count": 0,
            "lane": row.get("lane") or "",
            "workdir": row.get("workdir") or "",
            "workspace_key": row.get("workspace_key") or "",
            "backend": row_backend,
            "desktop_synced": row_backend in ("antigravity-host", "antigravity-desktop"),
            "model": row.get("model") or "",
            "effort": "",
            "project_id": "",
            "created_at": float(row.get("created_at") or 0),
            "updated_at": float(row.get("updated_at") or 0),
            "duration_s": 0.0,
            "last_message_preview": "",
            "changed_files": [],
            "errors": [],
            "run_count": 1,
        }
        item["dot_state"], item["dot_hint"] = _compute_dot(item)
        sessions.append(_enrich_from_transcript(item))

    if scope == "all" and not target_wkey:
        candidates: list[tuple[float, str, Path]] = []
        for root in antigravity_data_roots():
            brain_dir = root / "brain"
            if not brain_dir.is_dir():
                continue
            try:
                for cdir in brain_dir.iterdir():
                    if not cdir.is_dir() or cdir.name in seen_cids or not VALID_CONV_ID.fullmatch(cdir.name):
                        continue
                    tfile = cdir / ".system_generated" / "logs" / "transcript.jsonl"
                    if not tfile.is_file():
                        continue
                    try:
                        st = tfile.stat()
                        candidates.append((st.st_mtime, cdir.name, tfile))
                    except OSError:
                        continue
            except OSError:
                continue
        candidates.sort(key=lambda entry: entry[0], reverse=True)
        for mtime, cid, tfile in candidates[: max(1, min(int(limit or 40), 200))]:
            if cid in seen_cids:
                continue
            seen_cids.add(cid)
            try:
                ctime = tfile.stat().st_ctime
            except OSError:
                ctime = mtime
            item = {
                "run_id": cid,
                "run_dir": "",
                "conversation_id": cid,
                "parent_thread_id": "",
                "display_title": cid[:12],
                "status": "ok",
                "active": False,
                "phase": "ok",
                "recent_action": "",
                "completed_tool_count": 0,
                "lane": "",
                "workdir": "",
                "workspace_key": "",
                "backend": "antigravity-desktop",
                "desktop_synced": True,
                "model": "",
                "effort": "",
                "project_id": "",
                "created_at": float(ctime or 0),
                "updated_at": float(mtime or 0),
                "duration_s": 0.0,
                "last_message_preview": "",
                "changed_files": [],
                "errors": [],
                "run_count": 1,
            }
            item["dot_state"], item["dot_hint"] = _compute_dot(item)
            sessions.append(_enrich_from_transcript(item))

    sessions.sort(key=lambda s: (not s["active"], -float(s["updated_at"] or 0)))
    return sessions[: max(1, min(int(limit or 40), 200))]


def collect_monitor_snapshot(
    *,
    scope: str = "current",
    parent_thread_id: str = "",
    workdir: str | None = None,
    search: str = "",
    limit: int = 40,
    state_dir: str | Path | None = None,
    bridge_dir: str | Path | None = None,
) -> dict[str, Any]:
    effective_scope = "all" if scope == "all" else "current"
    sessions = list_antigravity_sessions(
        workdir=workdir,
        parent_thread_id=parent_thread_id,
        scope=effective_scope,
        limit=limit,
        state_dir=state_dir,
        bridge_dir=bridge_dir,
    )
    wanted = search.strip().casefold()
    if wanted:
        sessions = [
            s for s in sessions
            if wanted in " ".join(
                str(s.get(k) or "") for k in ("display_title", "conversation_id", "run_id", "lane", "workdir", "status")
            ).casefold()
        ]
    sidecar_hb = bridge_store.read_heartbeat("antigravity-desktop-sidecar", explicit_dir=bridge_dir)
    all_count = len(list_antigravity_sessions(scope="all", limit=200, state_dir=state_dir, bridge_dir=bridge_dir))
    current_count = (
        len(list_antigravity_sessions(scope="current", parent_thread_id=parent_thread_id, limit=200, state_dir=state_dir, bridge_dir=bridge_dir))
        if parent_thread_id else 0
    )
    return redact({
        "generated_at": time.time(),
        "scope": effective_scope,
        "active_thread_id": parent_thread_id,
        "sidecar_alive": bool(sidecar_hb and sidecar_hb.get("alive")),
        "sidecar_capabilities": (sidecar_hb or {}).get("capabilities") or {},
        "counts": {
            "active_runs": sum(1 for s in sessions if s["active"]),
            "current_subagents": current_count,
            "all_subagents": all_count,
            "visible_subagents": len(sessions),
            "desktop_synced": sum(1 for s in sessions if s.get("desktop_synced")),
        },
        "runs": sessions,
    })


def read_session_detail(
    *,
    scope: str = "current",
    parent_thread_id: str = "",
    workdir: str | None = None,
    run_dir: str = "",
    conversation_id: str = "",
    max_turns: int = 50,
    include_tool_calls: bool = True,
    state_dir: str | Path | None = None,
    bridge_dir: str | Path | None = None,
) -> dict[str, Any]:
    cid = str(conversation_id or "").strip()
    rdir_str = str(run_dir or "").strip()
    entries = _load_local_runs(Path(state_dir) if state_dir else None)

    matched_entries: list[dict[str, Any]] = []
    if rdir_str:
        resolved = str(Path(rdir_str).expanduser().resolve())
        matched_entries = [e for e in entries if str(e["run_dir"]) == resolved]
        if matched_entries and not cid:
            cid = str(matched_entries[0]["result"].get("conversation_id") or "")
    if not matched_entries and cid:
        matched_entries = [
            e for e in entries
            if str(e["result"].get("conversation_id") or e["request"].get("conversation_id") or "") == cid
        ]

    turns: list[dict[str, Any]] = []
    seen_prompts: set[str] = set()
    summary: dict[str, Any] | None = None
    changed_files: list[str] = []

    if matched_entries:
        matched_entries.sort(key=lambda e: to_epoch_seconds(e["request"].get("created_at")) or 0.0)
        summary = _summarize_run(matched_entries[-1], bridge_dir=bridge_dir)
        for e in matched_entries:
            t = parse_stream_events_turn(e["run_dir"], e["request"], e["result"])
            turns.append(t)
            if t.get("user_prompt"):
                seen_prompts.add(t["user_prompt"].strip())
            for cf in t.get("changed_files") or []:
                if cf not in changed_files:
                    changed_files.append(cf)

    transcript = parse_antigravity_transcript(cid, max_turns=max_turns, include_tool_calls=include_tool_calls) if cid else {"found": False, "turns": []}
    if transcript.get("found"):
        for t in transcript["turns"]:
            up = (t.get("user_prompt") or "").strip()
            if up and up in seen_prompts:
                # Prefer transcript steps/thinking if local CLI turn has empty steps
                for existing in turns:
                    if existing.get("user_prompt", "").strip() == up and not existing.get("steps") and t.get("steps"):
                        existing["steps"] = t["steps"]
                continue
            turns.append(t)

    if summary is None:
        b_sess = bridge_store.get_session("antigravity", cid, explicit_dir=bridge_dir) if cid else None
        if not b_sess and not transcript.get("found"):
            raise ValueError("Antigravity session not found")
        summary = {
            "run_id": cid,
            "run_dir": (b_sess or {}).get("run_dir") or "",
            "conversation_id": cid,
            "parent_thread_id": (b_sess or {}).get("parent_session_id") or "",
            "display_title": (b_sess or {}).get("title") or (turns[0]["user_prompt"][:60] if turns else cid[:12]),
            "status": transcript.get("status") or (b_sess or {}).get("status") or "ok",
            "active": (transcript.get("status") == "running"),
            "lane": (b_sess or {}).get("lane") or "",
            "workdir": (b_sess or {}).get("workdir") or (workdir or ""),
            "backend": (b_sess or {}).get("backend") or "antigravity-desktop",
            "desktop_synced": True,
            "model": transcript.get("model") or (b_sess or {}).get("model") or "",
            "effort": "",
            "created_at": (b_sess or {}).get("created_at") or (turns[0].get("prompt_timestamp") if turns else time.time()),
            "updated_at": (b_sess or {}).get("updated_at") or time.time(),
            "duration_s": 0.0,
            "changed_files": changed_files,
            "errors": [],
        }
        summary["dot_state"], summary["dot_hint"] = _compute_dot(summary)

    if scope == "current" and parent_thread_id and summary.get("parent_thread_id") and summary["parent_thread_id"] != parent_thread_id:
        raise ValueError("session belongs to a different Codex thread")
    if workdir and summary.get("workdir"):
        if bridge_store.normalize_workspace_key(workdir) != bridge_store.normalize_workspace_key(summary["workdir"]):
            raise ValueError("session belongs to a different workspace")

    turns.sort(key=lambda item: float(item.get("prompt_timestamp") or item.get("reply_timestamp") or 0.0))
    return redact({
        "generated_at": time.time(),
        "run": summary,
        "turns": turns[-max(1, min(int(max_turns or 50), 100)) :],
        "changed_files": changed_files[:50],
        "transcript_found": bool(transcript.get("found")),
        "usage": transcript.get("usage") or {},
    })


def _wrap_vendored_sdk(sdk_js: str) -> str:
    match = re.search(r"\bexport\s*\{([^}]+)\}\s*;?\s*$", sdk_js)
    if not match:
        raise ValueError("vendored SDK is missing expected export clause")
    pairs = []
    for raw in match.group(1).split(","):
        part = raw.strip()
        if not part:
            continue
        if " as " in part:
            local, public = (token.strip() for token in part.split(" as ", 1))
        else:
            local = public = part
        pairs.append(f"{json.dumps(public)}:{local}")
    body = sdk_js[: match.start()]
    return f"window.__MCP_EXT_APPS__=(function(){{\n{body}\nreturn {{{','.join(pairs)}}};\n}})();"


def render_monitor_html(root: Path | None = None) -> str:
    base = (root or plugin_root()).resolve()
    html_path = base / "assets" / "panel.html"
    sdk_path = base / "assets" / "vendor" / "ext-apps.min.js"
    if not html_path.is_file() or not sdk_path.is_file():
        raise FileNotFoundError("MCP App assets/panel.html or assets/vendor/ext-apps.min.js is missing")
    key = str(base)
    stamp = (html_path.stat().st_mtime_ns, sdk_path.stat().st_mtime_ns)
    cached = PANEL_HTML_CACHE.get(key)
    if cached and cached[0] == stamp:
        return cached[1]
    template = html_path.read_text(encoding="utf-8")
    sdk_js = sdk_path.read_text(encoding="utf-8")
    if "</script" in sdk_js.lower():
        raise ValueError("vendored SDK contains unsafe closing script tag")
    marker = "<!--__EXT_APPS_SDK__-->"
    if marker not in template:
        raise ValueError("panel.html is missing SDK insertion marker")
    wrapped = _wrap_vendored_sdk(sdk_js)
    assembled = template.replace(marker, f'<script id="ext-apps-sdk">\n{wrapped}\n</script>', 1)
    PANEL_HTML_CACHE[key] = (stamp, assembled)
    return assembled


def format_panel_summary_text(snapshot: dict[str, Any]) -> str:
    rows = snapshot.get("runs") or []
    view = "全部子任务" if snapshot.get("scope") == "all" else "当前会话"
    sync_label = "Desktop Sidecar 在线" if snapshot.get("sidecar_alive") else "agy CLI 模式"
    lines = [f"Antigravity 子 Agent [{view}] · {len(rows)} 项 · {sync_label}"]
    for row in rows[:12]:
        lines.append(f"- {row.get('status')} · {row.get('backend')} · {row.get('display_title', '')}")
    return "\n".join(lines)
