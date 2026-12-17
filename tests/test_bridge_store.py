import json
import unittest

from _support import IsolatedCETestCase
from ce import bridge_store


class BridgeStoreTests(IsolatedCETestCase):
    def test_project_matching_and_session_linking(self):
        sub = self.repo / "apps" / "api"
        sub.mkdir(parents=True)
        self.assertEqual(
            bridge_store.normalize_workspace_key(self.repo),
            bridge_store.normalize_workspace_key(self.repo.as_uri()),
        )

        (self.ag_cfg / "projects").mkdir(parents=True, exist_ok=True)
        (self.ag_cfg / "projects" / "ag-proj-1.json").write_text(
            json.dumps({
                "id": "ag-proj-1",
                "name": "DemoRepo",
                "projectResources": {"folders": [{"uri": self.repo.as_uri()}]},
            }),
            encoding="utf-8",
        )
        matched = bridge_store.match_antigravity_project_id(sub, self.ag_cfg, explicit_dir=self.bridge)
        self.assertEqual(matched, "ag-proj-1")

        bridge_store.upsert_project(self.repo, antigravity_project_id="ag-proj-1", explicit_dir=self.bridge)
        proj = bridge_store.get_project(self.repo, explicit_dir=self.bridge)
        self.assertEqual(proj["antigravity_project_id"], "ag-proj-1")

        bridge_store.upsert_session(
            "antigravity",
            "conv-100",
            parent_host="codex",
            parent_session_id="codex-thread-1",
            workdir=str(self.repo),
            lane="backend",
            status="ok",
            backend="desktop-sidecar",
            explicit_dir=self.bridge,
        )
        rows = bridge_store.list_sessions(host="antigravity", parent_host="codex", parent_session_id="codex-thread-1", explicit_dir=self.bridge)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["session_id"], "conv-100")

    def test_jobs_and_heartbeats(self):
        bridge_store.write_heartbeat("antigravity-desktop-sidecar", {"conversation_service": True}, explicit_dir=self.bridge)
        self.assertTrue(bridge_store.is_sidecar_alive(explicit_dir=self.bridge))
        jid = bridge_store.enqueue_job("antigravity", "ping", {"hello": "world"}, explicit_dir=self.bridge)
        claimed = bridge_store.claim_next_job("antigravity", explicit_dir=self.bridge)
        self.assertEqual(claimed["job_id"], jid)
        bridge_store.complete_job(jid, result={"ok": True}, explicit_dir=self.bridge)
        done = bridge_store.wait_job(jid, timeout_s=1.0, explicit_dir=self.bridge)
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["result"], {"ok": True})


if __name__ == "__main__":
    unittest.main()
