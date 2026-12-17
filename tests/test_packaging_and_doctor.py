import json
import os
from pathlib import Path
import shutil
import sys
import unittest

from _support import IsolatedCETestCase, REPO
from ce.doctor import run_doctor
from ce.installer import _pin_installed_python_command, unmerge_hooks_file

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
        mcp_cfg = json.loads((REPO / "plugins" / "codex-enhanced" / "mcp.json").read_text(encoding="utf-8"))
        srv_cfg = mcp_cfg["mcpServers"]["antigravity"]
        self.assertNotIn("env_vars", srv_cfg)
        self.assertEqual(srv_cfg["env"]["PYTHONDONTWRITEBYTECODE"], "1")

    def test_pin_installed_python_command(self):
        plugin_dir = self.root / "cached-plugin"
        (plugin_dir / "scripts").mkdir(parents=True)
        shutil.copy2(
            REPO / "plugins" / "codex-enhanced" / "scripts" / "mcp_launcher.cmd",
            plugin_dir / "scripts" / "mcp_launcher.cmd",
        )
        src = json.loads((REPO / "plugins" / "codex-enhanced" / "mcp.json").read_text(encoding="utf-8"))
        (plugin_dir / "mcp.json").write_text(json.dumps(src), encoding="utf-8")
        res = _pin_installed_python_command(plugin_dir, codex_home_dir=self.codex)
        self.assertTrue(res["changed"])
        saved = json.loads((plugin_dir / "mcp.json").read_text(encoding="utf-8"))
        saved_srv = saved["mcpServers"]["antigravity"]
        if os.name == "nt":
            self.assertEqual(saved_srv["command"], "cmd.exe")
            self.assertEqual(saved_srv["args"], ["/d", "/s", "/c", "call", r"scripts\mcp_launcher.cmd"])
            self.assertEqual(saved_srv["env"]["CE_PYTHON"], str(Path(sys.executable).resolve()))
            self.assertEqual(saved_srv["env"]["USERPROFILE"], str(Path.home()))
        else:
            self.assertEqual(saved_srv["command"], "python3")
            self.assertTrue(saved_srv["env"]["HOME"])
        self.assertEqual(saved_srv["env"]["CODEX_HOME"], str(self.codex))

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
