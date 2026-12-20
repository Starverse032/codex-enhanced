"""Global optional post-turn auto-compaction watcher for Codex Desktop threads."""
from __future__ import annotations

from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import queue
import sqlite3
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable

from . import VERSION
from .config import load_config
from .doctor import find_codex_binary
from .paths import codex_home, resolve_runtime_data_dir

MAX_ROLLOUT_TAIL_BYTES = 4 * 1024 * 1024
DEFAULT_RECENCY_WINDOW_S = 900.0
STATE_FILENAME = "codex-auto-compact-state.json"
LOCK_FILENAME = "codex-auto-compact.lock"
_CACHED_CODEX_EXE: Path | None = None


def _resolve_codex_exe() -> Path | None:
    global _CACHED_CODEX_EXE
    if _CACHED_CODEX_EXE is not None and _CACHED_CODEX_EXE.is_file():
        return _CACHED_CODEX_EXE
    found = find_codex_binary()
    if found is not None and found.is_file():
        _CACHED_CODEX_EXE = found
        return found
    return None


@contextmanager
def _try_scan_lock(lock_path: Path):
    fh = None
    locked = False
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fh = lock_path.open("a+b")
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        locked = True
    except OSError:
        locked = False
    try:
        yield locked
    finally:
        if fh is not None:
            if locked:
                try:
                    if os.name == "nt":
                        import msvcrt

                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                fh.close()
            except OSError:
                pass


def _strip_win_extended(raw: str) -> str:
    text = str(raw or "").strip()
    if text.startswith("\\\\?\\"):
        return text[4:]
    return text


def _open_sqlite_ro(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True, timeout=3.0)
    conn.row_factory = sqlite3.Row
    return conn


def is_writer_lock_idle(codex_home_dir: Path, thread_id: str) -> bool:
    """Return True if the thread has no active exclusive writer lock."""
    lock_path = codex_home_dir / "thread-writer-locks" / f"{thread_id}.lock"
    if not lock_path.is_file():
        return True
    try:
        with lock_path.open("r+b") as fh:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    return False
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
                return True
            else:
                import fcntl

                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    return False
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
                return True
    except OSError:
        return False


def _read_tail_lines(path: Path, max_bytes: int = MAX_ROLLOUT_TAIL_BYTES) -> list[str]:
    size = path.stat().st_size
    with path.open("rb") as fh:
        if size > max_bytes:
            fh.seek(size - max_bytes)
            chunk = fh.read()
            # Drop the partial first line after seeking.
            nl = chunk.find(b"\n")
            if nl >= 0:
                chunk = chunk[nl + 1 :]
        else:
            chunk = fh.read()
    return chunk.decode("utf-8", errors="replace").splitlines()


def inspect_rollout_usage(rollout_path: Path) -> dict[str, Any]:
    """Parse a Codex rollout JSONL file and report post-turn context usage."""
    out: dict[str, Any] = {
        "eligible": False,
        "turn_id": "",
        "used_tokens": 0,
        "window_tokens": 0,
        "usage_percent": 0.0,
        "turn_finished": False,
        "already_compacted": False,
    }
    if not rollout_path.is_file():
        return out
    try:
        lines = _read_tail_lines(rollout_path)
    except OSError:
        return out

    last_started_idx = -1
    last_complete_idx = -1
    last_complete_turn_id = ""
    last_compacted_idx = -1
    used_tokens = 0
    window_tokens = 0

    for idx, line in enumerate(lines):
        line = line.strip()
        if not line:
            continue
        if (
            "task_started" not in line
            and "task_complete" not in line
            and "context_compacted" not in line
            and "ContextCompaction" not in line
            and "contextCompaction" not in line
            and "token_count" not in line
        ):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        top = obj.get("type")
        payload = obj.get("payload")
        if not isinstance(payload, dict):
            continue
        ptype = str(payload.get("type") or "")

        if top == "event_msg":
            if ptype == "task_started":
                last_started_idx = idx
            elif ptype == "task_complete":
                last_complete_idx = idx
                last_complete_turn_id = str(payload.get("turn_id") or "")
            elif ptype == "context_compacted":
                last_compacted_idx = idx
            elif ptype == "token_count":
                info = payload.get("info")
                if isinstance(info, dict):
                    win = info.get("model_context_window")
                    if isinstance(win, (int, float)) and win > 0:
                        window_tokens = int(win)
                    last_usage = info.get("last_token_usage")
                    if isinstance(last_usage, dict):
                        total = last_usage.get("total_tokens")
                        inp = last_usage.get("input_tokens")
                        if isinstance(total, (int, float)) and total > 0:
                            used_tokens = int(total)
                        elif isinstance(inp, (int, float)) and inp > 0:
                            used_tokens = int(inp)
            elif ptype == "item_completed":
                item = payload.get("item")
                if isinstance(item, dict) and str(item.get("type") or "").lower() == "contextcompaction":
                    last_compacted_idx = idx
        elif top == "response_item":
            if ptype.lower() == "contextcompaction":
                last_compacted_idx = idx

    turn_finished = last_complete_idx >= 0 and last_complete_idx >= last_started_idx
    already_compacted = last_compacted_idx >= 0 and last_compacted_idx >= last_complete_idx
    usage_percent = round((used_tokens / window_tokens) * 100.0, 2) if window_tokens > 0 else 0.0
    eligible = turn_finished and not already_compacted and window_tokens > 0 and used_tokens > 0

    out.update({
        "eligible": eligible,
        "turn_id": last_complete_turn_id,
        "used_tokens": used_tokens,
        "window_tokens": window_tokens,
        "usage_percent": usage_percent,
        "turn_finished": turn_finished,
        "already_compacted": already_compacted,
    })
    return out


