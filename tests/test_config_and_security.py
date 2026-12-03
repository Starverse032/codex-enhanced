import hashlib
import json

from _support import IsolatedCETestCase
from ce.config import load_config, save_config, validate_config
from ce.paths import session_file, validate_session_id


class ConfigAndSecurityTests(IsolatedCETestCase):
    def test_presets_load_expected_toggles_and_limits(self):
        modules = {
            "modelIntervention": False,
            "intentEngine": True, "dynamicContext": True, "completionGate": True,
            "executionGuard": True, "taskLedger": True, "efficiencyMonitor": True,
            "subagentCompat": True, "nativeGoalCompat": True,
        }
        limits = {
            "maxContinuations": 2, "delegatedMaxContinuations": 0,
            "delegatedExecMaxContinuations": 1, "maxConsecutiveFailures": 3,
            "maxTaskMinutes": 45, "maxIdenticalFailedRetries": 3,
            "maxRedundantReads": 3, "maxPollingLoops": 5,
            "retentionDays": 14, "maxContextChars": 1800,
        }
        for preset, cap, verify_after_edits in (
            ("light", 0, False), ("balanced", 3, True), ("persistent", 5, True),
        ):
            with self.subTest(preset=preset):
                path = save_config({"preset": preset})
                cfg, warnings, loaded_path = load_config()
                self.assertEqual(warnings, [])
                self.assertEqual(loaded_path, path)
                self.assertEqual(cfg["preset"], preset)
                expected_modules = modules if cap else {**modules, "completionGate": False, "taskLedger": False}
                self.assertEqual(cfg["modules"], expected_modules)
                self.assertEqual(cfg["limits"], {**limits, "maxContinuations": cap})
                self.assertIs(cfg["completion"]["requireVerificationAfterEdits"], verify_after_edits)
                self.assertIs(cfg["guard"]["blockRepeatFailures"], preset != "light")

    def test_module_overrides_are_independent(self):
        baseline, _, _ = load_config()
        for module in baseline["modules"]:
            with self.subTest(module=module):
                save_config({"modules": {module: False}})
                config, warnings, _ = load_config()
                self.assertEqual(warnings, [])
                self.assertEqual(config["modules"], {**baseline["modules"], module: False})

    def test_disabled_completion_gate_and_ledger_allow_stop(self):
        for module in ("completionGate", "taskLedger"):
            with self.subTest(module=module):
                save_config({"modules": {module: False}})
                self.task(session_id=module, pending_items=["Check the result"])
                self.assertEqual(self.event("Stop", session_id=module), {})
                self.assertEqual(self.session(module)["task"]["pending_items"], ["Check the result"])

    def test_disabled_execution_guard_skips_nudges_and_denials(self):
        save_config({"modules": {"executionGuard": False}})
        tool = {"tool_name": "exec_command", "tool_input": {"cmd": "python -m unittest"}}
        for index in range(4):
            self.assertEqual(self.event("PostToolUse", **tool, tool_use_id=f"failed-{index}",
                                        tool_response={"exit_code": 1}), {})
        self.assertEqual(self.event("PreToolUse", **tool, tool_use_id="retest"), {})
        session = self.session()
        self.assertEqual(session["guard_state"]["fail_streaks"], {})
        self.assertEqual(session["metrics"]["tool_failures"], 4)

    def test_disabled_context_modules_skip_context_injection(self):
        self.enable_legacy({"modules": {"dynamicContext": False}})
        self.assertEqual(self.event("SessionStart", source="startup"), {})
        self.assert_context(self.event("UserPromptSubmit", prompt="Build the report."), "UserPromptSubmit")
        save_config({"modules": {"dynamicContext": False, "intentEngine": False}})
        self.assertEqual(self.event("UserPromptSubmit", prompt="Build the archive."), {})

    def test_disabled_monitor_skips_metrics_and_keeps_turn_status(self):
        save_config({"modules": {"efficiencyMonitor": False}})
        self.event("PreModelRequest", request_id="test-request")
        self.event("PostModelRequest", request_id="test-request", status="failed",
                   token_usage={"total_tokens": 17})
        session = self.session()
        self.assertEqual(session["metrics"]["hook_calls"], 0)
        self.assertEqual(session["metrics"]["model_requests"], 0)
        self.assertEqual(session["metrics"]["model_failures"], 0)
        self.assertEqual(session["metrics"]["token_usage"]["total_tokens"], 0)
        self.assertEqual(session["turn_state"]["last_model_status"], "failed")

    def test_disabled_compatibility_modules_skip_subagent_and_goal_detection(self):
        save_config({"modules": {"subagentCompat": False, "nativeGoalCompat": False}})
        self.assertEqual(self.event("SubagentStart", agent_id="test-agent"), {})
        self.assertEqual(self.event("UserPromptSubmit", prompt="/goal Ship the package",
                                    permission_mode="dontAsk"), {})
        session = self.session()
        self.assertEqual(session["subagents"], {})
        self.assertEqual(session["mode"], "interactive")
        self.assertIs(session["native_goal_active"], False)

    def test_invalid_config_json_falls_back_with_warning(self):
        default, _, path = load_config()
        path.parent.mkdir()
        path.write_text('{"preset":', encoding="utf-8")
        effective, warnings, loaded_path = load_config()
        self.assertEqual(effective, default)
        self.assertEqual(loaded_path, path)
        self.assertEqual(len(warnings), 1)
        self.assertIn("failed to read", warnings[0])
        self.assertIn("fell back to defaults", warnings[0])

    def test_out_of_bounds_and_invalid_overrides_keep_safe_defaults(self):
        config, warnings = validate_config({
            "preset": "unsupported",
            "modules": {"completionGate": "false"},
            "limits": {"maxContinuations": 21, "maxIdenticalFailedRetries": 0, "retentionDays": True},
            "compatibility": {"dedupWindowSeconds": -0.1},
        })
        default, _, _ = load_config()
        self.assertEqual(config, default)
        self.assertCountEqual([warning.split()[0] for warning in warnings], [
            "invalid", "modules.completionGate", "limits.maxContinuations",
            "limits.maxIdenticalFailedRetries", "limits.retentionDays", "compatibility.dedupWindowSeconds",
        ])
        self.assertEqual(sum("out of bounds" in warning for warning in warnings), 3)

    def test_path_traversal_and_control_chars_are_rejected(self):
        invalid = (
            "..", ".", "../escape", r"..\escape", "/absolute", r"C:\absolute", "C:relative",
            "a\x00b", "a\nb", "\rleading", "trailing\t", "a\x7fb", "\u0085",
            "", " ", "x" * 257, None,
        )
        for session_id in invalid:
            with self.subTest(session_id=session_id):
                with self.assertRaises(ValueError):
                    validate_session_id(session_id)
                with self.assertRaises(ValueError):
                    session_file(session_id)
        sid = "valid session-会话"
        self.assertEqual(validate_session_id(f" {sid} "), sid)
        digest = hashlib.sha256(sid.encode("utf-8")).hexdigest()
        self.assertEqual(session_file(sid), self.data / "sessions" / f"{digest}.json")
        self.assertFalse(self.data.exists())

    def test_oversized_stdin_fails_open_without_dispatching(self):
        payload = json.dumps(self.payload("SessionStart", source="startup")).encode("utf-8")
        limit = 512 * 1024
        at_limit = payload.ljust(limit, b" ")
        self.assertEqual(self.raw_hook(at_limit + b" "), {})
        self.assertFalse(self.data.exists())
        self.assertEqual(self.raw_hook(at_limit), {})
        self.assertTrue(self.data.exists())
