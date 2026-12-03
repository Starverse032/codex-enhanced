"""Real Codex CLI integration test (isolated temporary CODEX_HOME)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from _support import CLI, SCRIPTS  # noqa: E402

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
from ce.doctor import find_codex_binary  # noqa: E402


def _run_cli(args: list[str], data_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), "--data-dir", str(data_dir), *args],
        capture_output=True,
        text=True,
        timeout=60,
    )


class TestCodexRealIntegration(unittest.TestCase):
    def test_install_doctor_and_uninstall_isolated(self) -> None:
        if find_codex_binary() is None:
            self.skipTest("codex binary not installed on this machine")

        with tempfile.TemporaryDirectory(prefix="ce-real-int-") as tmp:
            c_home = Path(tmp) / "codex_home"
            d_dir = Path(tmp) / "ce_data"
            c_home.mkdir()
            d_dir.mkdir()
            (c_home / "config.toml").write_text('[features]\nhooks = true\n', encoding="utf-8")

            # Seed an existing non-CE hook (e.g. ClawdPet-like) to verify preservation
            dummy_hooks = {
                "hooks": {
                    "Stop": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "echo existing-user-hook",
                                    "timeout": 3,
                                }
                            ]
                        }
                    ]
                }
            }
            (c_home / "hooks.json").write_text(json.dumps(dummy_hooks, indent=2), encoding="utf-8")

            # 1. Install plugin + register user hooks bridge
            r_inst = _run_cli(
                ["install", "--codex-home", str(c_home), "--register-user-hooks"],
                data_dir=d_dir,
            )
            self.assertEqual(r_inst.returncode, 0, msg=r_inst.stderr or r_inst.stdout)
            inst_out = json.loads(r_inst.stdout)
            self.assertTrue(inst_out["ok"])

            # Inspect the native cache, not just the source manifest.
            from ce import __version__
            selected = (c_home / "plugins" / "cache" / "codex-enhanced-local" /
                        "codex-enhanced" / __version__)
            cached_manifest = json.loads((selected / "plugin.json").read_text(encoding="utf-8"))
            self.assertEqual(cached_manifest["version"], __version__)
            self.assertFalse((selected / "skills").exists())
            self.assertNotIn("onboardingSkill", cached_manifest["extensions"]["com.openai"])

            # Verify plugin enabled in config.toml
            toml_txt = (c_home / "config.toml").read_text(encoding="utf-8")
            self.assertIn("codex-enhanced@codex-enhanced-local", toml_txt)

            # Verify hooks.json has both existing hook and CE hooks
            merged = json.loads((c_home / "hooks.json").read_text(encoding="utf-8"))
            stop_cmds = [
                h.get("command", "")
                for g in merged["hooks"]["Stop"]
                for h in g["hooks"]
            ]
            self.assertIn("echo existing-user-hook", stop_cmds)
            self.assertTrue(any("ce_hook.py" in c for c in stop_cmds))

            # 2. Run doctor --json against isolated CODEX_HOME
            r_doc = _run_cli(["doctor", "--codex-home", str(c_home), "--json"], data_dir=d_dir)
            self.assertEqual(r_doc.returncode, 0, msg=r_doc.stdout)
            doc = json.loads(r_doc.stdout)
            self.assertTrue(doc["ok"])
            by_name = {c["name"]: c for c in doc["checks"]}
            self.assertEqual(by_name["codex_plugin_registration"]["status"], "PASS")
            self.assertEqual(by_name["user_hooks_bridge"]["status"], "PASS")

            # 3. Uninstall and verify clean removal + preservation of dummy hook
            r_uninst = _run_cli(["uninstall", "--codex-home", str(c_home)], data_dir=d_dir)
            self.assertEqual(r_uninst.returncode, 0, msg=r_uninst.stderr or r_uninst.stdout)

            after_hooks = json.loads((c_home / "hooks.json").read_text(encoding="utf-8"))
            after_stop_cmds = [
                h.get("command", "")
                for g in after_hooks.get("hooks", {}).get("Stop", [])
                for h in g.get("hooks", [])
            ]
            self.assertIn("echo existing-user-hook", after_stop_cmds)
            self.assertFalse(any("ce_hook.py" in c for c in after_stop_cmds))


if __name__ == "__main__":
    unittest.main()
