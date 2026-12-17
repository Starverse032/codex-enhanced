import json
import os
import subprocess
import sys
import unittest

from _support import IsolatedCETestCase, MCP
from ce import bridge_store


class McpServerAndPanelTests(IsolatedCETestCase):
    def test_isolated_mcp_handshake_tools_and_ui_resource(self):
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2026-07-28"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "resources/list"},
            {"jsonrpc": "2.0", "id": 5, "method": "resources/read", "params": {"uri": "ui://codex-enhanced/antigravity-monitor.html"}},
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
        self.assertEqual(len(tools), 12)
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


if __name__ == "__main__":
    unittest.main()
