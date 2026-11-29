from _support import IsolatedCETestCase
from ce.config import load_config


class ExecutionGuardTests(IsolatedCETestCase):
    CHECK = {"tool_name": "exec_command", "tool_input": {"cmd": "python -m unittest"}}

    def pre(self, tool, call_id, **fields):
        return self.event("PreToolUse", **tool, tool_use_id=call_id, **fields)

    def post(self, tool, call_id, *, exit_code=0, **fields):
        return self.event("PostToolUse", **tool, tool_use_id=call_id,
                          tool_response={"exit_code": exit_code}, **fields)

    def test_repeat_failure_nudges_at_two_and_denies_at_three(self):
        cfg, _, _ = load_config()
        retry_limit = cfg["limits"]["maxIdenticalFailedRetries"]
        self.assertEqual(retry_limit, 3)
        self.assertEqual(self.pre(self.CHECK, "original"), {})
        for failures in range(1, retry_limit + 1):
            self.post(self.CHECK, f"result-{failures}", exit_code=1)
            response = self.pre(self.CHECK, f"retry-{failures}")
            if failures == 1:
                self.assertEqual(response, {})
            elif failures == 2:
                self.assert_context(response, "PreToolUse", "Inspect the first error")
            else:
                self.assertEqual(set(response), {"hookSpecificOutput"})
                specific = response["hookSpecificOutput"]
                self.assertEqual(specific["permissionDecision"], "deny")
                self.assertIn("change the command, target, or underlying files",
                              specific["permissionDecisionReason"])
        self.assertEqual(self.session()["metrics"]["blocked_repeats"], 1)

    def test_successful_edit_clears_all_guard_counts_and_allows_retest(self):
        read = {"tool_name": "exec_command", "tool_input": {"cmd": "Get-Content app.py"}}
        poll = {"tool_name": "write_stdin", "tool_input": {"session_id": 123, "chars": ""}}
        edits = {
            "apply_patch": "*** Begin Patch\n*** Update File: app.py\n*** End Patch",
            "Edit": {"file_path": "app.py"},
            "Write": {"file_path": "app.py"},
        }
        for edit, tool_input in edits.items():
            with self.subTest(tool=edit):
                sid = f"edit-{edit}"
                for index in range(3):
                    self.post(self.CHECK, f"fail-{index}", exit_code=1, session_id=sid)
                self.pre(read, "read-before", session_id=sid)
                self.pre(poll, "poll-before", session_id=sid)
                counts = ("fail_streaks", "read_counts", "poll_counts")
                before = self.session(sid)["guard_state"]
                for key in counts:
                    self.assertTrue(before[key], key)
                deny = self.pre(self.CHECK, "blocked-retest", session_id=sid)
                self.assertEqual(deny["hookSpecificOutput"]["permissionDecision"], "deny")
                self.assertEqual(self.post({"tool_name": edit, "tool_input": tool_input}, "edit",
                                           session_id=sid), {})
                state = self.session(sid)
                for key in counts:
                    self.assertEqual(state["guard_state"][key], {}, key)
                self.assertEqual(state["turn_state"]["edits_in_turn"], 1)
                self.assertEqual(state["task"]["modified_files"], ["app.py"])
                self.assertEqual(self.pre(self.CHECK, "retest", session_id=sid), {})
                self.post(self.CHECK, "passed", session_id=sid)
                self.assertIs(self.session(sid)["turn_state"]["last_verification_passed"], True)

    def test_redundant_read_nudges_at_threshold_and_never_denies(self):
        read = {"tool_name": "exec_command", "tool_input": {"cmd": "Get-Content app.py"}}
        self.assert_repeated_tool_nudges(read, "maxRedundantReads", "same evidence")

    def test_polling_nudges_at_threshold_and_never_denies(self):
        poll = {"tool_name": "write_stdin", "tool_input": {"session_id": 123, "chars": ""}}
        self.assert_repeated_tool_nudges(poll, "maxPollingLoops", "Use a longer wait")

    def assert_repeated_tool_nudges(self, tool, limit_key, expected):
        cfg, _, _ = load_config()
        limit = cfg["limits"][limit_key]
        # The first observed call is not a repeat.
        for index in range(limit):
            self.assertEqual(self.pre(tool, f"initial-{index}"), {})
        self.assert_context(self.pre(tool, "threshold"), "PreToolUse", expected)
        for index in range(cfg["limits"]["maxIdenticalFailedRetries"]):
            self.post(tool, f"failure-{index}", exit_code=1)
        for index in range(2):
            self.assert_context(self.pre(tool, f"repeat-{index}"), "PreToolUse", expected)
        self.assertEqual(self.session()["metrics"]["blocked_repeats"], 0)

    def test_recoverable_failure_has_corrective_hint_without_raw_logs(self):
        raw_line = "INTERNAL STACKTRACE DETAIL"
        output = self.event(
            "PostToolUse", tool_name="exec_command", tool_use_id="missing-file",
            tool_input={"cmd": "python check_fixture.py"},
            tool_response=f"Process exited with code 1\nOutput:\n{(raw_line + chr(10)) * 200}",
        )
        message = self.assert_context(output, "PostToolUse", "Inspect its first error")
        self.assertIn("correct the inputs", message)
        self.assertLess(len(message), 160)
        self.assertNotIn(raw_line, message)
        self.assertEqual(self.session()["metrics"]["tool_failures"], 1)
