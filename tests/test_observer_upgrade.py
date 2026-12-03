"""Only stock legacy CE skills in the selected cache can be removed."""
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from _support import IsolatedCETestCase, PLUGIN
from ce.installer import install_plugin


_V1_DELIVER_AGENT = b'''interface:
  display_name: "CE Deliver"
  short_description: "End-to-end delivery with Task Ledger tracking"
  default_prompt: "Deliver this task end-to-end with verified acceptance criteria"
'''


class ObserverUpgradeTests(IsolatedCETestCase):
    def legacy_path(self, version):
        return (self.codex / "plugins" / "cache" / "codex-enhanced-local" /
                "codex-enhanced" / version / "skills" / "ce-deliver")

    def seed_stock(self, path, *, crlf=False):
        (path / "agents").mkdir(parents=True)
        source = PLUGIN / "manual-skills" / "ce-deliver" / "SKILL.md"
        if not source.is_file():
            source = PLUGIN / "skills" / "ce-deliver" / "SKILL.md"
        skill = source.read_bytes()
        if crlf:
            skill = skill.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        (path / "SKILL.md").write_bytes(skill)
        (path / "agents" / "openai.yaml").write_bytes(_V1_DELIVER_AGENT)

    def test_dry_run_and_upgrade_audit_never_remove_custom_or_stock_skills(self):
        stock = self.legacy_path("1.0.2")
        modified = self.legacy_path("1.0.1")
        custom = self.legacy_path("1.0.0")
        personal = self.codex / "skills" / "ce-deliver"
        other = self.codex / "plugins" / "cache" / "another-market" / "codex-enhanced" / "1.0.2" / "skills" / "ce-deliver"
        for p in (stock, modified, custom, personal, other):
            self.seed_stock(p, crlf=(p == stock))
        (modified / "SKILL.md").write_text("User edited this", encoding="utf-8")
        (custom / "custom-notes.txt").write_text("Preserve me", encoding="utf-8")
        with patch("ce.installer.find_codex_binary", return_value=Path(sys.executable)), patch(
            "ce.installer._run_codex_cli"
        ) as native:
            for dry_run in (True, False):
                report = install_plugin(self.codex, dry_run=dry_run)
                self.assertTrue(report["native_update_blocked"])
                self.assertIs(report["ok"], dry_run)
                step = next(x for x in report["steps"] if x["step"] == "legacy_ce_skill_audit")
                self.assertEqual(len(step["stock"]), 2)
                self.assertTrue(step["read_only"])
                self.assertEqual(len(step["retained"]), 2)
            native.assert_not_called()
        for scope in (stock, modified, custom, personal, other):
            self.assertTrue((scope / "SKILL.md").is_file())
            self.assertEqual((scope / "agents" / "openai.yaml").read_bytes(), _V1_DELIVER_AGENT)
        self.assertEqual((custom / "custom-notes.txt").read_text(), "Preserve me")

    def test_stock_legacy_paths_are_reported_not_removed_by_ce(self):
        stock = self.legacy_path("1.0.2")
        self.seed_stock(stock)
        with patch("ce.installer.find_codex_binary", return_value=Path(sys.executable)), patch(
            "ce.installer._run_codex_cli", return_value=subprocess.CompletedProcess([], 0, "{}", "")
        ) as native:
            report = install_plugin(self.codex)
            self.assertTrue(report["ok"])
            self.assertEqual(native.call_count, 2)
        self.assertTrue(any("prune" in step for step in report["next_steps"]))
        self.assertTrue((stock / "SKILL.md").is_file())
        self.assertTrue((stock / "agents" / "openai.yaml").is_file())

    def test_linked_and_unknown_cached_entries_are_diagnosed_not_mutated(self):
        outside = self.root / "outside-stock"
        self.seed_stock(outside)
        linked = self.legacy_path("1.0.2")
        linked.parent.mkdir(parents=True)
        try:
            linked.symlink_to(outside, target_is_directory=True)
        except (NotImplementedError, OSError):
            self.skipTest("symlink creation unavailable")
        with patch("ce.installer.find_codex_binary", return_value=Path(sys.executable)):
            preview = install_plugin(self.codex, dry_run=True)
        step = next((x for x in preview["steps"] if x.get("step") == "legacy_ce_skill_audit"), None)
        self.assertIsNotNone(step)
        self.assertFalse(step["stock"])
        self.assertTrue(any(row["reason"] == "linked_or_inaccessible" for row in step["retained"]))
        from ce.doctor import run_doctor
        with patch("ce.doctor.find_codex_binary", return_value=None):
            report = run_doctor(self.codex, self.data)
        self.assertEqual(report["mode"], "observer")
        check = next(row for row in report["checks"] if row["name"] == "skills")
        self.assertEqual(check["status"], "WARN")
        self.assertIn("review", check["detail"].lower())
        self.assertTrue((outside / "SKILL.md").is_file())

    def test_doctor_labels_previous_bridge_scope_not_new_version(self):
        from ce import __version__
        from ce.doctor import run_doctor
        project = self.root / "project"
        (project / ".codex").mkdir(parents=True)
        for f, versions in ((self.codex / "hooks.json", ["1.0.2", __version__]),
                            (project / ".codex" / "hooks.json", [__version__])):
            f.write_text(json.dumps({
                "hooks": {"Stop": [{"hooks": [{
                    "command": f"python /legacy/plugins/cache/codex-enhanced-local/codex-enhanced/{ver}/scripts/ce_hook.py",
                } for ver in versions]}]},
            }), encoding="utf-8")
        with patch("ce.doctor.find_codex_binary", return_value=None):
            report = run_doctor(self.codex, self.data, explicit_project=project)
        check = next(row for row in report["checks"] if row["name"] == "older_hook_bridges")
        self.assertEqual(check["evidence"]["versions_by_scope"], {"user": ["1.0.2"]})

    def test_doctor_reads_mode_from_selected_codex_home(self):
        from ce.doctor import run_doctor
        selected = self.root / "different-codex"
        (selected / "plugins/cache/codex-enhanced-local/codex-enhanced").mkdir(parents=True)
        data = selected / "plugins/data/codex-enhanced-codex-enhanced-local"
        data.mkdir(parents=True)
        (data / "config.json").write_text('{"modules":{"modelIntervention":true}}', encoding="utf-8")
        with patch.dict(os.environ, {"CODEX_ENHANCED_DATA": ""}), patch(
            "ce.doctor.find_codex_binary", return_value=None
        ):
            report = run_doctor(selected)
        self.assertEqual(report["mode"], "legacy")
        self.assertEqual(Path(report["data_dir"]), data)
