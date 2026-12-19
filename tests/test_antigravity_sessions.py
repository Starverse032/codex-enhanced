import json
import unittest

from _support import IsolatedCETestCase, PLUGIN
from ce import antigravity_sessions, bridge_store


class AntigravitySessionTests(IsolatedCETestCase):
    def test_parse_official_transcript_and_strip_metadata_tags(self):
        cid = "11112222-3333-4444-5555-666677778888"
        log_dir = self.ag_app / "brain" / cid / ".system_generated" / "logs"
        log_dir.mkdir(parents=True)
        (log_dir / "transcript.jsonl").write_text(
            "\n".join([
                json.dumps({
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "status": "DONE",
                    "created_at": "2026-12-17T08:00:00Z",
                    "content": "<USER_REQUEST>\nReview auth.py\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nlocal time\n</ADDITIONAL_METADATA>",
                }),
                json.dumps({
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "created_at": "2026-12-17T08:00:05Z",
                    "model": "gemini-4-neon-high",
                    "input_tokens": 1200,
                    "output_tokens": 300,
                    "cache_read_tokens": 400,
                    "thinking": "Reading auth.py first",
                    "content": "Found 1 bug in auth.py.",
                    "tool_calls": [{"name": "read_file", "args": {"Path": "auth.py"}}],
                }),
            ]) + "\n",
            encoding="utf-8",
        )
        parsed = antigravity_sessions.parse_antigravity_transcript(cid, roots=[self.ag_app], include_tool_calls=True)
        self.assertTrue(parsed["found"])
        self.assertEqual(parsed["model"], "gemini-4-neon-high")
        self.assertEqual(parsed["usage"]["input_tokens"], 1200)
        self.assertEqual(len(parsed["turns"]), 1)
        self.assertEqual(parsed["turns"][0]["user_prompt"], "Review auth.py")
        self.assertEqual(parsed["turns"][0]["assistant_reply"], "Found 1 bug in auth.py.")
        self.assertEqual(parsed["turns"][0]["steps"][0]["name"], "read_file")

    def test_snapshot_and_detail_merge_and_html_bundle(self):
        bridge_store.upsert_session(
            "antigravity",
            "ag-conv-9",
            parent_host="codex",
            parent_session_id="codex-t-9",
            workdir=str(self.repo),
            title="Fix API",
            status="ok",
            backend="desktop-sidecar",
            model="gemini-4-neon-high",
            explicit_dir=self.bridge,
        )
        snap = antigravity_sessions.collect_monitor_snapshot(
            scope="current",
            parent_thread_id="codex-t-9",
            bridge_dir=self.bridge,
            state_dir=self.data,
        )
        self.assertEqual(len(snap["runs"]), 1)
        self.assertEqual(snap["runs"][0]["conversation_id"], "ag-conv-9")
        self.assertFalse(snap["runs"][0]["desktop_synced"])

        other_snap = antigravity_sessions.collect_monitor_snapshot(
            scope="current",
            parent_thread_id="codex-other",
            bridge_dir=self.bridge,
            state_dir=self.data,
        )
        self.assertEqual(len(other_snap["runs"]), 0)

        html = antigravity_sessions.render_monitor_html(PLUGIN)
        self.assertTrue(html.startswith("<!DOCTYPE html>"))
        self.assertIn("window.__MCP_EXT_APPS__", html)
        self.assertIn("#1a73e8", html.lower())

    def test_bridge_host_session_enriched_from_transcript_and_desktop_scan(self):
        host_cid = "ag-host-conv-1"
        host_log = self.ag_app / "brain" / host_cid / ".system_generated" / "logs"
        host_log.mkdir(parents=True)
        (host_log / "transcript.jsonl").write_text(
            "\n".join([
                json.dumps({"step_index": 0, "type": "USER_INPUT", "status": "DONE", "created_at": "2026-12-17T08:00:00Z", "content": "Inspect server logs"}),
                json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": "2026-12-17T08:00:06Z", "model": "gemini-4-neon-high", "content": "Done fixing bug"}),
            ]) + "\n",
            encoding="utf-8",
        )
        bridge_store.upsert_session(
            "antigravity",
            host_cid,
            workdir=str(self.repo),
            status="running",
            backend="antigravity-host",
            explicit_dir=self.bridge,
        )

        desk_cid = "ag-desk-only-2"
        desk_log = self.ag_app / "brain" / desk_cid / ".system_generated" / "logs"
        desk_log.mkdir(parents=True)
        (desk_log / "transcript.jsonl").write_text(
            "\n".join([
                json.dumps({"step_index": 0, "type": "USER_INPUT", "status": "DONE", "content": "Desktop standalone task"}),
                json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "Standalone reply"}),
            ]) + "\n",
            encoding="utf-8",
        )

        snap = antigravity_sessions.collect_monitor_snapshot(
            scope="all",
            bridge_dir=self.bridge,
            state_dir=self.data,
        )
        by_cid = {r["conversation_id"]: r for r in snap["runs"]}
        self.assertIn(host_cid, by_cid)
        self.assertEqual(by_cid[host_cid]["display_title"], "Inspect server logs")
        self.assertEqual(by_cid[host_cid]["status"], "ok")
        self.assertFalse(by_cid[host_cid]["active"])
        self.assertEqual(by_cid[host_cid]["last_message_preview"], "Done fixing bug")

        self.assertIn(desk_cid, by_cid)
        self.assertEqual(by_cid[desk_cid]["display_title"], "Desktop standalone task")
        self.assertTrue(by_cid[desk_cid]["desktop_synced"])

    def test_deduplicates_local_run_and_phantom_bridge_run_id_rows(self):
        run_id = "0123456789abcdef0123456789abcdef"
        real_cid = "11111111-2222-3333-4444-555555555555"
        run_dir = self.data / "runs" / "20261220T000001Z-0123456789ab"
        run_dir.mkdir(parents=True)
        (run_dir / "request.json").write_text(
            json.dumps({
                "run_id": run_id,
                "run_dir": str(run_dir),
                "workdir": str(self.repo),
                "task": "Fix bug",
                "title": "Bug fix task",
                "backend": "desktop",
                "sync_desktop": False,
                "parent_thread_id": "codex-parent-dedup",
                "created_at": 1797700000.0,
            }),
            encoding="utf-8",
        )
        (run_dir / "result.json").write_text(
            json.dumps({
                "run_id": run_id,
                "run_dir": str(run_dir),
                "status": "running",
                "backend": "desktop-sidecar",
                "desktop_synced": False,
                "conversation_id": "",
                "updated_at": 1797700001.0,
            }),
            encoding="utf-8",
        )
        (run_dir / "progress.json").write_text(
            json.dumps({"conversation_id": real_cid, "phase": "running", "updated_at": 1797700002.0}),
            encoding="utf-8",
        )
        # Legacy phantom 32-hex run_id row AND real UUID row both sharing run_dir
        bridge_store.upsert_session(
            "antigravity",
            run_id,
            parent_host="codex",
            parent_session_id="codex-parent-dedup",
            workdir=str(self.repo),
            title="Bug fix task",
            status="running",
            backend="desktop-sidecar",
            run_dir=str(run_dir),
            explicit_dir=self.bridge,
        )
        bridge_store.upsert_session(
            "antigravity",
            real_cid,
            parent_host="codex",
            parent_session_id="codex-parent-dedup",
            workdir=str(self.repo),
            title="Bug fix task",
            status="running",
            backend="desktop-sidecar",
            run_dir=str(run_dir),
            explicit_dir=self.bridge,
        )
        # Also a failed run with no local progress cid and only a phantom 32-hex row
        snap = antigravity_sessions.collect_monitor_snapshot(
            scope="current",
            parent_thread_id="codex-parent-dedup",
            bridge_dir=self.bridge,
            state_dir=self.data,
        )
        self.assertEqual(len(snap["runs"]), 1)
        self.assertEqual(snap["runs"][0]["conversation_id"], real_cid)
        self.assertFalse(snap["runs"][0]["desktop_synced"])


if __name__ == "__main__":
    unittest.main()
