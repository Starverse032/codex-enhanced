"""Regression coverage for evidence that can affect the root Completion Gate."""

from _support import LegacyCETestCase


class VerificationProvenanceTests(LegacyCETestCase):
    @staticmethod
    def patch(old="old", path="app.py"):
        return {
            "tool_name": "apply_patch",
            "tool_input": {
                "command": (
                    "*** Begin Patch\n"
                    f"*** Update File: {path}\n@@\n-{old}\n+replacement\n"
                    "*** End Patch"
                ),
            },
        }

    def edit(self, call_id="edit", **fields):
        return self.event("PostToolUse", tool_use_id=call_id, **self.patch(),
                          tool_response={"success": True}, **fields)

    def bash(self, call_id, command, response, **fields):
        return self.event("PostToolUse", tool_name="Bash", tool_use_id=call_id,
                          tool_input={"command": command}, tool_response=response, **fields)

    def test_failed_native_unittest_output_is_not_mistaken_for_success(self):
        check = self.run_python("-m", "unittest", "ce_missing_test_module_for_review")
        self.assertEqual(check.returncode, 1)
        output = (check.stdout + check.stderr).decode("utf-8")
        self.assertIn("FAILED (errors=1)", output)
        self.edit()
        # Codex unified-exec sends the original program output to PostToolUse,
        # without the exit-code header shown to the model.
        self.hook("PostToolUse", tool_name="Bash", tool_use_id="check",
                  tool_input={"command": "python -m unittest ce_missing_test_module_for_review"},
                  tool_response=output)
        state = self.session()
        self.assertIsNot(state["turn_state"]["last_verification_passed"], True)
        self.assertEqual(state["turn_state"]["unverified_edits"], 1)
        self.assertFalse(any(check.get("passed") is True for check in state["task"]["verifications"]))

    def test_unknown_output_does_not_hide_the_last_known_failure(self):
        self.edit()
        self.bash("failure", "pytest", {"exit_code": 1})
        self.bash("unreported-status", "pytest", "tests returned some text")
        self.assertIs(self.session()["turn_state"]["last_verification_passed"], False)
        self.assert_blocked(self.event("Stop"), "Fix the failing verification")

    def test_pytest_discovery_and_version_queries_do_not_run_tests(self):
        self.edit()
        for index, command in enumerate((
            "python -m pytest --collect-only",
            "pytest --version",
            "pytest --co",
        )):
            with self.subTest(command=command):
                self.bash(f"info-{index}", command, {"exit_code": 0})
                state = self.session()
                self.assertFalse(state["task"]["verifications"])
                self.assertEqual(state["turn_state"]["unverified_edits"], 1)
        self.assert_blocked(self.event("Stop"), "Run a relevant verification")

    def test_shell_pipeline_exit_status_is_not_the_pytest_exit_status(self):
        self.edit()
        self.bash("pipeline", "pytest | tee output.log", {"exit_code": 0})
        self.assertIsNot(self.session()["turn_state"]["last_verification_passed"], True)
        self.assertEqual(self.session()["turn_state"]["unverified_edits"], 1)

    def test_native_child_success_does_not_clear_root_failure(self):
        self.edit()
        self.bash("root-check", "pytest tests/test_root.py", {"exit_code": 1})
        self.event("SubagentStart", agent_id="child-a", turn_id="child-turn", agent_type="worker")
        self.bash("child-check", "pytest tests/test_child.py", {"exit_code": 0},
                  agent_id="child-a", turn_id="child-turn")
        self.event("SubagentStop", agent_id="child-a", turn_id="child-turn", agent_type="worker")
        self.assertIs(self.session()["turn_state"]["last_verification_passed"], False)
        self.assert_blocked(self.event("Stop"), "Fix the failing verification")

    def test_another_workspace_does_not_clear_root_failure(self):
        self.event("UserPromptSubmit", prompt="Fix the test in this workspace.")
        self.edit()
        self.bash("root-failure", "pytest", {"exit_code": 1})
        other = str(self.root.parent / (self.root.name + "-other"))
        self.bash("other-success", "pytest", {"exit_code": 0}, cwd=other)
        state = self.session()
        self.assertEqual(state["cwd"], str(self.root))
        self.assertIs(state["turn_state"]["last_verification_passed"], False)
        self.assert_blocked(self.event("Stop"), "Fix the failing verification")

    def test_verification_started_before_latest_edit_cannot_clear_its_failure(self):
        self.edit("first-edit")
        self.event("PreToolUse", tool_name="Bash", tool_use_id="older-check",
                   tool_input={"command": "pytest"})
        self.edit("second-edit")
        self.bash("newer-check", "pytest", {"exit_code": 1})
        # Unified exec preserves the original tool ID when collecting its result.
        self.bash("older-check", "pytest", {"exit_code": 0})
        self.assertIs(self.session()["turn_state"]["last_verification_passed"], False)
        self.assert_blocked(self.event("Stop"), "Fix the failing verification")

    def test_old_turn_tool_output_does_not_reset_current_turn(self):
        self.event("UserPromptSubmit", turn_id="old-turn", prompt="Fix the first issue.")
        self.event("PreToolUse", turn_id="old-turn", tool_name="Bash", tool_use_id="old-check",
                   tool_input={"command": "pytest"})
        self.event("UserPromptSubmit", turn_id="new-turn", prompt="Fix the next issue.")
        self.edit(turn_id="new-turn")
        self.bash("new-failure", "pytest", {"exit_code": 1}, turn_id="new-turn")
        # Some native completions arrive with the collecting turn's ID; original
        # PreToolUse metadata provides the actual start position.
        self.bash("old-check", "pytest", {"exit_code": 0}, turn_id="new-turn")
        self.bash("late-event", "pytest", {"exit_code": 0}, turn_id="old-turn")
        turn = self.session()["turn_state"]
        self.assertEqual(turn["turn_id"], "new-turn")
        self.assertIs(turn["last_verification_passed"], False)
        self.assert_blocked(self.event("Stop", turn_id="new-turn"), "Fix the failing verification")

    def test_unrelated_shell_success_does_not_waive_the_first_reminder(self):
        self.edit()
        self.bash("housekeeping", "echo done", {"exit_code": 0})
        self.assert_blocked(self.event("Stop"), "Run a relevant verification")
        self.bash("more-housekeeping", "echo done again", {"exit_code": 0})
        self.assertEqual(self.event("Stop", stop_hook_active=True), {})

    def test_fixed_patch_to_same_path_is_not_an_identical_retry(self):
        for index in range(3):
            self.event("PostToolUse", tool_use_id=f"patch-failed-{index}", **self.patch(),
                       tool_response={"success": False})
        same = self.event("PreToolUse", tool_use_id="identical-retry", **self.patch())
        self.assertEqual(same["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(self.event("PreToolUse", tool_use_id="revised-patch", **self.patch("fixed")), {})
