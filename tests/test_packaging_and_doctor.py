import json
import sys
import unittest

from _support import IsolatedCETestCase, REPO
from ce.doctor import run_doctor
from ce.installer import unmerge_hooks_file

sys.path.insert(0, str(REPO / "scripts"))
import build_dist  # noqa: E402


class PackagingAndDoctorTests(IsolatedCETestCase):
    def test_validate_package_and_doctor(self):
        stem = build_dist.validate_package()
        self.assertTrue(stem.startswith("codex-enhanced-3."))
        report = run_doctor(explicit_codex_home=self.codex, explicit_data_dir=self.data, probe_mcp=True)
        self.assertTrue(report["ok"], report)
        by_name = {c["name"]: c for c in report["checks"]}
        self.assertEqual(by_name["manifest"]["status"], "PASS")
        self.assertEqual(by_name["pure_tool_hygiene"]["status"], "PASS")
        self.assertEqual(by_name["mcp_config"]["status"], "PASS")
        self.assertEqual(by_name["monitor_ui"]["status"], "PASS")
        self.assertEqual(by_name["mcp_handshake"]["status"], "PASS")

    def test_unmerge_legacy_hooks_preserves_other_hooks(self):
        hooks_file = self.codex / "hooks.json"
        hooks_file.write_text(
            json.dumps({
                "hooks": {
                    "Stop": [
                        {"hooks": [{"type": "command", "command": "python3 /opt/ce/ce_hook.py --source user-hooks"}]},
                        {"hooks": [{"type": "command", "command": "python3 /opt/other/hook.py"}]},
                    ]
                }
            }),
            encoding="utf-8",
        )
        res = unmerge_hooks_file(hooks_file)
        self.assertTrue(res["changed"])
        saved = json.loads(hooks_file.read_text(encoding="utf-8"))
        self.assertEqual(len(saved["hooks"]["Stop"]), 1)
        self.assertIn("other/hook.py", saved["hooks"]["Stop"][0]["hooks"][0]["command"])


if __name__ == "__main__":
    unittest.main()
