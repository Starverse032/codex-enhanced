"""Temporary CE sandbox and shared hook/CLI test drivers."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch


REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "plugins" / "codex-enhanced"
SCRIPTS = PLUGIN / "scripts"
HOOK = SCRIPTS / "ce_hook.py"
CLI = SCRIPTS / "ce_cli.py"
EVENTS = (
    "SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest",
    "PostToolUse", "PreModelRequest", "PostModelRequest", "SubagentStart",
    "SubagentStop", "PreCompact", "PostCompact", "Stop", "Interrupt", "SessionEnd",
)

with patch.object(sys, "path", [str(SCRIPTS), *sys.path]), patch.object(
    sys, "dont_write_bytecode", True
):
    from ce import hooks, installer, ledger


class IsolatedCETestCase(unittest.TestCase):
    session_id = "test-session"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ce-unittest-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data = self.root / "data"
        self.codex = self.root / "codex-home"
        self.home = self.root / "home"
        self.bin = self.root / "bin"
        for path in (self.codex, self.home, self.bin):
            path.mkdir()
        env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
        env.update({
            "CODEX_ENHANCED_DATA": str(self.data),
            "CODEX_HOME": str(self.codex),
            "PLUGIN_ROOT": str(PLUGIN),
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "APPDATA": str(self.home / "AppData" / "Roaming"),
            "LOCALAPPDATA": str(self.home / "AppData" / "Local"),
            "ProgramFiles": str(self.root / "program-files"),
            "PATH": str(self.bin),
            "TMPDIR": str(self.root),
            "TEMP": str(self.root),
            "TMP": str(self.root),
            "PYTHONNOUSERSITE": "1",
        })
        env_patch = patch.dict(os.environ, env, clear=True)
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def enable_legacy(self, config=None):
        cfg = {**(config or {})}
        cfg["modules"] = {**cfg.get("modules", {}), "modelIntervention": True}
        self.data.mkdir(exist_ok=True)
        (self.data / "config.json").write_text(json.dumps(cfg), encoding="utf-8")

    def payload(self, event, **fields):
        return {
            "hook_event_name": event, "session_id": self.session_id,
            "turn_id": "test-turn", "cwd": str(self.root), **fields,
        }

    def event(self, event, **fields):
        output = hooks.dispatch(event, self.payload(event, **fields), source="plugin")
        self.assert_no_hook_errors()
        return output

    def assert_no_hook_errors(self):
        errors = self.data / "errors.log"
        if errors.is_file():
            self.fail(errors.read_text(encoding="utf-8"))

    def session(self, session_id=None):
        return ledger.load_session(session_id or self.session_id)

    def task(self, action="set", *, session_id=None, **fields):
        if action == "set":
            fields.setdefault("goal", "Deliver the requested change")
        return ledger.task_command(action, session_id or self.session_id, **fields)

    def run_python(self, *args, stdin=b""):
        return subprocess.run(
            [sys.executable, "-B", "-X", "utf8", *map(str, args)], input=stdin,
            capture_output=True, cwd=self.root, env=os.environ.copy(), timeout=10,
        )

    def successful_stdout(self, result):
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
        self.assertEqual(result.stderr, b"")
        return result.stdout

    def raw_hook(self, stdin, *, source="plugin", event=""):
        started = time.perf_counter()
        result = self.run_python(HOOK, "--source", source, "--event", event, stdin=stdin)
        elapsed = time.perf_counter() - started
        label = event or stdin[:160]
        self.assertLess(elapsed, 0.5, f"{label!r} took {elapsed * 1000:.1f} ms")
        output = json.loads(self.successful_stdout(result))
        self.assertIsInstance(output, dict)
        self.assert_no_hook_errors()
        return output

    def hook(self, event, *, registration="plugin", **fields):
        payload = json.dumps(self.payload(event, **fields)).encode("utf-8")
        return self.raw_hook(payload, source=registration)

    def cli(self, *args):
        return json.loads(self.successful_stdout(self.run_python(CLI, *args)))

    def assert_context(self, output, event, expected=None):
        self.assertEqual(set(output), {"hookSpecificOutput"})
        specific = output["hookSpecificOutput"]
        self.assertEqual(set(specific), {"hookEventName", "additionalContext"})
        self.assertEqual(specific["hookEventName"], event)
        message = specific["additionalContext"]
        self.assertIsInstance(message, str)
        self.assertTrue(message)
        if expected is not None:
            self.assertIn(expected, message)
        return message

    def assert_blocked(self, output, reason):
        self.assertEqual(set(output), {"decision", "reason"})
        self.assertEqual(output["decision"], "block")
        self.assertIsInstance(output["reason"], str)
        self.assertIn(reason, output["reason"])


class LegacyCETestCase(IsolatedCETestCase):
    def setUp(self):
        super().setUp()
        self.enable_legacy()
