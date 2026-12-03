import hashlib
import json
import shutil
import zipfile
from pathlib import Path
from unittest.mock import patch

from _support import CLI, PLUGIN, REPO, SCRIPTS, IsolatedCETestCase
from ce.installer import merge_hooks_file, unmerge_hooks_file


class DoctorAndPackagingTests(IsolatedCETestCase):
    def test_doctor_cli_json_checks_isolated_installation(self):
        (self.codex / "config.toml").write_text(
            '[plugins."codex-enhanced@fixture"]\nenabled = true\n', encoding="utf-8",
        )
        (self.codex / "AGENTS.md").write_text("Local test fixture.\n", encoding="utf-8")
        result = self._isolated_doctor_cli("--json")
        report = json.loads(self.successful_stdout(result))
        self.assertEqual(set(report), {"ok", "mode", "plugin_root", "codex_home", "data_dir", "checks"})
        self.assertEqual(report["mode"], "observer")
        self.assertIs(report["ok"], True)
        self.assertEqual(Path(report["plugin_root"]), PLUGIN)
        self.assertEqual(Path(report["codex_home"]), self.codex)
        self.assertEqual(Path(report["data_dir"]), self.data)
        checks = {check["name"]: check for check in report["checks"]}
        for name in ("manifest", "plugin_hooks_file", "skills", "config", "data_dir",
                     "codex_plugin_registration", "hook_errors"):
            with self.subTest(check=name):
                self.assertEqual(checks[name]["status"], "PASS")
        self.assertEqual(checks["codex_cli"]["status"], "WARN")
        self.assertEqual(checks["global_agents_md"]["status"], "INFO")
        self.assertFalse((self.data / ".write_probe").exists())

    def test_doctor_distinguishes_registration_from_host_trust_and_runtime(self):
        self._write_test_hook_bridge(self.codex / "hooks.json", "user-hooks")
        for trust_record in (
            "",
            "[hooks.state.'/somewhere/else/hooks.json:Stop:0']\n"
            'trusted_hash = "unrelated-approval"\n',
        ):
            with self.subTest(unrelated_approval=bool(trust_record)):
                (self.codex / "config.toml").write_text(trust_record, encoding="utf-8")
                checks = self._run_isolated_doctor()
                registered = checks["user_hooks_bridge"]
                self.assertEqual(registered["status"], "PASS")
                self.assertEqual(registered["evidence"]["handlers"], 1)
                self.assertEqual(registered["evidence"]["events"], ["SessionStart"])
                self.assertIn("configuration only", registered["detail"])
                self.assertEqual(checks["hook_trust"]["status"], "UNKNOWN")
                self.assertIn("/hooks", checks["hook_trust"]["next_action"])
                self.assertNotIn("unrelated-approval", json.dumps(checks))
                self.assertEqual(checks["hook_runtime"]["status"], "UNKNOWN")

    def test_doctor_separates_project_bridge_from_user_and_plugin_config(self):
        project = self.root / "a-project"
        self._write_test_hook_bridge(project / ".codex" / "hooks.json", "project-hooks")

        report = json.loads(self.successful_stdout(self._isolated_doctor_cli("--project", project, "--json")))
        checks = {check["name"]: check for check in report["checks"]}
        self.assertEqual(checks["project_hooks_bridge"]["status"], "PASS")
        self.assertEqual(checks["project_hooks_bridge"]["scope"], "project")
        self.assertEqual(checks["project_hooks_bridge"]["evidence"]["handlers"], 1)
        self.assertEqual(checks["user_hooks_bridge"]["status"], "INFO")
        self.assertEqual(checks["codex_plugin_registration"]["status"], "INFO")
        self.assertEqual(checks["hook_trust"]["status"], "UNKNOWN")
        self.assertEqual(checks["hook_runtime"]["status"], "UNKNOWN")

        text_report = self.successful_stdout(self._isolated_doctor_cli("--project", project)).decode("utf-8")
        self.assertIn("[UNKNOWN] hook_trust", text_report)
        self.assertIn("Next: Review the CE handlers", text_report)

    def test_doctor_warns_when_hook_registration_cannot_be_read(self):
        (self.codex / "hooks.json").write_text('{"hooks": [1, 2]}', encoding="utf-8")

        checks = self._run_isolated_doctor()
        self.assertEqual(checks["user_hooks_bridge"]["status"], "WARN")
        self.assertIn("not verified", checks["user_hooks_bridge"]["detail"])

    def _write_test_hook_bridge(self, path, source):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [{
            "type": "command",
            "command": f'python3 -I -B "/fixture/ce_hook.py" --source {source}',
        }]}]}}), encoding="utf-8")

    def _isolated_doctor_cli(self, *options):
        # Only replace native Codex discovery so the CLI cannot probe a host installation.
        doctor_entry = """
import runpy
import sys
from unittest.mock import patch

scripts, cli, *args = sys.argv[1:]
sys.path.insert(0, scripts)
sys.argv = [cli, *args]
with patch("ce.doctor.find_codex_binary", return_value=None):
    runpy.run_path(cli, run_name="__main__")
"""
        return self.run_python("-c", doctor_entry, SCRIPTS, CLI, "doctor", *options)

    def _run_isolated_doctor(self):
        from ce.doctor import run_doctor

        with patch("ce.doctor.find_codex_binary", return_value=None):
            report = run_doctor(self.codex, self.data)
        return {check["name"]: check for check in report["checks"]}

    def test_stats_all_aggregates_real_hook_metrics(self):
        self.assertEqual(self.cli("stats", "--all")["session_count"], 0)
        for sid, status, usage, latency, exit_code in (
            ("first", "completed", {"input_tokens": 10, "output_tokens": 4, "total_tokens": 14}, 35, 0),
            ("second", "failed", {"input_tokens": 3, "output_tokens": 1, "total_tokens": 4}, 20, 1),
        ):
            model = {"session_id": sid, "request_id": "request-1", "kind": "sampling"}
            self.event("PreModelRequest", **model)
            self.event("PostModelRequest", **model, status=status, token_usage=usage, latency_ms=latency)
            self.event("PostToolUse", session_id=sid, tool_name="exec_command", tool_use_id="check",
                       tool_input={"cmd": "python -m unittest"}, tool_response={"exit_code": exit_code})

        stats = self.cli("stats", "--all")
        self.assertIsNone(stats["session_id"])
        self.assertEqual(stats["session_count"], 2)
        self.assertIn("2 sessions", stats["summary"])
        metrics = stats["metrics"]
        for key, expected in {
            "model_requests": 2, "model_failures": 1, "model_latency_ms_total": 55,
            "tool_calls": 2, "tool_failures": 1, "hook_calls": 6,
        }.items():
            self.assertEqual(metrics[key], expected, key)
        self.assertEqual(metrics["token_usage"], {
            "input_tokens": 13, "cached_input_tokens": 0, "output_tokens": 5,
            "reasoning_output_tokens": 0, "total_tokens": 18,
        })
        single = self.cli("stats", "--session-id", "second")
        self.assertEqual(single["session_id"], "second")
        self.assertEqual(single["session_count"], 1)
        self.assertEqual(single["metrics"]["token_usage"]["total_tokens"], 4)

    def test_task_cli_sets_updates_verifies_completes_and_clears(self):
        selector = ("--session-id", self.session_id)
        initial = self.cli("task", "set", *selector, "--goal", "Ship the package",
                           "--criteria", "Archive opens", "--pending", "Build", "--pending", "Verify")
        self.assertEqual(initial["status"], "active")
        self.assertEqual(initial["goal"], "Ship the package")
        self.assertEqual(initial["acceptance_criteria"], ["Archive opens"])
        self.assertEqual(initial["pending_items"], ["Build", "Verify"])
        updated = self.cli("task", "update", *selector, "--done", "Build")
        self.assertEqual(updated["completed_items"], ["Build"])
        self.assertEqual(updated["pending_items"], ["Verify"])
        for summary, passed in (("Archive was missing", False), ("Archive opened", True)):
            verified = self.cli("task", "verify", *selector, "--summary", summary,
                                "--passed", str(passed).lower())
            check = verified["verifications"][-1]
            self.assertIs(check["passed"], passed)
            self.assertEqual(check["summary"], summary)
        self.cli("task", "update", *selector, "--done", "Build", "--done", "Verify")
        completed = self.cli("task", "complete", *selector)
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["pending_items"], [])
        self.assertEqual(self.cli("task", "status", *selector), completed)
        self.assertEqual(self.cli("task", "clear", *selector)["status"], "idle")
        self.assertEqual(self.cli("task", "status", *selector)["goal"], "")

    def test_config_cli_show_preset_set_and_reset(self):
        path = self.data / "config.json"
        baseline = self.cli("config", "show")
        self.assertEqual(Path(baseline["path"]), path)
        self.assertEqual(baseline["warnings"], [])
        self.assertEqual(baseline["config"]["preset"], "balanced")
        changed = self.cli("config", "preset", "persistent")
        self.assertEqual(Path(changed["saved"]), path)
        self.assertEqual(changed["preset"], "persistent")
        self.assertEqual(changed["config"]["limits"]["maxContinuations"], 5)
        self.assertEqual(self.cli("config", "set", "modules.completionGate", "false"),
                         {"saved": str(path), "key": "modules.completionGate", "value": False})
        self.assertEqual(self.cli("config", "set", "limits.maxContinuations", "4")["value"], 4)
        saved = self.cli("config", "show")["config"]
        self.assertIs(saved["modules"]["completionGate"], False)
        self.assertEqual(saved["limits"]["maxContinuations"], 4)
        reset = self.cli("config", "reset")
        self.assertEqual(Path(reset["reset"]), path)
        self.assertEqual(reset["config"], baseline["config"])
        self.assertEqual(self.cli("config", "show"), baseline)

    def test_merge_and_unmerge_preserve_clawdpet_hooks_and_backups(self):
        hooks_file = self.codex / "hooks.json"
        clawdpet = {"type": "command", "command": "clawdpet --hook", "timeout": 2}
        foreign = {
            "description": "Existing hooks",
            "hooks": {
                "SessionStart": [{"matcher": "startup", "hooks": [clawdpet]}],
                "Stop": [{"hooks": [clawdpet]}],
            },
        }
        original = {
            **foreign,
            "hooks": {
                **foreign["hooks"],
                "SessionStart": [{"matcher": "startup", "hooks": [
                    clawdpet, {"type": "command", "commandWindows": "python old/ce_hook.py"},
                ]}],
            },
        }
        hooks_file.write_text(json.dumps(original), encoding="utf-8")
        original_bytes = hooks_file.read_bytes()
        hook_script = self.root / "installed plugin" / "scripts" / "ce_hook.py"
        dry = merge_hooks_file(hooks_file, hook_script, dry_run=True)
        self.assertIs(dry["dry_run"], True)
        self.assertIsNone(dry["backup"])
        self.assertEqual(hooks_file.read_bytes(), original_bytes)
        with patch("ce.installer.time.strftime", return_value="20260102-030405"):
            merge = merge_hooks_file(hooks_file, hook_script)
        self.assertEqual(merge["action"], "register_hooks")
        self.assertEqual(Path(merge["target"]), hooks_file)
        backup = Path(merge["backup"])
        self.assertEqual(backup, hooks_file.with_name("hooks.json.ce-backup-20260102-030405.bak"))
        self.assertEqual(backup.read_bytes(), original_bytes)
        merged_bytes = hooks_file.read_bytes()
        merged = json.loads(merged_bytes)
        template = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        self.assertCountEqual(merge["events"], template)
        self.assertEqual(set(merged["hooks"]), set(template))
        self.assertEqual(merged["description"], foreign["description"])
        for event, groups in merged["hooks"].items():
            with self.subTest(event=event):
                existing = foreign["hooks"].get(event, [])
                self.assertEqual(groups[:len(existing)], existing)
                added = groups[len(existing):]
                self.assertEqual(len(added), len(template[event]))
                self.assertEqual(len(added[0]["hooks"]), 1)
                handler = added[0]["hooks"][0]
                import shlex
                import sys
                from ce.installer import _format_windows_command
                py_exe = Path(sys.executable).resolve()
                self.assertEqual(
                    handler["command"],
                    f"python3 -I -B {shlex.quote(hook_script.as_posix())} --source user-hooks",
                )
                self.assertEqual(
                    handler["commandWindows"],
                    _format_windows_command(py_exe, hook_script, "user-hooks"),
                )

        dry_unmerge = unmerge_hooks_file(hooks_file, dry_run=True)
        self.assertIs(dry_unmerge["changed"], True)
        self.assertIsNone(dry_unmerge["backup"])
        self.assertEqual(hooks_file.read_bytes(), merged_bytes)
        with patch("ce.installer.time.strftime", return_value="20260102-030406"):
            removed = unmerge_hooks_file(hooks_file)
        self.assertEqual(removed["action"], "unregister_hooks")
        self.assertIs(removed["changed"], True)
        unmerge_backup = hooks_file.with_name("hooks.json.ce-backup-20260102-030406.bak")
        self.assertEqual(Path(removed["backup"]), unmerge_backup)
        self.assertEqual(unmerge_backup.read_bytes(), merged_bytes)
        self.assertEqual(backup.read_bytes(), original_bytes)
        self.assertEqual(json.loads(hooks_file.read_bytes()), foreign)
        self.assertIs(unmerge_hooks_file(hooks_file)["changed"], False)

    def test_build_dist_produces_verified_versioned_archive_in_temp_copy(self):
        checkout = self.root / "checkout"
        excluded = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo")
        for directory in (".agents/plugins", "plugins/codex-enhanced", "scripts", "docs"):
            shutil.copytree(REPO / directory, checkout / directory, ignore=excluded)
        for filename in ("LICENSE", "CHANGELOG.md", "README.md"):
            source = REPO / filename
            if source.is_file():
                shutil.copy2(source, checkout / filename)

        cache = checkout / "plugins" / "codex-enhanced" / "scripts" / "__pycache__"
        cache.mkdir()
        (cache / "must-not-ship.pyc").write_bytes(b"excluded fixture")
        (checkout / "scripts" / "must-not-ship.pyo").write_bytes(b"excluded fixture")
        result = self.run_python(checkout / "scripts" / "build_dist.py")
        self.assertIn("Built ", self.successful_stdout(result).decode("utf-8"))
        version = json.loads((checkout / "plugins" / "codex-enhanced" / "plugin.json").read_text(encoding="utf-8"))["version"]
        archive = checkout / "dist" / f"codex-enhanced-{version}.zip"
        checksum = archive.with_suffix(".zip.sha256")
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        self.assertEqual(checksum.read_text(encoding="utf-8"), f"{digest}  {archive.name}\n")
        self.assertEqual(set(archive.parent.iterdir()), {archive, checksum})

        prefix = "plugins/codex-enhanced/"
        required = {
            ".agents/plugins/marketplace.json", "LICENSE", "CHANGELOG.md", "docs/CONFIGURATION.md",
            "scripts/build_dist.py", "scripts/install.ps1", "scripts/install.sh",
            *(prefix + name for name in (
                "plugin.json", "hooks/hooks.json", "config/defaults.json", "assets/icon.png",
                "assets/composer-icon.png", "scripts/ce_hook.py", "scripts/ce_cli.py",
                "scripts/ce/completion.py", "scripts/ce/ledger.py", "scripts/ce/focus.py",
            )),
        }
        for skill in ("ce-setup", "ce-deliver", "ce-recover", "ce-doctor"):
            required.update((f"{prefix}manual-skills/{skill}/SKILL.md", f"{prefix}manual-skills/{skill}/agents/openai.yaml"))
        if (checkout / "README.md").is_file():
            required.add("README.md")
        with zipfile.ZipFile(archive) as package:
            self.assertIsNone(package.testzip())
            members = package.namelist()
            self.assertEqual(len(members), len(set(members)))
            self.assertFalse(any(name.startswith(f"{prefix}skills/") for name in members))
            self.assertFalse(required.difference(members), required.difference(members))
            for name in members:
                self.assertNotIn("__pycache__", name)
                self.assertFalse(name.endswith((".pyc", ".pyo")))
                self.assertEqual(package.read(name), (checkout / name).read_bytes())
            self.assertEqual(json.loads(package.read(prefix + "plugin.json"))["version"], version)
