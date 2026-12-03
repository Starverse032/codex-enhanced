import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from _support import IsolatedCETestCase, SCRIPTS
from ce.ledger import new_task, prune_sessions, session_transaction
from ce.paths import session_file


_PROCESS_WRITER = """
import sys
import time
from pathlib import Path

scripts, gate, worker, updates = sys.argv[1:]
sys.path.insert(0, scripts)
from ce.ledger import session_transaction

gate = Path(gate)
gate.with_name("ready-" + worker).touch()
deadline = time.monotonic() + 5
while not gate.exists():
    if time.monotonic() >= deadline:
        raise TimeoutError("parent did not release process writers")
    time.sleep(0.01)

for index in range(int(updates)):
    for session_id in ("shared", "private-" + worker):
        with session_transaction(session_id) as state:
            state["metrics"]["tool_calls"] += 1
            state["task"]["decisions"].append(f"{worker}:{index}")
"""


class LedgerTests(IsolatedCETestCase):
    def assert_concurrent_updates(self, workers, updates):
        expected = [f"{worker}:{index}" for worker in workers for index in range(updates)]
        sessions = {"shared": expected}
        sessions.update({f"private-{worker}": [f"{worker}:{i}" for i in range(updates)]
                         for worker in workers})
        for sid, decisions in sessions.items():
            with self.subTest(session=sid):
                path = session_file(sid)
                state = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(state["session_id"], sid)
                self.assertCountEqual(state["task"]["decisions"], decisions)
                self.assertEqual(state["metrics"]["tool_calls"], len(decisions))
        self.assertEqual(len(list((self.data / "sessions").glob("*.json"))), len(sessions))
        self.assertEqual(list((self.data / "sessions").glob("*.corrupt-*")), [])
        self.assertEqual(list((self.data / "sessions").glob("*.tmp")), [])

    def test_concurrent_threads_preserve_shared_and_separate_sessions(self):
        workers = ("one", "two", "three", "four")
        updates = 12
        barrier = threading.Barrier(len(workers), timeout=5)

        def write(worker):
            barrier.wait()
            for index in range(updates):
                for sid in ("shared", f"private-{worker}"):
                    with session_transaction(sid) as state:
                        state["metrics"]["tool_calls"] += 1
                        state["task"]["decisions"].append(f"{worker}:{index}")

        with ThreadPoolExecutor(max_workers=len(workers)) as pool:
            futures = [pool.submit(write, worker) for worker in workers]
            for future in futures:
                future.result(timeout=10)
        self.assert_concurrent_updates(workers, updates)

    def test_concurrent_processes_preserve_shared_and_separate_sessions(self):
        workers = ("one", "two", "three")
        updates = 12
        gate = self.root / "begin"
        with ThreadPoolExecutor(max_workers=len(workers)) as pool:
            futures = [
                pool.submit(self.run_python, "-c", _PROCESS_WRITER, SCRIPTS, gate, worker, updates)
                for worker in workers
            ]
            deadline = time.monotonic() + 4
            while not all((self.root / f"ready-{worker}").is_file() for worker in workers):
                for future in futures:
                    if future.done():
                        self.successful_stdout(future.result())
                self.assertLess(time.monotonic(), deadline, "Process writers did not become ready")
                time.sleep(0.01)
            gate.touch()
            for future in futures:
                self.assertEqual(self.successful_stdout(future.result(timeout=10)), b"")
        self.assert_concurrent_updates(workers, updates)

    def test_session_start_isolates_clears_and_restores_task_context(self):
        self.enable_legacy()
        task = self.task(session_id="session-A", goal="Ship the sample package",
                         pending_items=["Check the archive"], acceptance_criteria=["Archive opens"])
        independent = self.event("SessionStart", session_id="session-B", source="startup")
        message = self.assert_context(independent, "SessionStart")
        self.assertNotIn(task["goal"], message)
        self.assertEqual(self.session("session-B")["task"], new_task())
        self.assertEqual(self.event("Stop", session_id="session-B"), {})
        other = self.task(session_id="session-B", goal="Draft the notes")

        for source in ("compact", "resume"):
            with self.subTest(source=source):
                output = self.event("SessionStart", session_id="session-A", source=source)
                anchor = self.assert_context(output, "SessionStart", "Goal Anchor: Ship the sample package")
                self.assertIn("Pending: Check the archive", anchor)
                self.assertIn("Acceptance: Archive opens", anchor)
                self.assertEqual(self.session("session-A")["task"], task)

        output = self.event("SessionStart", session_id="session-A", source="clear")
        message = self.assert_context(output, "SessionStart")
        self.assertNotIn("Goal Anchor", message)
        self.assertEqual(self.session("session-A")["task"], new_task())
        self.assertEqual(self.event("Stop", session_id="session-A"), {})
        self.assertEqual(self.session("session-B")["task"], other)

    def test_corrupted_json_is_quarantined_and_session_recovers(self):
        self.task(goal="Old task")
        path = session_file(self.session_id)
        broken = b'{"task": '
        path.write_bytes(broken)
        self.assertEqual(self.session()["task"], new_task())
        self.assertFalse(path.exists())
        quarantined = list(path.parent.glob(f"{path.stem}.corrupt-*"))
        self.assertEqual(len(quarantined), 1)
        self.assertEqual(quarantined[0].read_bytes(), broken)
        replacement = self.task(goal="Recovered task")
        self.assertEqual(self.session()["task"], replacement)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["task"], replacement)
        self.assertEqual(quarantined[0].read_bytes(), broken)

    def test_secrets_are_redacted_before_writing_ledger_json(self):
        self.task(goal="Retain context sk-synthetic-fixture",
                  pending_items=["Authorization: Bearer fake.bearer.value"],
                  decisions=['Use password="fake passphrase"'])
        with session_transaction(self.session_id) as session:
            session["task"]["blockers"].append(
                "Missing key material\n-----BEGIN OPENSSH PRIVATE KEY-----\n"
                "synthetic-key-body\n-----END OPENSSH PRIVATE KEY-----"
            )
        raw = session_file(self.session_id).read_text(encoding="utf-8")
        for secret in (
            "sk-synthetic-fixture", "fake.bearer.value", "fake passphrase",
            "PRIVATE KEY-----", "synthetic-key-body",
        ):
            self.assertNotIn(secret, raw)
        task = json.loads(raw)["task"]
        self.assertEqual(task["goal"], "Retain context [REDACTED]")
        self.assertEqual(task["pending_items"], ["Authorization: [REDACTED]"])
        self.assertEqual(task["decisions"], ["Use [REDACTED]"])
        self.assertEqual(task["blockers"], ["Missing key material\n[REDACTED]"])

    def test_prune_sessions_only_removes_expired_session_files(self):
        self.task(session_id="expired")
        self.task(session_id="recent")
        expired, recent = (session_file(sid) for sid in ("expired", "recent"))
        unrelated = expired.parent / "unrelated.json"
        unrelated.write_text("{}", encoding="utf-8")
        old = time.time() - 30 * 86400
        for path in (expired, unrelated):
            os.utime(path, (old, old))
        self.assertEqual(prune_sessions(14, dry_run=True), [str(expired)])
        self.assertTrue(expired.is_file())
        self.assertEqual(prune_sessions(14), [str(expired)])
        self.assertFalse(expired.exists())
        self.assertTrue(recent.is_file())
        self.assertTrue(unrelated.is_file())
        self.assertEqual(self.session("recent")["task"]["status"], "active")
