import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest

from _support import IsolatedCETestCase
from ce import antigravity_backend, bridge_store


class AntigravityBackendTests(IsolatedCETestCase):
    def _write_fake_agy(self) -> Path:
        script = self.root / "fake_agy.py"
        script.write_text(
            "\n".join([
                "import json, sys",
                "args = sys.argv[1:]",
                "cid = args[args.index('--conversation') + 1] if '--conversation' in args else 'ag-cli-conv-1'",
                "line = sys.stdin.readline()",
                "msg = json.loads(line) if line.strip() else {}",
                "content = ((msg.get('message') or {}).get('content')) or ''",
                "if isinstance(content, list):",
                "    prompt = ''.join(b.get('text', '') for b in content if isinstance(b, dict))",
                "else:",
                "    prompt = str(content)",
                "events = [",
                "  {'event': 'init', 'conversation_id': cid, 'init': {'cwd': '.', 'permission_mode': 'auto'}},",
                "  {'event': 'step_update', 'step_update': {'conversation_id': cid, 'step_index': 1, 'state': 'DONE', 'step_type': 'tool', 'tool_name': 'read_file', 'tool_info': {'name': 'read_file', 'parameters': {'Path': 'README.md'}, 'output': 'ok'}}},",
                "  {'event': 'step_update', 'step_update': {'conversation_id': cid, 'step_index': 2, 'state': 'DONE', 'step_type': 'agent_response', 'text_delta': 'ECHO:' + prompt}},",
                "  {'event': 'result', 'result': {'conversation_id': cid, 'status': 'SUCCESS', 'response': 'ECHO:' + prompt, 'duration_seconds': 0.2, 'num_turns': 1, 'usage': {'total_tokens': 42}}},",
                "]",
                "for ev in events:",
                "    print(json.dumps(ev), flush=True)",
            ]) + "\n",
            encoding="utf-8",
        )
        if os.name == "nt":
            wrapper = self.root / "agy.cmd"
            wrapper.write_text(f'@echo off\n"{sys.executable}" "{script}" %*\n', encoding="utf-8")
        else:
            wrapper = self.root / "agy"
            wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
            wrapper.chmod(0o755)
        return wrapper

    def test_agy_cli_backend_run_passthrough_and_status(self):
        fake_agy = self._write_fake_agy()
        os.environ["AGY_BIN"] = str(fake_agy)
        prompt_raw = "Exact prompt without any wrapper\nLine 2"
        res = antigravity_backend.submit_run(
            workdir=str(self.repo),
            task=prompt_raw,
            backend="cli",
            parent_thread_id="codex-thread-cli",
            state_dir=self.data,
            bridge_dir=self.bridge,
            wait=True,
        )
        self.assertEqual(res["status"], "ok", res)
        self.assertEqual(res["backend"], "agy-cli")
        self.assertFalse(res["desktop_synced"])
        self.assertEqual(res["conversation_id"], "ag-cli-conv-1")
        self.assertEqual(res["final_message"], f"ECHO:{prompt_raw}")

        run_dir = Path(res["run_dir"])
        self.assertEqual((run_dir / "prompt.md").read_text(encoding="utf-8"), prompt_raw)
        st = antigravity_backend.status_run(str(run_dir))
        self.assertEqual(st["status"], "ok")

        sess = bridge_store.get_session("antigravity", "ag-cli-conv-1", explicit_dir=self.bridge)
        self.assertIsNotNone(sess)
        self.assertEqual(sess["parent_session_id"], "codex-thread-cli")

    def test_desktop_sidecar_backend_sync_execution(self):
        cid = "ag-desktop-sync-7"
        log_dir = self.ag_app / "brain" / cid / ".system_generated" / "logs"
        log_dir.mkdir(parents=True)
        (log_dir / "transcript.jsonl").write_text(
            "\n".join([
                json.dumps({"step_index": 0, "type": "USER_INPUT", "status": "DONE", "content": "Inspect codebase"}),
                json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE", "model": "gemini-4-neon-high", "content": "Synced reply from Antigravity Desktop."}),
            ]) + "\n",
            encoding="utf-8",
        )
        bridge_store.write_heartbeat("antigravity-desktop-sidecar", {"conversation_service": True}, explicit_dir=self.bridge)

        stop = threading.Event()

        def sidecar_sim():
            polls = 0
            while not stop.is_set():
                job = bridge_store.claim_next_job("antigravity", explicit_dir=self.bridge)
                if job:
                    if job["action"] == "create_conversation":
                        self.assertFalse(job["payload"].get("sync_desktop"))
                        bridge_store.complete_job(
                            job["job_id"],
                            result={"conversation_id": cid, "project_id": "ag-proj-9", "desktop_synced": bool(job["payload"].get("sync_desktop", False))},
                            explicit_dir=self.bridge,
                        )
                    elif job["action"] == "get_conversation":
                        polls += 1
                        state = "RUN_STATE_RUNNING" if polls < 2 else "RUN_STATE_IDLE"
                        bridge_store.complete_job(
                            job["job_id"],
                            result={"conversation_id": cid, "conversation": {"id": cid, "state": {"runState": state}}},
                            explicit_dir=self.bridge,
                        )
                time.sleep(0.05)

        worker = threading.Thread(target=sidecar_sim, daemon=True)
        worker.start()
        try:
            res = antigravity_backend.submit_run(
                workdir=str(self.repo),
                task="Inspect codebase",
                backend="auto",
                parent_thread_id="codex-thread-desk",
                state_dir=self.data,
                bridge_dir=self.bridge,
                wait=True,
            )
        finally:
            stop.set()
            worker.join(timeout=2.0)

        self.assertEqual(res["status"], "ok", res)
        self.assertEqual(res["backend"], "desktop-sidecar")
        self.assertFalse(res["desktop_synced"])
        self.assertEqual(res["conversation_id"], cid)
        self.assertEqual(res["final_message"], "Synced reply from Antigravity Desktop.")
        # No phantom 32-hex run_id row should exist in bridge_store.sessions
        all_sess = bridge_store.list_sessions(host="antigravity", explicit_dir=self.bridge)
        self.assertEqual([s["session_id"] for s in all_sess], [cid])

    def test_desktop_sidecar_waits_past_initial_idle_for_resume_turn(self):
        cid = "ag-desktop-resume-8"
        log_dir = self.ag_app / "brain" / cid / ".system_generated" / "logs"
        log_dir.mkdir(parents=True)
        tfile = log_dir / "transcript.jsonl"
        initial_lines = [
            json.dumps({"step_index": 0, "type": "USER_INPUT", "status": "DONE", "content": "Initial prompt"}),
            json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE", "model": "gemini-4-neon-high", "content": "Initial reply"}),
        ]
        tfile.write_text("\n".join(initial_lines) + "\n", encoding="utf-8")
        bridge_store.write_heartbeat("antigravity-desktop-sidecar", {"conversation_service": True}, explicit_dir=self.bridge)

        stop = threading.Event()

        def sidecar_sim():
            polls = 0
            while not stop.is_set():
                job = bridge_store.claim_next_job("antigravity", explicit_dir=self.bridge)
                if job:
                    if job["action"] == "send_message":
                        self.assertTrue(job["payload"].get("sync_desktop"))
                        bridge_store.complete_job(
                            job["job_id"],
                            result={"conversation_id": cid, "desktop_synced": True},
                            explicit_dir=self.bridge,
                        )
                    elif job["action"] == "get_conversation":
                        polls += 1
                        if polls == 1:
                            state = "RUN_STATE_IDLE"
                        elif polls == 2:
                            state = "RUN_STATE_RUNNING"
                            tfile.write_text(
                                "\n".join(
                                    initial_lines
                                    + [
                                        json.dumps({"step_index": 2, "type": "USER_INPUT", "status": "DONE", "content": "Follow-up prompt"}),
                                        json.dumps({"step_index": 3, "type": "PLANNER_RESPONSE", "status": "DONE", "model": "gemini-4-neon-high", "content": "Second turn reply"}),
                                    ]
                                )
                                + "\n",
                                encoding="utf-8",
                            )
                        else:
                            state = "RUN_STATE_IDLE"
                        bridge_store.complete_job(
                            job["job_id"],
                            result={"conversation_id": cid, "conversation": {"id": cid, "state": {"runState": state}}},
                            explicit_dir=self.bridge,
                        )
                time.sleep(0.05)

        worker = threading.Thread(target=sidecar_sim, daemon=True)
        worker.start()
        try:
            res = antigravity_backend.submit_run(
                workdir="",
                task="Follow-up prompt",
                resume=cid,
                backend="desktop",
                parent_thread_id="codex-thread-desk-2",
                state_dir=self.data,
                bridge_dir=self.bridge,
                wait=True,
            )
        finally:
            stop.set()
            worker.join(timeout=2.0)

        self.assertEqual(res["status"], "ok", res)
        self.assertEqual(res["backend"], "desktop-sidecar")
        self.assertTrue(res["desktop_synced"])
        self.assertEqual(res["conversation_id"], cid)
        self.assertEqual(res["final_message"], "Second turn reply")

    def test_set_desktop_sync_updates_job_and_local_result(self):
        cid = "ag-manual-sync-3"
        run_dir = self.data / "runs" / "20261220T000000Z-abcdef123456"
        run_dir.mkdir(parents=True)
        (run_dir / "result.json").write_text(
            json.dumps({
                "run_id": "abcdef1234567890abcdef1234567890",
                "run_dir": str(run_dir),
                "status": "ok",
                "backend": "desktop-sidecar",
                "desktop_synced": False,
                "conversation_id": cid,
            }),
            encoding="utf-8",
        )
        bridge_store.write_heartbeat("antigravity-desktop-sidecar", {"conversation_service": True}, explicit_dir=self.bridge)
        seen_payloads = []
        stop = threading.Event()

        def sidecar_sim():
            while not stop.is_set():
                job = bridge_store.claim_next_job("antigravity", explicit_dir=self.bridge)
                if job and job["action"] == "set_desktop_sync":
                    seen_payloads.append(job["payload"])
                    bridge_store.complete_job(
                        job["job_id"],
                        result={
                            "conversation_id": job["payload"]["conversation_id"],
                            "desktop_synced": bool(job["payload"]["synced"]),
                            "archived": not bool(job["payload"]["synced"]),
                        },
                        explicit_dir=self.bridge,
                    )
                time.sleep(0.05)

        worker = threading.Thread(target=sidecar_sim, daemon=True)
        worker.start()
        try:
            res = antigravity_backend.set_desktop_sync(
                cid,
                synced=True,
                run_dir=str(run_dir),
                state_dir=self.data,
                bridge_dir=self.bridge,
            )
        finally:
            stop.set()
            worker.join(timeout=2.0)

        self.assertEqual(res["status"], "ok")
        self.assertTrue(res["desktop_synced"])
        self.assertFalse(res["archived"])
        self.assertEqual(seen_payloads, [{"conversation_id": cid, "synced": True}])
        saved = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
        self.assertTrue(saved["desktop_synced"])


if __name__ == "__main__":
    unittest.main()