def compact_codex_thread(
    codex_exe: Path,
    workdir: str,
    thread_id: str,
    *,
    timeout_s: float = 90.0,
) -> dict[str, Any]:
    """Run official Codex app-server `thread/compact/start` for an idle non-archived thread."""
    kwargs: dict[str, Any] = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.DEVNULL,
        "cwd": workdir if workdir and Path(workdir).is_dir() else str(Path.home()),
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen([str(codex_exe), "app-server", "--stdio"], **kwargs)
    q: queue.Queue[dict[str, Any] | None] = queue.Queue()

    def _reader() -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
                if isinstance(msg, dict):
                    q.put(msg)
            except ValueError:
                continue
        q.put(None)

    threading.Thread(target=_reader, daemon=True).start()

    def _send(obj: dict[str, Any]) -> None:
        assert proc.stdin is not None
        proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        proc.stdin.flush()

    def _request(mid: int, method: str, params: dict[str, Any] | None = None, req_timeout: float = 20.0) -> dict[str, Any]:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": mid, "method": method}
        if params is not None:
            payload["params"] = params
        _send(payload)
        dl = time.monotonic() + req_timeout
        while time.monotonic() < dl:
            try:
                msg = q.get(timeout=max(0.05, dl - time.monotonic()))
            except queue.Empty:
                raise TimeoutError(f"app-server {method} timed out") from None
            if msg is None:
                raise RuntimeError(f"app-server closed during {method}")
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(str(msg["error"]))
                return msg
        raise TimeoutError(f"app-server {method} timed out")

    status = "failed"
    error_text = ""
    try:
        _request(
            1,
            "initialize",
            {"clientInfo": {"name": "codex-enhanced", "title": "Codex Enhanced", "version": VERSION}},
            req_timeout=15.0,
        )
        _send({"jsonrpc": "2.0", "method": "initialized"})
        _request(2, "thread/resume", {"threadId": thread_id, "excludeTurns": True}, req_timeout=20.0)
        _request(3, "thread/compact/start", {"threadId": thread_id}, req_timeout=20.0)

        deadline = time.monotonic() + max(5.0, float(timeout_s))
        while time.monotonic() < deadline:
            try:
                msg = q.get(timeout=min(0.5, max(0.05, deadline - time.monotonic())))
            except queue.Empty:
                continue
            if msg is None:
                break
            method = msg.get("method")
            params = msg.get("params") or {}
            if method == "error":
                err_obj = params.get("error") or params
                error_text = str(err_obj.get("message") if isinstance(err_obj, dict) else err_obj)
            elif method == "turn/completed":
                turn = params.get("turn") or {}
                t_status = str(turn.get("status") or "failed")
                status = t_status
                if turn.get("error") and not error_text:
                    err_obj = turn["error"]
                    error_text = str(err_obj.get("message") if isinstance(err_obj, dict) else err_obj)
                break
        else:
            status = "timeout"
            error_text = "timed out waiting for thread/compact/start turn completion"
    finally:
        try:
            _request(4, "thread/unsubscribe", {"threadId": thread_id}, req_timeout=5.0)
        except Exception:
            pass
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()

    return {"thread_id": thread_id, "status": status, "error": error_text}


