"""The focus report is advisory, scoped and never calls a tool or the model."""
from _support import CLI, IsolatedCETestCase


class FocusReportTests(IsolatedCETestCase):
    def brief(self):
        return self.cli("task", "report", "--session-id", self.session_id, "--brief")

    def prepare(self):
        self.event("UserPromptSubmit", prompt="Check the release")
        self.task(goal="Open the release", acceptance_criteria=["Archive opens", "Settings persist"])
        return [r["id"] for r in self.task("report")["criteria"]]

    def run_check(self, event_id, command, result, **extra):
        out = self.event("PostToolUse", tool_name="Bash", tool_use_id=event_id,
                         tool_input={"command": command}, tool_response=result, **extra)
        self.assertEqual(out, {})

    def test_initial_failure_narrow_then_reuse_without_implicit_acceptance(self):
        first, second = self.prepare()
        initial = self.brief()
        self.assertEqual(initial["goal"], "Open the release")
        self.assertEqual(initial["next_check"]["step"], "check_outcome")
        self.assertEqual(initial["next_check"]["criterion"]["id"], first)
        self.run_check("a", "pytest tests/archive.py", {"exit_code": 1})
        self.run_check("b", "pytest tests/other.py", {"exit_code": 0})
        self.run_check("c", "pytest tests/archive.py", "a program printed: all tests passed")
        self.assertEqual(self.brief()["next_check"]["step"], "isolate_failure")
        self.assertEqual(self.brief()["evidence"]["open_tool_failures"], 1)
        self.task("verify", criterion_ids=[first], passed=True, summary="Manually opened the archive")
        self.assertEqual(self.brief()["next_check"]["step"], "isolate_failure")
        self.run_check("d", "pytest tests/archive.py", {"exit_code": 0})
        clean = self.brief()
        self.assertEqual(clean["evidence"]["open_tool_failures"], 0)
        self.assertEqual(clean["coverage"], {"tool_verified": 0, "manual_attestations": 1,
                                             "failed": 0, "unknown": 1})
        self.assertEqual(clean["next_check"]["step"], "review_existing")
        self.assertEqual(clean["next_check"]["criterion"]["id"], second)
        self.assertEqual(self.event("Stop"), {})
        self.task("verify", criterion_ids=[second], passed=True, summary="Settings survived reopening")
        self.assertEqual(self.brief()["next_check"]["step"], "no_new_check")

    def test_unknown_stale_child_and_changed_workspace_do_not_drive_a_retest(self):
        first, _ = self.prepare()
        self.run_check("x", "pytest", {"exit_code": 1}, agent_id="child")
        self.assertEqual(self.brief()["next_check"]["step"], "check_outcome")
        self.run_check("y", "pytest", "Exit 1")
        self.assertEqual(self.brief()["next_check"]["step"], "inspect_result")
        self.run_check("z", "pytest", {"exit_code": 1})
        self.task("verify", criterion_ids=[first], passed=True, summary="Observed in original workspace")
        self.event("UserPromptSubmit", turn_id="new", prompt="Different checkout",
                   cwd=str(self.root / "other-worktree"))
        self.assertEqual(self.brief()["next_check"]["step"], "check_outcome")
        self.assertEqual(self.brief()["coverage"]["unknown"], 2)
        self.run_check("fresh", "pytest", {"exit_code": 1},
                       cwd=str(self.root / "other-worktree"), turn_id="new")
        self.event("PostToolUse", turn_id="new", tool_name="apply_patch", tool_use_id="edit",
                   cwd=str(self.root / "other-worktree"), tool_input="*** Begin Patch\n*** Update File: app.py\n*** End Patch",
                   tool_response={"success": True})
        self.assertEqual(self.brief()["next_check"]["step"], "check_outcome")
        self.assertEqual(self.brief()["evidence"]["open_tool_failures"], 0)

    def test_bound_failure_and_paused_task_are_not_a_batch_of_new_checks(self):
        _, second = self.prepare()
        self.task("verify", criterion_ids=[second], passed=False, summary="Settings reverted on reopening")
        nxt = self.brief()["next_check"]
        self.assertEqual(nxt["step"], "isolate_failure")
        self.assertEqual(nxt["criterion"]["id"], second)
        self.assertEqual(nxt["evidence"]["source"], "manual")
        self.task("pause")
        self.assertIsNone(self.brief()["next_check"])

    def test_report_is_optional_and_cannot_be_used_as_a_mutation(self):
        self.prepare()
        before = self.task("status")
        before_metrics = self.session()["metrics"].copy()
        self.brief()
        self.assertNotIn("next_check", self.task("report"))
        self.assertEqual(self.task("status"), before)
        self.assertEqual(self.session()["metrics"], before_metrics)
        bad = self.run_python(CLI, "task", "clear", "--brief", "--session-id", self.session_id)
        self.assertEqual(bad.returncode, 2)
        self.assertEqual(self.task("status"), before)
