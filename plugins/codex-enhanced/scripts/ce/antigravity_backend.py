"""Dual official Antigravity runner: Antigravity Desktop Sidecar + official agy CLI."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import Any
import uuid

from . import bridge_store
from .antigravity_sessions import (
    TERMINAL_STATUSES,
    VALID_CONV_ID,
    parse_antigravity_transcript,
    safe_read_json,
    short_text,
)
from .config import load_config, redact
from .paths import antigravity_config_dir, runs_dir


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def find_agy_binary(explicit: str = "") -> Path:
    raw = (explicit or os.environ.get("AGY_BIN") or "").strip()
    if raw:
        cand = Path(raw).expanduser().resolve()
        if cand.is_file():
            return cand
        raise ValueError(f"Antigravity CLI binary not found: {cand}")
    found = shutil.which("agy")
    if found:
        return Path(found).resolve()
    candidates = [
        Path.home() / ".local" / "bin" / ("agy.exe" if os.name == "nt" else "agy"),
        Path.home() / "AppData" / "Local" / "Programs" / "antigravity" / "agy.exe",
        Path.home() / "AppData" / "Local" / "Programs" / "antigravity" / "resources" / "bin" / "agy.exe",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    raise ValueError("Antigravity CLI (agy) not found in PATH or AGY_BIN")


def probe_agy(executable: Path | None = None) -> str:
    exe = executable or find_agy_binary()
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "capture_output": True,
        "timeout": 8,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run([str(exe), "--version"], **kwargs)
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()[:300]
        raise ValueError(f"agy --version failed (exit {proc.returncode}): {detail}")
    return proc.stdout.decode("utf-8", "replace").strip()


def _git_status_map(workdir: Path) -> dict[str, str]:
    try:
        kwargs: dict[str, Any] = {
            "cwd": str(workdir),
            "stdin": subprocess.DEVNULL,
            "capture_output": True,
            "timeout": 5,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(["git", "status", "--porcelain"], **kwargs)
        if proc.returncode != 0:
            return {}
        out: dict[str, str] = {}
        for line in proc.stdout.decode("utf-8", "replace").splitlines():
            if len(line) >= 4:
                out[line[3:].strip()] = line[:2]
        return out
    except (OSError, subprocess.TimeoutExpired):
        return {}


def build_agy_command(req: dict[str, Any], *, executable: Path | None = None) -> list[str]:
    exe = executable or find_agy_binary(req.get("agy_path", ""))
    cmd = [str(exe), "--input-format", "stream-json", "--output-format", "stream-json"]
    if req.get("resume"):
        cmd.extend(["--conversation", str(req["resume"])])
    if req.get("project_id"):
        cmd.extend(["--project", str(req["project_id"])])
    if req.get("model"):
        cmd.extend(["--model", str(req["model"])])
    if req.get("effort"):
        cmd.extend(["--effort", str(req["effort"])])
    if req.get("mode"):
        cmd.extend(["--mode", str(req["mode"])])
    if req.get("sandbox"):
        cmd.append("--sandbox")
    for add_dir in req.get("add_dirs") or []:
        cmd.extend(["--add-dir", str(add_dir)])
    if req.get("timeout_s"):
        cmd.extend(["--print-timeout", f"{int(req['timeout_s'])}s"])
    return cmd


def _resolve_backend(requested: str, bridge_dir: str | None) -> str:
    choice = (requested or "auto").strip().lower()
    if choice not in ("auto", "desktop", "cli"):
        raise ValueError(f"unsupported backend: {requested}")
    sidecar_ok = bridge_store.is_sidecar_alive(explicit_dir=bridge_dir)
    if choice == "desktop":
        if not sidecar_ok:
            raise ValueError(
                "Antigravity Desktop Bridge Sidecar is not alive; enable antigravity-efficiency/bridge in Antigravity Desktop or use backend='cli'"
            )
        return "desktop-sidecar"
    if choice == "cli":
        return "agy-cli"
    return "desktop-sidecar" if sidecar_ok else "agy-cli"


def _sync_bridge(req: dict[str, Any], res: dict[str, Any], bridge_dir: str | None) -> None:
    try:
        workdir = str(req.get("workdir") or "")
        conv_id = str(res.get("conversation_id") or req.get("resume") or "").strip()
        project_id = str(res.get("project_id") or req.get("project_id") or "")
        if workdir:
            bridge_store.upsert_project(
                workdir,
                antigravity_project_id=project_id,
                explicit_dir=bridge_dir,
            )
        if conv_id:
            bridge_store.upsert_session(
                "antigravity",
                conv_id,
                parent_host="codex" if req.get("parent_thread_id") else "",
                parent_session_id=str(req.get("parent_thread_id") or ""),
                workdir=workdir,
                lane=str(req.get("lane") or ""),
                title=str(req.get("title") or short_text(req.get("task"), 72)),
                status=str(res.get("status") or ""),
                backend=str(res.get("backend") or req.get("resolved_backend") or ""),
                run_dir=str(req.get("run_dir") or ""),
                model=str(res.get("model") or req.get("model") or ""),
                explicit_dir=bridge_dir,
            )
    except Exception:
        pass


def _write_progress(
    run_dir: Path,
    *,
    conversation_id: str = "",
    phase: str = "",
    recent_action: str = "",
    completed_tool_count: int = 0,
) -> None:
    _atomic_write_json(
        run_dir / "progress.json",
        {
            "conversation_id": conversation_id,
            "phase": phase,
            "recent_action": short_text(recent_action, 160),
            "completed_tool_count": completed_tool_count,
            "updated_at": time.time(),
        },
    )


def _execute_desktop_sidecar(run_dir: Path, req: dict[str, Any]) -> dict[str, Any]:
    started = time.monotonic()
    bridge_dir = req.get("bridge_dir") or None
    resume_id = str(req.get("resume") or "").strip()
    workdir_str = str(req.get("workdir") or "").strip()
    before_git = _git_status_map(Path(workdir_str)) if workdir_str else {}
    before_transcript = (
        parse_antigravity_transcript(resume_id, max_turns=200, include_tool_calls=False)
        if resume_id
        else {}
    )
    before_turns = before_transcript.get("turns") or []
    before_turn_count = len(before_turns)
    before_last_reply = str(before_turns[-1].get("assistant_reply") or "").strip() if before_turns else ""

    def _extract_new_reply(parsed: dict[str, Any]) -> tuple[bool, str]:
        if not parsed.get("found"):
            return False, ""
        turns = parsed.get("turns") or []
        if not turns:
            return False, ""
        last_reply = str(turns[-1].get("assistant_reply") or "").strip()
        if not last_reply:
            return False, ""
        if not resume_id:
            return True, last_reply
        if len(turns) > before_turn_count or last_reply != before_last_reply:
            return True, last_reply
        return False, ""

    effective_sync = bool(resume_id) if req.get("sync_desktop") is None else bool(req.get("sync_desktop"))
    desktop_synced = effective_sync
    _write_progress(run_dir, conversation_id=resume_id, phase="dispatching", recent_action="Sending to Antigravity Desktop")
    if resume_id:
        job_id = bridge_store.enqueue_job(
            "antigravity",
            "send_message",
            {
                "conversation_id": resume_id,
                "prompt": req["task"],
                "workdir": req["workdir"],
                "model": req.get("model") or "",
                "sync_desktop": effective_sync,
                "parent_host": "codex",
                "parent_session_id": req.get("parent_thread_id") or "",
                "run_dir": str(run_dir),
            },
            explicit_dir=bridge_dir,
        )
        conv_id = resume_id
        project_id = str(req.get("project_id") or "")
    else:
        job_id = bridge_store.enqueue_job(
            "antigravity",
            "create_conversation",
            {
                "prompt": req["task"],
                "workdir": req["workdir"],
                "project_id": req.get("project_id") or "",
                "model": req.get("model") or "",
                "title": req.get("title") or short_text(req["task"], 72),
                "lane": req.get("lane") or "",
                "sync_desktop": effective_sync,
                "parent_host": "codex",
                "parent_session_id": req.get("parent_thread_id") or "",
                "run_dir": str(run_dir),
            },
            explicit_dir=bridge_dir,
        )
        ack = bridge_store.wait_job(job_id, timeout_s=30.0, explicit_dir=bridge_dir)
        if ack.get("status") != "completed":
            raise RuntimeError(ack.get("error") or f"Desktop sidecar job {ack.get('status')}")
        res_payload = ack.get("result") or {}
        conv_id = str(res_payload.get("conversation_id") or "")
        project_id = str(res_payload.get("project_id") or req.get("project_id") or "")
        if "desktop_synced" in res_payload:
            desktop_synced = bool(res_payload.get("desktop_synced"))

    if resume_id:
        ack = bridge_store.wait_job(job_id, timeout_s=30.0, explicit_dir=bridge_dir)
        if ack.get("status") != "completed":
            raise RuntimeError(ack.get("error") or f"Desktop sidecar send failed: {ack.get('status')}")
        res_payload = ack.get("result") or {}
        if "desktop_synced" in res_payload:
            desktop_synced = bool(res_payload.get("desktop_synced"))

    cur_res = safe_read_json(run_dir / "result.json", {})
    if isinstance(cur_res, dict) and cur_res.get("run_id"):
        cur_res["conversation_id"] = conv_id
        cur_res["project_id"] = project_id
        cur_res["desktop_synced"] = desktop_synced
        cur_res["updated_at"] = time.time()
        _atomic_write_json(run_dir / "result.json", cur_res)

    _write_progress(run_dir, conversation_id=conv_id, phase="running", recent_action="Running in Antigravity Desktop")

    deadline = time.monotonic() + float(req.get("timeout_s") or 900)
    status = "running"
    errors: list[str] = []
    saw_running = False
    start_grace_s = min(6.0, max(1.0, float(req.get("timeout_s") or 900) * 0.25))
    start_grace_deadline = min(deadline, time.monotonic() + start_grace_s)
    # Give ConversationService a brief moment to transition into RUNNING before polling IDLE.
    time.sleep(0.35)
    while True:
        if (run_dir / "cancel.request").is_file():
            status = "cancelled"
            break
        poll_id = bridge_store.enqueue_job(
            "antigravity",
            "get_conversation",
            {"conversation_id": conv_id},
            explicit_dir=bridge_dir,
        )
        poll = bridge_store.wait_job(poll_id, timeout_s=15.0, explicit_dir=bridge_dir)
        if poll.get("status") == "completed":
            conv = (poll.get("result") or {}).get("conversation") or {}
            run_state = str((conv.get("state") or {}).get("runState") or "").upper()
            if run_state == "RUN_STATE_RUNNING":
                saw_running = True
            elif run_state == "RUN_STATE_CANCELLING":
                status = "cancelled"
                break
            elif run_state == "RUN_STATE_IDLE":
                transcript_now = parse_antigravity_transcript(conv_id, max_turns=200, include_tool_calls=False)
                has_reply, _ = _extract_new_reply(transcript_now)
                if saw_running or has_reply or time.monotonic() >= start_grace_deadline:
                    status = "ok"
                    break
        if time.monotonic() >= deadline:
            status = "timeout"
            errors.append("timed out waiting for Antigravity Desktop conversation to become idle")
            break
        time.sleep(1.8)

    transcript = parse_antigravity_transcript(conv_id, max_turns=200, include_tool_calls=False)
    has_reply, _ = _extract_new_reply(transcript)
    if status == "ok" and not has_reply:
        flush_deadline = min(deadline, time.monotonic() + 3.0)
        while time.monotonic() < flush_deadline:
            time.sleep(0.4)
            transcript = parse_antigravity_transcript(conv_id, max_turns=200, include_tool_calls=False)
            has_reply, _ = _extract_new_reply(transcript)
            if has_reply:
                break

    final_message = ""
    model_used = str(req.get("model") or "")
    usage: dict[str, Any] = {}
    if transcript.get("found"):
        turns = transcript.get("turns") or []
        if turns:
            final_message = str(turns[-1].get("assistant_reply") or "")
        model_used = transcript.get("model") or model_used
        usage = transcript.get("usage") or {}

    after_git = _git_status_map(Path(workdir_str)) if workdir_str else {}
    changed_files = sorted(k for k, v in after_git.items() if before_git.get(k) != v)
    if final_message:
        (run_dir / "last-message.md").write_text(final_message, encoding="utf-8")

    return {
        "run_id": req["run_id"],
        "run_dir": str(run_dir),
        "status": status,
        "backend": "desktop-sidecar",
        "desktop_synced": desktop_synced,
        "conversation_id": conv_id,
        "project_id": project_id,
        "model": model_used,
        "final_message": final_message,
        "changed_files": changed_files,
        "usage": usage,
        "duration_s": round(time.monotonic() - started, 2),
        "errors": errors,
        "updated_at": time.time(),
    }


def _execute_agy_cli(run_dir: Path, req: dict[str, Any]) -> dict[str, Any]:
    started = time.monotonic()
    cmd = build_agy_command(req)
    before_git = _git_status_map(Path(req["workdir"]))

    kwargs: dict[str, Any] = {
        "cwd": req["workdir"],
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    proc = subprocess.Popen(cmd, **kwargs)
    assert proc.stdin is not None
    payload = json.dumps({"event": "user", "message": {"content": req["task"]}}, ensure_ascii=False) + "\n"
    proc.stdin.write(payload.encode("utf-8"))
    proc.stdin.flush()
    proc.stdin.close()
    conv_id = str(req.get("resume") or "")
    tool_count = 0
    reply_chunks: list[str] = []
    final_result: dict[str, Any] = {}
    errors: list[str] = []
    cancelled = False

    def _watch_cancel() -> None:
        nonlocal cancelled
        while proc.poll() is None:
            if (run_dir / "cancel.request").is_file():
                cancelled = True
                try:
                    proc.terminate()
                except OSError:
                    pass
                return
            time.sleep(0.25)

    watcher = threading.Thread(target=_watch_cancel, daemon=True)
    watcher.start()

    events_file = (run_dir / "events.jsonl").open("w", encoding="utf-8")
    try:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            line = raw_line.decode("utf-8", "replace").strip()
            if not line:
                continue
            events_file.write(line + "\n")
            events_file.flush()
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            etype = ev.get("event")
            if etype == "init":
                conv_id = str(ev.get("conversation_id") or conv_id)
                _write_progress(run_dir, conversation_id=conv_id, phase="running", recent_action="Initialized agy session")
            elif etype == "step_update":
                su = ev.get("step_update") or {}
                if su.get("conversation_id"):
                    conv_id = str(su["conversation_id"])
                stype = str(su.get("step_type") or "")
                if stype == "agent_response" and isinstance(su.get("text_delta"), str):
                    reply_chunks.append(su["text_delta"])
                    _write_progress(run_dir, conversation_id=conv_id, phase="responding", completed_tool_count=tool_count)
                elif stype == "tool":
                    if su.get("state") == "DONE":
                        tool_count += 1
                    tname = str(su.get("tool_name") or "tool")
                    _write_progress(run_dir, conversation_id=conv_id, phase="running", recent_action=tname, completed_tool_count=tool_count)
            elif etype == "result":
                final_result = ev.get("result") or {}
                if final_result.get("conversation_id"):
                    conv_id = str(final_result["conversation_id"])
    finally:
        events_file.close()

    stderr_text = proc.stderr.read().decode("utf-8", "replace").strip() if proc.stderr else ""
    returncode = proc.wait()

    raw_status = str(final_result.get("status") or "").upper()
    if cancelled:
        status = "cancelled"
    elif raw_status == "SUCCESS" or (returncode == 0 and not final_result.get("error")):
        status = "ok"
    elif raw_status in ("CANCELED", "INTERRUPTED"):
        status = "cancelled"
    else:
        status = "failed"

    if final_result.get("error"):
        errors.append(str(final_result["error"]))
    elif status == "failed" and stderr_text:
        errors.append(short_text(stderr_text, 400))

    final_message = str(final_result.get("response") or "") or "".join(reply_chunks)
    if final_message:
        (run_dir / "last-message.md").write_text(final_message, encoding="utf-8")

    after_git = _git_status_map(Path(req["workdir"]))
    changed_files = sorted(k for k, v in after_git.items() if before_git.get(k) != v)

    return {
        "run_id": req["run_id"],
        "run_dir": str(run_dir),
        "status": status,
        "exit_code": returncode,
        "backend": "agy-cli",
        "desktop_synced": False,
        "conversation_id": conv_id,
        "project_id": str(req.get("project_id") or ""),
        "model": str(req.get("model") or ""),
        "final_message": final_message,
        "changed_files": changed_files,
        "usage": final_result.get("usage") or {},
        "duration_s": round(float(final_result.get("duration_seconds") or (time.monotonic() - started)), 2),
        "errors": errors,
        "updated_at": time.time(),
    }


def execute_worker(run_dir: Path) -> int:
    req = safe_read_json(run_dir / "request.json", {})
    if not isinstance(req, dict) or not req.get("run_id"):
        return 2
    bridge_dir = req.get("bridge_dir") or None
    backend = req.get("resolved_backend") or "agy-cli"
    try:
        if backend == "desktop-sidecar":
            result = _execute_desktop_sidecar(run_dir, req)
        else:
            result = _execute_agy_cli(run_dir, req)
    except Exception as exc:
        result = {
            "run_id": req["run_id"],
            "run_dir": str(run_dir),
            "status": "failed",
            "backend": backend,
            "desktop_synced": False,
            "conversation_id": str(req.get("resume") or ""),
            "project_id": str(req.get("project_id") or ""),
            "final_message": "",
            "changed_files": [],
            "usage": {},
            "duration_s": 0.0,
            "errors": [f"{type(exc).__name__}: {exc}"],
            "updated_at": time.time(),
        }
    _atomic_write_json(run_dir / "result.json", result)
    _sync_bridge(req, result, bridge_dir)
    return 0 if result["status"] == "ok" else 1


def _worker_alive(pid: int | None) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == 259  # STILL_ACTIVE
            return False
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def submit_run(
    *,
    workdir: str,
    task: str,
    backend: str = "",
    model: str = "",
    effort: str = "",
    mode: str = "",
    sandbox: bool | None = None,
    resume: str = "",
    project_id: str = "",
    lane: str = "",
    title: str = "",
    timeout: int | None = None,
    add_dirs: list[str] | None = None,
    parent_thread_id: str = "",
    sync_desktop: bool | None = None,
    state_dir: str | Path | None = None,
    bridge_dir: str | Path | None = None,
    wait: bool = False,
    stop_event: threading.Event | None = None,
) -> dict[str, Any]:
    cfg, _, _ = load_config(Path(state_dir) if state_dir else None)
    ag_cfg = cfg["antigravity"]

    prompt_text = str(task or "")
    if not prompt_text.strip():
        raise ValueError("task must be non-empty")
    resume_id = str(resume or "").strip()
    if resume_id and not VALID_CONV_ID.fullmatch(resume_id):
        raise ValueError("invalid conversation/resume ID")

    eff_bridge = str(bridge_dir or ag_cfg.get("bridgeDir") or "").strip() or None
    eff_state = Path(state_dir or ag_cfg.get("stateDir") or "") if (state_dir or ag_cfg.get("stateDir")) else None
    resolved_backend = _resolve_backend(backend or ag_cfg.get("backend") or "auto", eff_bridge)
    if resolved_backend == "agy-cli":
        agy_exe = str(find_agy_binary())
    else:
        agy_exe = ""

    raw_workdir = str(workdir or "").strip()
    if raw_workdir:
        wdir = Path(raw_workdir).expanduser().resolve()
        if not wdir.is_dir():
            raise ValueError(f"workdir does not exist: {wdir}")
        wdir_str = str(wdir)
    elif resume_id and resolved_backend == "desktop-sidecar":
        wdir_str = ""
    else:
        raise ValueError("workdir does not exist: empty")

    resolved_project = str(project_id or "").strip()
    if not resolved_project and wdir_str:
        resolved_project = bridge_store.match_antigravity_project_id(wdir_str, antigravity_config_dir(), explicit_dir=eff_bridge)

    run_id = uuid.uuid4().hex
    root = runs_dir(eff_state)
    run_dir = (root / f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{run_id[:12]}").resolve()
    run_dir.mkdir(parents=True, exist_ok=False)

    timeout_s = int(timeout if timeout is not None else ag_cfg.get("defaultTimeoutSeconds") or 900)
    if not 1 <= timeout_s <= 3600:
        raise ValueError("timeout must be between 1 and 3600")

    validated_add_dirs: list[str] = []
    for raw in add_dirs or []:
        p = Path(raw).expanduser().resolve()
        if not p.is_dir():
            raise ValueError(f"add_dir does not exist: {p}")
        validated_add_dirs.append(str(p))

    effective_sync = bool(resume_id) if sync_desktop is None else bool(sync_desktop)
    req = {
        "run_id": run_id,
        "run_dir": str(run_dir),
        "workdir": wdir_str,
        "task": prompt_text,
        "backend": backend or ag_cfg.get("backend") or "auto",
        "resolved_backend": resolved_backend,
        "agy_path": agy_exe,
        "model": str(model if model is not None else ag_cfg.get("model") or ""),
        "effort": str(effort if effort is not None else ag_cfg.get("effort") or ""),
        "mode": str(mode if mode is not None else ag_cfg.get("mode") or ""),
        "sandbox": bool(ag_cfg.get("sandbox") if sandbox is None else sandbox),
        "resume": resume_id,
        "sync_desktop": effective_sync,
        "project_id": resolved_project,
        "lane": str(lane or ""),
        "title": str(title or short_text(prompt_text, 72)),
        "timeout_s": timeout_s,
        "add_dirs": validated_add_dirs,
        "parent_thread_id": str(parent_thread_id or ""),
        "bridge_dir": eff_bridge or "",
        "created_at": time.time(),
    }
    _atomic_write_json(run_dir / "request.json", req)
    (run_dir / "prompt.md").write_text(prompt_text, encoding="utf-8")
    initial = {
        "run_id": run_id,
        "run_dir": str(run_dir),
        "status": "running",
        "backend": resolved_backend,
        "desktop_synced": effective_sync if resolved_backend == "desktop-sidecar" else False,
        "conversation_id": resume_id,
        "project_id": resolved_project,
        "errors": [],
        "updated_at": time.time(),
    }
    _atomic_write_json(run_dir / "result.json", initial)
    _write_progress(run_dir, conversation_id=resume_id, phase="starting", recent_action="Launching worker")

    worker_script = Path(__file__).resolve().with_name("antigravity_worker.py")
    log_handle = (run_dir / "worker.log").open("ab")
    try:
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": log_handle,
            "stderr": log_handle,
            "cwd": wdir_str or str(run_dir),
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
        else:
            popen_kwargs["start_new_session"] = True
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", str(worker_script), str(run_dir)],
            **popen_kwargs,
        )
    finally:
        log_handle.close()

    initial["worker_pid"] = proc.pid
    _atomic_write_json(run_dir / "result.json", initial)
    if resume_id:
        _sync_bridge(req, initial, eff_bridge)

    if wait:
        res = wait_run(str(run_dir), timeout_s=min(timeout_s, 3600), stop_event=stop_event)
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        return res
    threading.Thread(target=proc.wait, daemon=True).start()
    return redact({
        "status": "running",
        "run_id": run_id,
        "run_dir": str(run_dir),
        "backend": resolved_backend,
        "desktop_synced": initial["desktop_synced"],
        "conversation_id": resume_id,
        "project_id": resolved_project,
        "accepted": True,
    })


def set_desktop_sync(
    conversation_id: str,
    *,
    synced: bool = True,
    run_dir: str = "",
    state_dir: str | Path | None = None,
    bridge_dir: str | Path | None = None,
) -> dict[str, Any]:
    cid = str(conversation_id or "").strip()
    if not cid or not VALID_CONV_ID.fullmatch(cid):
        raise ValueError("invalid conversation_id")
    cfg, _, _ = load_config(Path(state_dir) if state_dir else None)
    ag_cfg = cfg["antigravity"]
    eff_bridge = str(bridge_dir or ag_cfg.get("bridgeDir") or "").strip() or None
    eff_state = Path(state_dir or ag_cfg.get("stateDir") or "") if (state_dir or ag_cfg.get("stateDir")) else None
    if not bridge_store.is_sidecar_alive(explicit_dir=eff_bridge):
        raise RuntimeError(
            "Antigravity Desktop Bridge Sidecar is not alive; enable antigravity-efficiency/bridge in Antigravity Desktop"
        )
    job_id = bridge_store.enqueue_job(
        "antigravity",
        "set_desktop_sync",
        {"conversation_id": cid, "synced": bool(synced)},
        explicit_dir=eff_bridge,
    )
    ack = bridge_store.wait_job(job_id, timeout_s=15.0, explicit_dir=eff_bridge)
    if ack.get("status") != "completed":
        raise RuntimeError(ack.get("error") or f"Desktop sidecar set_desktop_sync {ack.get('status')}")

    updated_dirs: list[Path] = []
    if str(run_dir or "").strip():
        cand = Path(run_dir).expanduser().resolve()
        if cand.is_dir():
            updated_dirs.append(cand)
    root = runs_dir(eff_state)
    if root.is_dir():
        for item in root.iterdir():
            if not item.is_dir() or item in updated_dirs:
                continue
            res = safe_read_json(item / "result.json", {})
            if isinstance(res, dict) and str(res.get("conversation_id") or "").strip() == cid:
                updated_dirs.append(item)
    now = time.time()
    for rdir in updated_dirs:
        res_path = rdir / "result.json"
        res = safe_read_json(res_path, {})
        if isinstance(res, dict) and res.get("run_id"):
            res["desktop_synced"] = bool(synced)
            res["updated_at"] = now
            _atomic_write_json(res_path, res)

    return redact({
        "status": "ok",
        "conversation_id": cid,
        "desktop_synced": bool(synced),
        "archived": not bool(synced),
    })


def status_run(run_dir_raw: str) -> dict[str, Any]:
    rdir = Path(run_dir_raw).expanduser().resolve()
    res = safe_read_json(rdir / "result.json", {})
    if not isinstance(res, dict) or not res.get("run_id"):
        raise ValueError(f"invalid run_dir: {rdir}")
    prog = safe_read_json(rdir / "progress.json", {})
    status = str(res.get("status") or "unknown")
    if status not in TERMINAL_STATUSES and res.get("worker_pid") and not _worker_alive(res.get("worker_pid")):
        # Re-read once in case worker just finished
        res2 = safe_read_json(rdir / "result.json", {})
        if isinstance(res2, dict) and str(res2.get("status")) in TERMINAL_STATUSES:
            res = res2
        else:
            res["status"] = "lost"
    out = dict(res)
    if isinstance(prog, dict) and prog:
        out["progress"] = prog
    return redact(out)


def wait_run(
    run_dir_raw: str,
    *,
    timeout_s: float = 60.0,
    stop_event: threading.Event | None = None,
) -> dict[str, Any]:
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    while True:
        current = status_run(run_dir_raw)
        if str(current.get("status")) in TERMINAL_STATUSES:
            return current
        if time.monotonic() >= deadline or (stop_event and stop_event.is_set()):
            return current
        time.sleep(0.25)


def cancel_run(run_dir_raw: str) -> dict[str, Any]:
    rdir = Path(run_dir_raw).expanduser().resolve()
    res = safe_read_json(rdir / "result.json", {})
    if not isinstance(res, dict) or not res.get("run_id"):
        raise ValueError(f"invalid run_dir: {rdir}")
    if str(res.get("status")) in TERMINAL_STATUSES:
        return redact(res)
    (rdir / "cancel.request").write_text("cancel\n", encoding="utf-8")
    pid = res.get("worker_pid")
    if isinstance(pid, int) and pid > 0 and _worker_alive(pid):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        cur = status_run(str(rdir))
        if str(cur.get("status")) in TERMINAL_STATUSES:
            return cur
        time.sleep(0.15)
    res["status"] = "cancelled"
    res["updated_at"] = time.time()
    _atomic_write_json(rdir / "result.json", res)
    return redact(res)
