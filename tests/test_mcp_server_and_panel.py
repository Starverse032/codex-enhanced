import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest

from _support import IsolatedCETestCase, MCP
from ce import antigravity_backend, antigravity_sessions, bridge_store


class McpServerAndPanelTests(IsolatedCETestCase):
    def test_isolated_mcp_handshake_tools_and_ui_resource(self):
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2026-07-28"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "resources/list"},
            {"jsonrpc": "2.0", "id": 5, "method": "resources/read", "params": {"uri": "ui://codex-enhanced/antigravity-monitor.html"}},
            {"jsonrpc": "2.0", "id": 6, "method": "resources/templates/list"},
        ]
        payload = "".join(json.dumps(r) + "\n" for r in requests).encode("utf-8")
        proc = subprocess.run(
            [sys.executable, "-I", "-B", str(MCP)],
            input=payload,
            env=os.environ.copy(),
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        rows = {row["id"]: row for row in map(json.loads, proc.stdout.decode("utf-8").splitlines())}
        self.assertEqual(rows[1]["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(rows[1]["result"]["capabilities"]["extensions"]["io.modelcontextprotocol/ui"], {})
        self.assertTrue(rows[1]["result"]["serverInfo"].get("icons"))
        tools = {t["name"]: t for t in rows[3]["result"]["tools"]}
        self.assertEqual(len(tools), 14)
        self.assertIn("antigravity_sync_desktop", tools)
        self.assertIn("antigravity_set_auto_compact", tools)
        self.assertEqual(
            tools["antigravity_sidebar"]["_meta"]["openai/ui"]["entrypoints"],
            [{"type": "global"}],
        )
        self.assertTrue(tools["antigravity_sidebar"].get("icons"))
        self.assertEqual(
            tools["antigravity_panel"]["_meta"]["openai/ui"]["entrypoints"],
            [{"type": "thread"}],
        )
        self.assertTrue(tools["antigravity_panel"].get("icons"))
        self.assertEqual(tools["antigravity_panel_data"]["_meta"]["ui"]["visibility"], ["app"])
        self.assertEqual(tools["antigravity_panel_send"]["_meta"]["ui"]["visibility"], ["app"])

        res_list = rows[4]["result"]["resources"]
        self.assertEqual(res_list[0]["mimeType"], "text/html;profile=mcp-app")
        content = rows[5]["result"]["contents"][0]
        self.assertEqual(content["mimeType"], "text/html;profile=mcp-app")
        self.assertEqual(content["_meta"]["openai/ui"]["preferredDisplayMode"], "fullscreen")
        self.assertIn("window.__MCP_EXT_APPS__", content["text"])
        self.assertEqual(rows[6]["result"], {"resourceTemplates": []})

    def test_mcp_panel_and_read_session_with_meta_thread(self):
        cid = "ag-conv-meta-1"
        log_dir = self.ag_app / "brain" / cid / ".system_generated" / "logs"
        log_dir.mkdir(parents=True)
        (log_dir / "transcript.jsonl").write_text(
            json.dumps({"step_index": 0, "type": "USER_INPUT", "status": "DONE", "content": "Hello AG"}) + "\n"
            + json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "Hi Codex"}) + "\n",
            encoding="utf-8",
        )
        bridge_store.upsert_session(
            "antigravity",
            cid,
            parent_host="codex",
            parent_session_id="codex-tid-77",
            workdir=str(self.repo),
            status="ok",
            backend="desktop-sidecar",
            explicit_dir=self.bridge,
        )

        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "antigravity_panel",
                    "arguments": {},
                    "_meta": {"threadId": "codex-tid-77", "sessionId": "codex-tid-77"},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "antigravity_read_session",
                    "arguments": {"conversation_id": cid},
                },
            },
        ]
        payload = "".join(json.dumps(r) + "\n" for r in requests).encode("utf-8")
        proc = subprocess.run(
            [sys.executable, "-I", "-B", str(MCP)],
            input=payload,
            env=os.environ.copy(),
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        rows = {row["id"]: row for row in map(json.loads, proc.stdout.decode("utf-8").splitlines())}
        panel = rows[2]["result"]["structuredContent"]
        self.assertEqual(panel["snapshot"]["active_thread_id"], "codex-tid-77")
        self.assertEqual(len(panel["snapshot"]["runs"]), 1)

        read_res = rows[3]["result"]["structuredContent"]
        self.assertEqual(read_res["turns"][0]["user_prompt"], "Hello AG")
        self.assertEqual(read_res["turns"][0]["assistant_reply"], "Hi Codex")

    def test_mcp_set_auto_compact_persists_and_reflects_in_snapshot(self):
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", str(MCP)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=os.environ.copy(),
        )
        try:
            def call(req_obj):
                proc.stdin.write((json.dumps(req_obj) + "\n").encode("utf-8"))
                proc.stdin.flush()
                line = proc.stdout.readline()
                if not line:
                    self.fail(proc.stderr.read().decode("utf-8", "replace"))
                return json.loads(line.decode("utf-8"))

            call({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}})
            set_resp = call({
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "antigravity_set_auto_compact",
                    "arguments": {"enabled": True, "threshold_percent": 75},
                },
            })
            snap_resp = call({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "antigravity_panel_data",
                    "arguments": {"action": "snapshot", "scope": "all"},
                },
            })
        finally:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
            stderr_out = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()
        self.assertEqual(proc.returncode, 0, stderr_out)
        set_msg = set_resp["result"]
        self.assertFalse(set_msg["isError"], set_msg)
        self.assertTrue(set_msg["structuredContent"]["autoCompact"]["enabled"])
        self.assertEqual(set_msg["structuredContent"]["autoCompact"]["thresholdPercent"], 75)
        snap = snap_resp["result"]["structuredContent"]
        self.assertTrue(snap["auto_compact"]["enabled"])
        self.assertEqual(snap["auto_compact"]["thresholdPercent"], 75)

    def test_mcp_panel_send_allows_empty_workdir_on_desktop_sidecar(self):
        cid = "ag-conv-noworkdir-1"
        log_dir = self.ag_app / "brain" / cid / ".system_generated" / "logs"
        log_dir.mkdir(parents=True)
        (log_dir / "transcript.jsonl").write_text(
            json.dumps({"step_index": 0, "type": "USER_INPUT", "status": "DONE", "content": "No workdir session"}) + "\n"
            + json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "Ready"}) + "\n",
            encoding="utf-8",
        )
        bridge_store.write_heartbeat("antigravity-desktop-sidecar", {"conversation_service": True}, explicit_dir=self.bridge)

        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "antigravity_panel_send",
                    "arguments": {"conversation_id": cid, "prompt": "Continue on Desktop"},
                },
            },
        ]
        payload = "".join(json.dumps(r) + "\n" for r in requests).encode("utf-8")
        proc = subprocess.run(
            [sys.executable, "-I", "-B", str(MCP)],
            input=payload,
            env=os.environ.copy(),
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        rows = {row["id"]: row for row in map(json.loads, proc.stdout.decode("utf-8").splitlines())}
        send_msg = rows[2]["result"]
        self.assertFalse(send_msg["isError"], send_msg)
        sc = send_msg["structuredContent"]
        self.assertEqual(sc["backend"], "desktop-sidecar")
        self.assertTrue(sc["accepted"])
        rdir = Path(sc["run_dir"])
        (rdir / "cancel.request").write_text("1", encoding="utf-8")
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            job = bridge_store.claim_next_job("antigravity", explicit_dir=self.bridge)
            if job:
                bridge_store.complete_job(job["job_id"], error="test cleanup", explicit_dir=self.bridge)
            st = antigravity_backend.status_run(str(rdir))
            if st.get("status") in antigravity_sessions.TERMINAL_STATUSES:
                break
            time.sleep(0.05)


if __name__ == "__main__":
    unittest.main()
