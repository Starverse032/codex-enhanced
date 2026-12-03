import sqlite3
from contextlib import closing

from _support import LegacyCETestCase
from ce.ledger import session_transaction


class CompletionGateTests(LegacyCETestCase):
    def test_simple_qa_allows_stop(self):
        self.assertEqual(self.event("UserPromptSubmit", prompt="What is the capital of France?"), {})
        self.assertEqual(self.event("Stop", last_assistant_message="Paris."), {})
        self.assertEqual(self.session()["turn_state"]["continuations_in_turn"], 0)

    def test_suggestions_in_prose_do_not_trigger_continuation(self):
        self.event("UserPromptSubmit", prompt="Explain how to run the tests.")
        answers = (
            "建议先运行单元测试。",
            "下一步可以查看覆盖率报告。",
            "如果需要，还可以检查报告。",
            "Run unittest, and let me know if the summary would help.",
        )
        for answer in answers:
            with self.subTest(answer=answer):
                self.assertEqual(self.event("Stop", last_assistant_message=answer), {})
        self.assertEqual(self.session()["metrics"]["continuations"], 0)

    def test_active_task_pending_items_block_with_specific_reason(self):
        self.task(pending_items=["Verify the exported report"])
        self.assertEqual(self.event("Stop"), {
            "decision": "block",
            "reason": "Address this pending task item and update the ledger: Verify the exported report",
        })

    def test_acceptance_criteria_need_a_passing_verification(self):
        self.task(acceptance_criteria=["The archive can be opened"])
        key = self.task("report")["criteria"][0]["id"]
        self.assert_blocked(self.event("Stop", last_assistant_message="First attempt."),
                            "Verify the task acceptance criteria")
        self.task("verify", criterion_ids=[key], passed=False, summary="Archive could not be opened")
        self.assertEqual(self.task("report")["criteria"][0]["status"], "failed")
        self.assertEqual(self.event("Stop", last_assistant_message="Second attempt."), {})
        self.task("verify", criterion_ids=[key], passed=True, summary="Archive opened successfully")
        self.event("UserPromptSubmit", prompt="Check the current result.", turn_id="next-turn")
        self.assertEqual(self.event("Stop", turn_id="next-turn"), {})

    def test_inactive_and_explicitly_blocked_tasks_allow_stop(self):
        for action, expected_status in (
            ("complete", "completed"), ("cancel", "cancelled"), ("pause", "paused"),
            ("failed", "failed"), ("block", "active"),
        ):
            with self.subTest(action=action):
                sid = f"task-{action}"
                self.task(session_id=sid, pending_items=["Ship the package"])
                if action == "failed":
                    with session_transaction(sid) as state:
                        state["task"]["status"] = "failed"
                elif action == "block":
                    task = self.task("block", session_id=sid, blockers=["Upstream service unavailable"])
                    self.assertEqual(task["blockers"], ["Upstream service unavailable"])
                else:
                    self.task(action, session_id=sid)
                self.assertEqual(self.session(sid)["task"]["status"], expected_status)
                self.assertEqual(self.session(sid)["task"]["pending_items"], ["Ship the package"])
                self.assertEqual(self.event("Stop", session_id=sid), {})

    def test_interrupt_yields_to_user_with_pending_work(self):
        self.task(pending_items=["Run the checks"])
        self.event("UserPromptSubmit", prompt="Build the package.")
        self.event("Interrupt")
        self.assertIs(self.session()["turn_state"]["interrupted"], True)
        self.assertEqual(self.event("Stop"), {})

    def test_failed_or_cancelled_model_request_allows_stop(self):
        for status in ("failed", "cancelled"):
            with self.subTest(status=status):
                sid = f"model-{status}"
                self.task(session_id=sid, pending_items=["Run the checks"])
                self.event("UserPromptSubmit", session_id=sid, prompt="Build the package.")
                self.assertEqual(self.event("PostModelRequest", session_id=sid, kind="sampling",
                                            request_id="sample-1", status=status), {})
                self.assertEqual(self.session(sid)["turn_state"]["last_model_status"], status)
                self.assertEqual(self.event("Stop", session_id=sid), {})

    def test_native_goal_prompt_takes_ownership_until_paused(self):
        self.task(pending_items=["Continue CE work"])
        self.assertEqual(self.event("UserPromptSubmit", prompt="/goal Deliver the package"), {})
        self.assertIs(self.session()["native_goal_active"], True)
        self.assertEqual(self.event("Stop"), {})
        self.event("UserPromptSubmit", prompt="/goal pause", turn_id="next-turn")
        self.assertIs(self.session()["native_goal_active"], False)
        self.assert_blocked(self.event("Stop", turn_id="next-turn"), "Continue CE work")

    def test_native_goal_sqlite_uses_thread_id_and_reads_status(self):
        self.task(pending_items=["Continue CE work"])
        db_path = self.codex / "goals_1.sqlite"
        thread_id = "native-goal-thread"
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute("CREATE TABLE thread_goals (thread_id TEXT PRIMARY KEY, status TEXT)")
            db.executemany("INSERT INTO thread_goals VALUES (?, ?)", [
                (thread_id, "active"), (self.session_id, "complete"),
            ])
        before = db_path.read_bytes()
        self.assertEqual(self.event("Stop", thread_id=thread_id), {})
        self.assertIs(self.session()["native_goal_active"], True)
        self.assertEqual(db_path.read_bytes(), before)
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute("UPDATE thread_goals SET status = ? WHERE thread_id = ?", ("complete", thread_id))
        output = self.event("Stop", thread_id=thread_id, last_assistant_message="The native goal finished.")
        self.assert_blocked(output, "Continue CE work")
        self.assertIs(self.session()["native_goal_active"], False)

    def test_stagnant_followup_allows_stop_until_progress_changes(self):
        self.task(pending_items=["Complete the remaining check"])
        self.assert_blocked(self.event("Stop"), "Complete the remaining check")
        self.assertEqual(self.event("Stop", stop_hook_active=True), {})
        self.assertEqual(self.session()["turn_state"]["continuations_in_turn"], 1)
        self.event("PostToolUse", tool_name="Read", tool_input={"path": "result.txt"},
                   tool_use_id="read-result")
        self.assert_blocked(self.event("Stop", stop_hook_active=True), "Complete the remaining check")

    def test_max_continuations_for_balanced_and_persistent(self):
        for preset, cap in (("balanced", 3), ("persistent", 5)):
            with self.subTest(preset=preset):
                self.enable_legacy({"preset": preset})
                self.task(session_id=preset, pending_items=["Complete the remaining checks"])
                for index in range(cap + 1):
                    self.event("PostToolUse", session_id=preset, tool_name="Read",
                               tool_input={"path": f"result-{index}.txt"}, tool_use_id=f"read-{index}")
                    output = self.event("Stop", session_id=preset, stop_hook_active=index > 0)
                    if index < cap:
                        self.assert_blocked(output, "Complete the remaining checks")
                    else:
                        self.assertEqual(output, {})
                self.assertEqual(self.session(preset)["turn_state"]["continuations_in_turn"], cap)

    def test_failing_verification_after_edit_blocks_until_passing_test(self):
        self.event("PostToolUse", tool_name="apply_patch", tool_use_id="edit-1",
                   tool_input="*** Begin Patch\n*** Update File: app.py\n*** End Patch",
                   tool_response={"success": True})
        check = {"tool_name": "exec_command", "tool_input": {"cmd": "python -m unittest"}}
        self.event("PostToolUse", **check, tool_use_id="check-failed",
                   tool_response={"exit_code": 1, "output": "AssertionError"})
        self.assert_blocked(self.event("Stop"), "Fix the failing verification and rerun the relevant check.")
        self.assertEqual(self.session()["turn_state"]["last_verification_summary"], "unittest: failed")
        self.event("PostToolUse", **check, tool_use_id="check-passed",
                   tool_response={"exit_code": 0, "output": "OK"})
        self.assertEqual(self.event("Stop", stop_hook_active=True), {})
        turn = self.session()["turn_state"]
        self.assertIs(turn["last_verification_passed"], True)
        self.assertEqual(turn["unverified_edits"], 0)

    def test_unfinished_native_subagent_blocks_stop_until_agent_finishes(self):
        self.event("SubagentStart", agent_id="worker-1", agent_type="worker")
        self.assertEqual(self.session()["subagents"]["worker-1"]["status"], "running")
        self.assert_blocked(self.event("Stop", last_assistant_message="The report is ready."),
                            "Collect the running subagents' results")
        self.assertEqual(self.event("SubagentStop", agent_id="worker-1"), {})
        self.assertEqual(self.session()["subagents"]["worker-1"]["status"], "completed")
        self.assertEqual(self.event("Stop", last_assistant_message="The worker finished."), {})

    def test_user_decision_questions_and_missing_credentials_allow_stop(self):
        self.task(pending_items=["Deploy the application"])
        for answer in (
            "Which environment should we target?",
            "The required credentials are missing.",
        ):
            with self.subTest(answer=answer):
                self.assertEqual(self.event("Stop", last_assistant_message=answer), {})
        self.assert_blocked(self.event("Stop", last_assistant_message="The build is ready."),
                            "Deploy the application")

    def test_balanced_blocks_unverified_edits_and_explicit_partial_progress(self):
        self.event("PostToolUse", tool_name="apply_patch", tool_use_id="edit-unverif",
                   tool_input="*** Begin Patch\n*** Update File: app.py\n*** End Patch",
                   tool_response={"success": True})
        self.assert_blocked(self.event("Stop", last_assistant_message="Updated app.py."),
                            "Run a relevant verification")
        self.event("PostToolUse", tool_name="exec_command", tool_use_id="pass-1",
                   tool_input={"cmd": "python -m unittest"},
                   tool_response={"exit_code": 0, "output": "OK"})
        self.assertEqual(self.event("Stop", stop_hook_active=True, last_assistant_message="All checks pass."), {})

        sid = "partial-progress"
        self.event("PostToolUse", session_id=sid, tool_name="exec_command", tool_use_id="t1",
                   tool_input={"cmd": "python -m unittest"}, tool_response={"exit_code": 0})
        self.event("PostToolUse", session_id=sid, tool_name="exec_command", tool_use_id="t2",
                   tool_input={"cmd": "python -m unittest"}, tool_response={"exit_code": 0})
        self.assert_blocked(
            self.event("Stop", session_id=sid, last_assistant_message="先完成了第一部分，剩余步骤尚未实现。"),
            "Continue and complete the remaining",
        )
        self.assertEqual(
            self.event("Stop", session_id=sid, stop_hook_active=True, last_assistant_message="建议你接下来运行测试。"),
            {},
        )

    def test_verification_never_repeats_for_same_edits_or_doc_only_edits(self):
        # 1. Doc-only edits should not trigger code verification prompts.
        sid_doc = "doc-only"
        self.event("PostToolUse", session_id=sid_doc, tool_name="apply_patch", tool_use_id="doc-1",
                   tool_input="*** Begin Patch\n*** Add File: outputs/notes.md\n*** End Patch",
                   tool_response={"success": True})
        self.assertEqual(self.event("Stop", session_id=sid_doc, last_assistant_message="Wrote notes.md."), {})

        # 2. Code/script edit with zero post-edit commands prompts AT MOST ONCE.
        sid_once = "verify-once"
        self.event("PostToolUse", session_id=sid_once, tool_name="apply_patch", tool_use_id="ps-1",
                   tool_input="*** Begin Patch\n*** Update File: work/backup.ps1\n*** End Patch",
                   tool_response={"success": True})
        self.assert_blocked(self.event("Stop", session_id=sid_once, last_assistant_message="Updated backup.ps1."),
                            "Run a relevant verification")
        # Even if Codex checks with a read command (not pytest/unittest), do NOT repeat the nag.
        self.event("PostToolUse", session_id=sid_once, tool_name="exec_command", tool_use_id="read-check",
                   tool_input={"cmd": "Test-Path D:\\backup"}, tool_response={"exit_code": 0})
        self.assertEqual(
            self.event("Stop", session_id=sid_once, stop_hook_active=True,
                       last_assistant_message="Verified backup directory and SHA-256."),
            {},
        )

        # 3. Running a post-edit script or Get-FileHash check satisfies verification immediately.
        sid_cmd = "post-edit-cmd"
        self.event("PostToolUse", session_id=sid_cmd, tool_name="apply_patch", tool_use_id="mjs-1",
                   tool_input="*** Begin Patch\n*** Update File: work/stage.mjs\n*** End Patch",
                   tool_response={"success": True})
        self.event("PostToolUse", session_id=sid_cmd, tool_name="exec_command", tool_use_id="run-mjs",
                   tool_input={"cmd": "node work/stage.mjs"}, tool_response={"exit_code": 0})
        self.assertEqual(self.event("Stop", session_id=sid_cmd, last_assistant_message="Backup completed."), {})
