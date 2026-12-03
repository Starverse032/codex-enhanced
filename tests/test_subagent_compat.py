import os
from unittest.mock import patch

from _support import EVENTS, IsolatedCETestCase
from ce.config import load_config
from ce.subagent import detect_execution_context


class SubagentCompatibilityTests(IsolatedCETestCase):
    def test_disabled_hooks_return_empty_without_any_side_effects(self):
        before = set(self.root.rglob("*"))
        with patch.dict(os.environ, {"CODEX_ENHANCED_DISABLED": "1"}):
            self.assertTrue(detect_execution_context().disabled)
            for event in EVENTS:
                with self.subTest(event=event):
                    self.assertEqual(self.hook(event, prompt="Build the package.", agent_id="worker",
                                               tool_name="Write", tool_input={"path": "result.txt"}), {})
        self.assertEqual(set(self.root.rglob("*")), before)
        self.assertFalse(self.data.exists())

    def test_orchestrator_env_markers_own_continuation(self):
        self.enable_legacy()
        cfg, _, _ = load_config()
        self.assertEqual(cfg["limits"]["delegatedMaxContinuations"], 0)
        for marker, value in (
            ("CODEX_SUBAGENT_STATE_DIR", str(self.root / "orchestrator")),
            ("CODEX_SUBAGENT_TASK_ID", "delegated-task-1"),
            ("ANTIGRAVITY_EFFICIENCY_STATE_DIR", str(self.root / "efficiency-orchestrator")),
            ("ANTIGRAVITY_EFFICIENCY_TASK_ID", "efficiency-task-1"),
        ):
            with self.subTest(marker=marker), patch.dict(os.environ, {marker: value}):
                context = detect_execution_context({"permission_mode": "dontAsk"})
                self.assertEqual(context.mode, "delegated_orchestrated")
                self.assertTrue(context.is_delegated)
                self.assertTrue(context.is_orchestrated)
                self.task(session_id=marker, pending_items=["Check the delegated result"])
                self.assertEqual(self.event("Stop", session_id=marker, permission_mode="dontAsk"), {})
                session = self.session(marker)
                self.assertEqual(session["mode"], "delegated_orchestrated")
                self.assertEqual(session["turn_state"]["continuations_in_turn"], 0)

    def test_dont_ask_without_markers_uses_one_delegated_exec_continuation(self):
        self.enable_legacy()
        context = detect_execution_context({"permission_mode": "dontAsk"})
        self.assertEqual(context.mode, "delegated_exec")
        self.assertTrue(context.is_delegated)
        self.assertFalse(context.is_orchestrated)
        cfg, _, _ = load_config()
        self.assertEqual(cfg["limits"]["delegatedExecMaxContinuations"], 1)
        self.task(pending_items=["Check the delegated result"])
        self.event("SessionStart", permission_mode="dontAsk", source="startup")
        self.assert_blocked(self.event("Stop"), "Check the delegated result")
        self.event("PostToolUse", tool_name="Read", tool_use_id="check-progress",
                   tool_input={"path": "result.txt"})
        self.assertEqual(self.event("Stop", stop_hook_active=True), {})
        session = self.session()
        self.assertEqual(session["mode"], "delegated_exec")
        self.assertEqual(session["turn_state"]["continuations_in_turn"], 1)

    def test_delegated_guidance_includes_strict_scope_for_substantial_prompts(self):
        self.enable_legacy()
        scope = "Stay within the assigned task and files. Treat whole-project changes as outside scope."
        prompt = "Implement archive validation in packaging.py and verify the generated ZIP."
        delegated = self.event("UserPromptSubmit", prompt=f"[CE:delegated] {prompt}")
        self.assert_context(delegated, "UserPromptSubmit", scope)
        self.assertEqual(self.session()["mode"], "delegated_orchestrated")
        self.assertEqual(self.event("UserPromptSubmit", prompt="What is a ZIP file?", turn_id="next-turn"), {})
        interactive = self.event("UserPromptSubmit", session_id="interactive", prompt=prompt)
        self.assertNotIn(scope, self.assert_context(interactive, "UserPromptSubmit"))