def _load_state(state_path: Path) -> dict[str, Any]:
    if not state_path.is_file():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(state_path: Path, state: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=state_path.parent, prefix=".compact-", suffix=".tmp", delete=False
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(json.dumps(state, indent=2, ensure_ascii=False) + "\n")
        os.replace(tmp_path, state_path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def scan_and_compact_once(
    codex_home_dir: Path,
    app_data_dir: Path,
    cfg: dict[str, Any],
    *,
    compact_fn: Callable[[Path, str, str], dict[str, Any]] | None = None,
    codex_exe: Path | None = None,
    now: float | None = None,
    recency_window_s: float = DEFAULT_RECENCY_WINDOW_S,
) -> list[dict[str, Any]]:
    ac_cfg = cfg.get("autoCompact") or {}
    if not ac_cfg.get("enabled"):
        return []
    threshold = float(ac_cfg.get("thresholdPercent", 80))
    cooldown_s = float(ac_cfg.get("cooldownSeconds", 120))
    current_ts = time.time() if now is None else float(now)

    db_path = codex_home_dir / "state_5.sqlite"
    if not db_path.is_file():
        return []

    exe = codex_exe
    with _try_scan_lock(app_data_dir / LOCK_FILENAME) as locked:
        if not locked:
            return []

        min_updated_ms = int((current_ts - recency_window_s) * 1000)
        try:
            with closing(_open_sqlite_ro(db_path)) as conn:
                existing = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "threads" not in existing:
                    return []
                cols = {r[1] for r in conn.execute("PRAGMA table_info(threads)")}
                has_ms = "updated_at_ms" in cols
                ts_expr = "COALESCE(updated_at_ms, updated_at * 1000, 0)" if has_ms else "COALESCE(updated_at * 1000, 0)"
                select_ms = ", updated_at_ms" if has_ms else ""
                arch_clause = "AND COALESCE(archived, 0) = 0" if "archived" in cols else ""
                src_clause = 'AND (source IS NULL OR source NOT LIKE \'{"subagent":%\')' if "source" in cols else ""
                rows = conn.execute(
                    f"""SELECT id, rollout_path, cwd, updated_at{select_ms}
                        FROM threads
                        WHERE {ts_expr} >= ?
                          {arch_clause}
                          {src_clause}
                        ORDER BY {ts_expr} DESC
                        LIMIT 20""",
                    (min_updated_ms,),
                ).fetchall()
        except sqlite3.Error:
            return []

        state_path = app_data_dir / STATE_FILENAME
        state = _load_state(state_path)
        triggered: list[dict[str, Any]] = []
        runner = compact_fn or compact_codex_thread

        for row in rows:
            tid = str(row["id"] or "").strip()
            rpath_raw = _strip_win_extended(row["rollout_path"] or "")
            if not tid or not rpath_raw:
                continue
            if not is_writer_lock_idle(codex_home_dir, tid):
                continue
            usage = inspect_rollout_usage(Path(rpath_raw))
            if not usage.get("eligible"):
                continue
            if float(usage["usage_percent"]) < threshold:
                continue

            prev = state.get(tid) if isinstance(state.get(tid), dict) else {}
            turn_id = str(usage.get("turn_id") or "")
            last_turn_id = str(prev.get("last_turn_id") or "")
            last_ts = float(prev.get("last_triggered_at") or 0.0)
            if turn_id and last_turn_id == turn_id:
                continue
            if last_ts > 0 and (current_ts - last_ts) < cooldown_s:
                continue

            if compact_fn is None and (exe is None or not exe.is_file()):
                exe = _resolve_codex_exe()
                if exe is None:
                    break

            # Persist guard state before running compaction to avoid tight retry loops.
            state[tid] = {
                "last_turn_id": turn_id,
                "last_triggered_at": current_ts,
                "usage_percent": usage["usage_percent"],
            }
            _save_state(state_path, state)

            workdir = _strip_win_extended(row["cwd"] or "")
            try:
                res = runner(exe or Path("codex"), workdir, tid)
            except Exception as exc:
                res = {"thread_id": tid, "status": "failed", "error": str(exc)}
            state[tid]["last_status"] = str(res.get("status") or "")
            state[tid]["last_error"] = str(res.get("error") or "")
            _save_state(state_path, state)
            triggered.append({
                "thread_id": tid,
                "turn_id": turn_id,
                "usage_percent": usage["usage_percent"],
                "used_tokens": usage["used_tokens"],
                "window_tokens": usage["window_tokens"],
                "result": res,
            })

        return triggered


def start_auto_compact_watcher(
    stop_event: threading.Event,
    *,
    explicit_codex_home: str | Path | None = None,
    explicit_data_dir: str | Path | None = None,
) -> threading.Thread:
    def _loop() -> None:
        while not stop_event.is_set():
            poll_s = 5.0
            try:
                c_home = codex_home(explicit_codex_home)
                d_dir = resolve_runtime_data_dir(explicit_data_dir, explicit_codex_home=c_home)
                cfg, _, _ = load_config(d_dir)
                ac = cfg.get("autoCompact") or {}
                poll_s = max(2.0, float(ac.get("pollIntervalSeconds", 5)))
                if ac.get("enabled"):
                    scan_and_compact_once(c_home, d_dir, cfg)
            except Exception:
                pass
            stop_event.wait(poll_s)

    thread = threading.Thread(target=_loop, name="ce-codex-auto-compact", daemon=True)
    thread.start()
    return thread
