"""Observer wire contract and explicit migration regressions."""
import json
from unittest.mock import patch

from _support import EVENTS, HOOK, IsolatedCETestCase
from ce.config import load_config
from ce.ledger import session_transaction


class ObserverModeTests(IsolatedCETestCase):
    def test_default_observer_wires_only_empty_objects_and_keeps_facts(self):
        self.task(acceptance_criteria=["Tests pass"], pending_items=["Review real output"])
        for event in EVENTS:
            extra = {
                "SessionStart": {"source": "compact"},
                "UserPromptSubmit": {"prompt": "Fix the bug and verify the release."},
                "SubagentStart": {"agent_id": "worker"},
                "SubagentStop": {"agent_id": "worker"},
                "PreModelRequest": {"request_id": "one"},
                "PostModelRequest": {
                    "status": "completed", "request_id": "one", "token_usage": {"total_tokens": 14},
                },
                "PreToolUse": {"tool_name": "Bash", "tool_use_id": "check",
                               "tool_input": {"command": "python -m unittest"}},
                "PostToolUse": {"tool_name": "Bash", "tool_use_id": "check",
                                "tool_input": {"command": "python -m unittest"},
                                "tool_response": {"exit_code": 1}},
                "Stop": {"last_assistant_message": "The release is not yet tested."},
            }.get(event, {})
            raw = json.dumps(self.payload(event, **extra)).encode()
            with self.subTest(event=event):
                result = self.run_python(HOOK, stdin=raw)
                self.assertEqual(self.successful_stdout(result), b"{}\n")
        state = self.session()
        self.assertEqual(state["task"]["pending_items"], ["Review real output"])
        self.assertIs(state["turn_state"]["last_verification_passed"], False)
        self.assertEqual(state["subagents"]["worker"]["status"], "completed")
        self.assertEqual(state["metrics"]["token_usage"]["total_tokens"], 14)
        self.assertEqual(state["metrics"]["continuations"], 0)
        self.assertEqual(state["metrics"]["nudges"], 0)
        self.assertEqual(state["metrics"]["blocked_repeats"], 0)
        report = self.task("report")
        self.assertEqual(report["criteria"][0]["status"], "unknown")
        self.assertEqual(report["observations"][-1]["status"], "failed")

    def test_observer_never_denies_ignored_failures_or_runs_a_command(self):
        self.event("UserPromptSubmit", prompt="Modify a file.")
        self.event("PostToolUse", tool_name="apply_patch", tool_use_id="patch",
                   tool_input="*** Begin Patch\n*** Update File: app.py\n*** End Patch",
                   tool_response={"success": True})
        cmd = "python -m unittest"
        with patch("subprocess.run", side_effect=AssertionError("must not launch a command")) as no_run:
            for i in range(5):
                self.assertEqual(self.event("PreToolUse", tool_name="Bash", tool_use_id=f"test-{i}",
                                            tool_input={"command": cmd}), {})
                self.assertEqual(self.event("PostToolUse", tool_name="Bash", tool_use_id=f"test-{i}",
                                            tool_input={"command": cmd},
                                            tool_response={"exit_code": 1}), {})
            self.assertEqual(self.event("Stop", last_assistant_message="Not yet tested."), {})
            no_run.assert_not_called()
        turn = self.session()["turn_state"]
        self.assertEqual(turn["verification_epoch"], 1)
        self.assertIs(turn["last_verification_passed"], False)
        self.assertEqual(turn["continuations_in_turn"], 0)
        self.assertIsNone(turn["verification_prompted_at_edits"])

    def test_expanded_v1_config_is_not_consent_and_is_not_rewritten(self):
        old, _, path = load_config()
        old["modules"].pop("modelIntervention", None)
        old["preset"] = "persistent"
        old["limits"]["maxContinuations"] = 7
        self.data.mkdir()
        before = json.dumps(old).encode()
        path.write_bytes(before)
        self.task(pending_items=["Complete the existing task"])
        self.assertEqual(self.event("UserPromptSubmit", prompt="Implement a parser."), {})
        self.assertEqual(self.event("Stop"), {})
        self.assertEqual(path.read_bytes(), before)
        cfg = self.cli("config", "show")
        self.assertEqual(cfg["mode"], "observer")
        self.assertIs(cfg["config"]["modules"]["modelIntervention"], False)
        self.assertEqual(cfg["config"]["limits"]["maxContinuations"], 7)
        self.cli("config", "set", "modules.modelIntervention", "true")
        self.assertEqual(self.cli("config", "show")["mode"], "legacy")
        self.assert_blocked(self.event("Stop", last_assistant_message="Distinct attempt."),
                            "Complete the existing task")
        self.assertEqual(self.cli("config", "preset", "balanced")["mode"], "legacy")
        self.cli("config", "set", "modules.modelIntervention", "false")
        self.assertEqual(self.event("Stop", last_assistant_message="Observer is active."), {})

    def test_invalid_mode_fails_to_observer(self):
        self.data.mkdir()
        (self.data / "config.json").write_text('{"modules":{"modelIntervention":"true"}}', encoding="utf-8")
        cfg = self.cli("config", "show")
        self.assertEqual(cfg["mode"], "observer")
        self.assertTrue(any("modelIntervention" in msg for msg in cfg["warnings"]))
        self.assertEqual(self.event("UserPromptSubmit", prompt="Implement a parser."), {})

    def test_migration_does_not_rebless_old_machine_check_or_turn_cache(self):
        self.task(acceptance_criteria=["Archive opens"])
        self.event("UserPromptSubmit", prompt="Build and verify an archive.")
        key = self.task("report")["criteria"][0]["id"]
        with session_transaction(self.session_id) as state:
            state["task"]["verifications"].append({
                "passed": True, "summary": "Old positive note", "at": 1.0,
                "kind": "tool", "criterion_ids": [key], "task_revision": 0, "eligible": True,
            })
            state["turn_state"]["last_verification_passed"] = True
            state["turn_state"]["last_verification_summary"] = "Old positive note"
        report = self.task("report")
        self.assertEqual(report["criteria"][0]["status"], "unknown")
        self.assertEqual(report["observations"][-1]["status"], "unknown")
        self.assertIn("Old positive note", report["observations"][-1]["summary"])
        self.assertIsNone(self.session()["turn_state"]["last_verification_passed"])

    def test_unbound_note_without_explicit_pass_is_unknown_not_green(self):
        self.task()
        result = self.task("verify", summary="A legacy-style note with no outcome")
        self.assertIsNone(result["verifications"][-1]["passed"])
        self.assertIsNone(self.session()["turn_state"]["last_verification_passed"])
        self.assertEqual(self.task("report")["observations"][-1]["status"], "unknown")

    def test_stdout_only_and_cancelled_tools_are_unknown_even_when_they_look_green(self):
        self.task()
        for k, response in enumerate(("OK", {"status": "running", "exit_code": 0},
                                      {"status": "cancelled", "success": False},
                                      {"status": "timeout", "exit_code": 0})):
            self.assertEqual(self.event("PostToolUse", tool_name="Bash", tool_use_id=f"check{k}",
                                        tool_input={"command": "python -m unittest"},
                                        tool_response=response), {})
        statuses = [c["status"] for c in self.task("report")["observations"]]
        self.assertEqual(statuses, ["unknown", "unknown", "unknown", "unknown"])
        self.assertIsNone(self.session()["turn_state"]["last_verification_passed"])

    def test_installable_package_declares_no_automatically_discovered_skills(self):
        from _support import PLUGIN
        manifest = json.loads((PLUGIN / "plugin.json").read_text(encoding="utf-8"))
        self.assertNotIn("onboardingSkill", manifest["extensions"]["com.openai"])
        self.assertFalse((PLUGIN / "skills").exists())
        for name in ("ce-deliver", "ce-doctor", "ce-recover", "ce-setup"):
            metadata = PLUGIN / "manual-skills" / name / "agents/openai.yaml"
            self.assertIn("allow_implicit_invocation: false", metadata.read_text(encoding="utf-8"))

    def test_program_text_that_sounds_like_a_failure_is_not_exit_metadata(self):
        self.task()
        sample = self.run_python("-c", "print('Error: malformed sample (expected fixture output)')")
        self.assertEqual(sample.returncode, 0)
        self.assertEqual(self.event("PostToolUse", tool_name="Bash", tool_use_id="raw-success",
                                    tool_input={"command": "python -m unittest"},
                                    tool_response=sample.stdout.decode()), {})
        observed = self.task("report")["observations"][-1]
        self.assertEqual(observed["status"], "unknown")
        self.assertIsNone(self.session()["turn_state"]["last_verification_passed"])
