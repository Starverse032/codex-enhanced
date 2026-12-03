from _support import EVENTS, IsolatedCETestCase


class HookContractTests(IsolatedCETestCase):
    def test_all_lifecycle_events_use_event_specific_wire_shapes(self):
        self.enable_legacy()
        self.task(pending_items=["Check the packaged files"])
        command = {"tool_name": "exec_command", "tool_input": {"cmd": "python -m unittest"}}
        model = {"request_id": "sample-1", "kind": "sampling", "model": "test-model"}
        flows = {
            "SessionStart": {"source": "startup"},
            "UserPromptSubmit": {"prompt": "Build and verify the CE package."},
            "PreModelRequest": model,
            "PostModelRequest": {**model, "status": "completed"},
            "PreToolUse": {**command, "tool_use_id": "check-1"},
            "PermissionRequest": command,
            "PostToolUse": {**command, "tool_use_id": "check-1", "tool_response": {"exit_code": 1}},
            "SubagentStart": {"agent_id": "agent-1", "agent_type": "worker"},
            "SubagentStop": {"agent_id": "agent-1", "status": "completed"},
            "PreCompact": {"trigger": "manual"},
            "PostCompact": {"trigger": "manual"},
            "Stop": {"last_assistant_message": "Here is the package."},
            "Interrupt": {},
            "SessionEnd": {"reason": "exit"},
        }
        self.assertCountEqual(flows, EVENTS)
        for event, payload in flows.items():
            with self.subTest(event=event):
                output = self.hook(event, **payload)
                if event in {"SessionStart", "UserPromptSubmit", "SubagentStart", "PostToolUse"}:
                    self.assert_context(output, event)
                elif event == "Stop":
                    self.assert_blocked(output, "Check the packaged files")
                elif event == "Interrupt":
                    if output:
                        self.assertEqual(set(output), {"systemMessage"})
                        self.assertIsInstance(output["systemMessage"], str)
                        self.assertTrue(output["systemMessage"])
                else:
                    self.assertEqual(output, {})
                if event in {"Stop", "SubagentStop"}:
                    self.assertNotIn("hookSpecificOutput", output)
        self.assertEqual(self.session()["metrics"]["hook_calls"], len(EVENTS))

    def test_pre_tool_use_nudge_and_deny_use_only_hook_specific_fields(self):
        self.enable_legacy()
        tool = {"tool_name": "exec_command", "tool_input": {"cmd": "python -m unittest"}}
        for failure in range(3):
            self.event("PostToolUse", **tool, tool_use_id=f"failure-{failure}",
                       tool_response={"exit_code": 1})
            if failure == 1:
                nudge = self.hook("PreToolUse", **tool, tool_use_id="check-after-two")
                self.assert_context(nudge, "PreToolUse", "failed repeatedly")
        deny = self.hook("PreToolUse", **tool, tool_use_id="check-after-three")
        self.assertEqual(set(deny), {"hookSpecificOutput"})
        specific = deny["hookSpecificOutput"]
        self.assertEqual(set(specific), {
            "hookEventName", "permissionDecision", "permissionDecisionReason",
        })
        self.assertEqual(specific["hookEventName"], "PreToolUse")
        self.assertEqual(specific["permissionDecision"], "deny")
        self.assertIsInstance(specific["permissionDecisionReason"], str)
        self.assertTrue(specific["permissionDecisionReason"])
        for output in (nudge, deny):
            self.assertTrue({"continue", "stopReason", "suppressOutput"}.isdisjoint(output))

    def test_duplicate_event_is_suppressed_without_double_counting(self):
        self.enable_legacy()
        tool = {
            "tool_name": "exec_command", "tool_input": {"cmd": "python -m unittest"},
            "tool_response": {"exit_code": 1},
        }
        first = self.hook("PostToolUse", **tool, tool_use_id="check-1")
        self.assert_context(first, "PostToolUse", "Verification failed.")
        self.assertEqual(self.hook("PostToolUse", **tool, tool_use_id="check-1",
                                   registration="user-hooks"), {})
        self.assertEqual(self.session()["metrics"]["tool_calls"], 1)
        self.assert_context(self.hook("PostToolUse", **tool, tool_use_id="check-2"), "PostToolUse")
        self.assert_context(self.hook("PostToolUse", **tool, tool_use_id="check-1",
                                      turn_id="new-turn"), "PostToolUse")
        self.assertEqual(self.session()["metrics"]["tool_calls"], 3)

    def test_invalid_and_empty_stdin_fail_open_without_state(self):
        for stdin in (b"{broken JSON", b"", b"  \r\n", b"[]"):
            with self.subTest(stdin=stdin):
                self.assertEqual(self.raw_hook(stdin, event="SessionStart"), {})
        self.assertFalse(self.data.exists())
