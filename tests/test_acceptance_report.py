from _support import CLI, LegacyCETestCase
from ce.ledger import record_verification, session_transaction


class AcceptanceReportTests(LegacyCETestCase):
    def report(self):
        return self.cli("task", "report", "--session-id", self.session_id)

    def test_unbound_notes_are_not_acceptance_evidence(self):
        self.task(acceptance_criteria=["Unit tests pass", "Keyboard works", "Windows smoke tested"])
        self.task("verify", summary="Older caller supplied a note with no --passed flag")
        report = self.report()
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["counts"], {"verified": 0, "failed": 0, "unknown": 3})
        self.assertEqual(report["unbound_checks"], 1)
        self.assertTrue(all(row["evidence"] is None for row in report["criteria"]))
        self.assert_blocked(self.event("Stop"), "Verify the task acceptance criteria")
        # A different Stop delivery is not an invitation to repeat the same soft reminder.
        self.assertEqual(self.event("Stop", last_assistant_message="No additional evidence."), {})

    def test_targeted_evidence_reports_pass_failure_and_unknown_independently(self):
        self.task(acceptance_criteria=["Unit tests pass", "Keyboard works", "Windows smoke tested"])
        a, b, c = [row["id"] for row in self.report()["criteria"]]
        base = ("--session-id", self.session_id)
        self.cli("task", "verify", *base, "--criterion", a, "--passed", "true",
                 "--summary", "Ran Python unit tests")
        self.cli("task", "verify", *base, "--criterion", b, "--passed", "false",
                 "--summary", "Tab order was reversed")
        result = self.report()
        ar, br, cr = result["criteria"]
        self.assertEqual((ar["status"], br["status"], cr["status"]),
                         ("verified", "failed", "unknown"))
        self.assertEqual(ar["evidence"]["source"], "manual")
        self.assertEqual(br["evidence"]["summary"], "Tab order was reversed")
        self.assertIsNone(cr["evidence"])
        self.assertEqual(result["counts"], {"verified": 1, "failed": 1, "unknown": 1})
        self.assert_blocked(self.event("Stop"), "Keyboard works")
        self.cli("task", "verify", *base, "--criterion", b, "--criterion", c,
                 "--passed", "true", "--summary", "Retested both on Windows")
        self.event("UserPromptSubmit", prompt="Report current status.", turn_id="later")
        self.assertEqual(self.event("Stop", turn_id="later"), {})
        self.assertEqual(self.report()["counts"], {"verified": 3, "failed": 0, "unknown": 0})

    def test_bound_notes_require_known_id_and_explicit_result(self):
        self.task(acceptance_criteria=["Archive opens"])
        before = self.task("status")
        (actual,) = [row["id"] for row in self.report()["criteria"]]
        base = (CLI, "task", "verify", "--session-id", self.session_id, "--summary", "What I saw")
        for args, fragment in (
            (("--criterion", actual), "explicit --passed"),
            (("--criterion", "ac-not-registered", "--passed", "true"), "Unknown acceptance criterion"),
        ):
            with self.subTest(args=args):
                result = self.run_python(*base, *args)
                self.assertEqual(result.returncode, 2)
                self.assertIn(fragment, result.stderr.decode())
                self.assertEqual(self.task("status"), before)

    def test_same_task_id_survives_reorder_but_changed_criterion_does_not(self):
        self.task(acceptance_criteria=["Keyboard works", "Archive opens"])
        a, b = [row["id"] for row in self.report()["criteria"]]
        self.task("verify", criterion_ids=(b,), passed=True, summary="Opened the archive")
        self.task("update", acceptance_criteria=["Archive opens", "Keyboard works with shortcuts"])
        ar, br = self.report()["criteria"]
        self.assertEqual(ar["id"], b)
        self.assertEqual(ar["status"], "verified")
        self.assertNotEqual(br["id"], a)
        self.assertEqual(br["status"], "unknown")
        self.task("complete")
        self.assertEqual(self.report()["criteria"][1]["status"], "unknown")

    def test_bound_check_survives_turns_but_not_an_observed_revision_change(self):
        self.task(acceptance_criteria=["Unit tests pass", "Keyboard works"])
        a, b = [row["id"] for row in self.report()["criteria"]]
        self.task("verify", criterion_ids=(a, b), passed=True, summary="Verified the two acceptance items")
        self.event("UserPromptSubmit", prompt="Check the latest state.", turn_id="later")
        self.assertEqual(self.report()["counts"]["verified"], 2)
        with session_transaction(self.session_id) as state:
            state["task"]["acceptance_revision"] += 1
        updated = self.report()
        self.assertEqual(updated["counts"], {"verified": 0, "failed": 0, "unknown": 2})
        self.assertEqual(updated["criteria"][0]["reason"], "stale_evidence")
        self.assert_blocked(self.event("Stop", turn_id="later"), "Unit tests pass")

    def test_child_unknown_and_stale_tools_cannot_certify_parent(self):
        self.task(acceptance_criteria=["Unit tests pass"])
        self.event("UserPromptSubmit", prompt="Check the latest state.")
        criterion = self.report()["criteria"][0]["id"]
        with session_transaction(self.session_id) as state:
            turn = state["turn_state"]
            turn["verification_epoch"] = 3
            turn["unverified_edits"] = 2
            turn["last_verification_passed"] = False
            for info in (
                {"agent_id": "other-agent", "passed": True},
                {"turn_id": "old-turn", "passed": True},
                {"verification_epoch": 1, "passed": True},
                {"passed": None},
            ):
                record_verification(state, summary="Incomplete provenance", criterion_ids=(criterion,), **info)
                self.assertFalse(turn["last_verification_passed"])
                self.assertEqual(turn["unverified_edits"], 2)
        self.assertEqual(self.report()["criteria"][0]["status"], "unknown")

    def test_actual_doc_and_code_edits_invalidate_only_the_observed_code_revision(self):
        self.task(acceptance_criteria=["Archive opens"])
        key = self.report()["criteria"][0]["id"]
        self.task("verify", criterion_ids=[key], passed=True, summary="Opened current archive")
        edit = lambda path: ("*** Begin Patch\n*** Update File: "
                             + path + "\n@@\n-old\n+new\n*** End Patch")
        self.event("PostToolUse", tool_name="apply_patch", tool_use_id="touch-doc",
                   tool_input=edit("README.md"), tool_response={"success": True})
        self.assertEqual(self.report()["criteria"][0]["status"], "verified")
        self.event("UserPromptSubmit", prompt="Update the application.", turn_id="later")
        self.event("PostToolUse", tool_name="apply_patch", tool_use_id="touch-code",
                   turn_id="later", tool_input=edit("app.py"), tool_response={"success": True})
        row = self.report()["criteria"][0]
        self.assertEqual((row["status"], row["reason"]), ("unknown", "stale_evidence"))

    def test_legacy_ledgers_load_without_claiming_acceptance(self):
        self.task(acceptance_criteria=["Archive opens"], pending_items=["Check the index"])
        with session_transaction(self.session_id) as state:
            old = state["task"]
            old.pop("acceptance_revision")
            old.pop("acceptance_prompt_key")
            old["verifications"] = [{"passed": True, "summary": "Legacy broad note", "at": 1.0}]
            state["turn_state"].pop("verification_epoch")
        snap = self.task("status")
        self.assertEqual(snap["pending_items"], ["Check the index"])
        self.assertEqual(snap["verifications"][0]["summary"], "Legacy broad note")
        report = self.report()
        self.assertEqual(report["acceptance_revision"], 0)
        self.assertEqual(report["counts"], {"verified": 0, "failed": 0, "unknown": 1})
        self.assertEqual(report["unbound_checks"], 1)

    def test_unrelated_prose_does_not_repeat_the_structured_checklist_nudge(self):
        self.task(acceptance_criteria=["Windows smoke tested"])
        self.event("PostToolUse", tool_name="Read", tool_use_id="read1",
                   tool_input={"path": "app.py"})
        self.event("PostToolUse", tool_name="Read", tool_use_id="read2",
                   tool_input={"path": "README.md"})
        self.assert_blocked(self.event("Stop"), "Windows smoke tested")
        self.assertEqual(self.event("Stop", last_assistant_message="Windows is not yet tested."), {})
