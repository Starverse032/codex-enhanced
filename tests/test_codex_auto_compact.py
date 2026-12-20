import json
from pathlib import Path
import sqlite3
import time
import unittest
from unittest.mock import patch

from _support import IsolatedCETestCase
from ce import codex_auto_compact, config


class CodexAutoCompactTests(IsolatedCETestCase):
    def _write_rollout(self, name: str, events: list[dict]) -> Path:
        path = self.codex / "sessions" / "2026" / "12" / "20" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
        return path

    def _create_state_db(self, rows: list[tuple]) -> Path:
        db = self.codex / "state_5.sqlite"
        db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db)
        conn.execute(
            """CREATE TABLE threads (
                id TEXT PRIMARY KEY,
                rollout_path TEXT NOT NULL,
                cwd TEXT NOT NULL,
                source TEXT NOT NULL,
                archived INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL,
                updated_at_ms INTEGER NOT NULL
            )"""
        )
        conn.executemany(
            "INSERT INTO threads (id, rollout_path, cwd, source, archived, updated_at, updated_at_ms) VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
        conn.close()
        return db

    def test_inspect_rollout_usage_states(self):
        # Below 80%
        p_low = self._write_rollout(
            "low.jsonl",
            [
                {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "t1"}},
                {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"total_tokens": 100000}, "model_context_window": 200000}}},
                {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "t1"}},
            ],
        )
        low = codex_auto_compact.inspect_rollout_usage(p_low)
        self.assertTrue(low["eligible"])
        self.assertEqual(low["usage_percent"], 50.0)

        # Above 80%
        p_high = self._write_rollout(
            "high.jsonl",
            [
                {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "t2"}},
                {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"total_tokens": 170000}, "model_context_window": 200000}}},
                {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "t2"}},
            ],
        )
        high = codex_auto_compact.inspect_rollout_usage(p_high)
        self.assertTrue(high["eligible"])
        self.assertEqual(high["usage_percent"], 85.0)
        self.assertEqual(high["turn_id"], "t2")

        # Turn still in progress (task_started after task_complete)
        p_active = self._write_rollout(
            "active.jsonl",
            [
                {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "t1"}},
                {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "t1"}},
                {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "t2"}},
                {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"total_tokens": 190000}, "model_context_window": 200000}}},
            ],
        )
        active = codex_auto_compact.inspect_rollout_usage(p_active)
        self.assertFalse(active["eligible"])
        self.assertFalse(active["turn_finished"])

        # Already compacted after task_complete
        p_done = self._write_rollout(
            "compacted.jsonl",
            [
                {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "t3"}},
                {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"total_tokens": 180000}, "model_context_window": 200000}}},
                {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "t3"}},
                {"type": "event_msg", "payload": {"type": "context_compacted"}},
            ],
        )
        comp = codex_auto_compact.inspect_rollout_usage(p_done)
        self.assertFalse(comp["eligible"])
        self.assertTrue(comp["already_compacted"])

    def test_scan_respects_enabled_threshold_filters_and_dedup(self):
        now = time.time()
        now_ms = int(now * 1000)
        r_ok = self._write_rollout(
            "ok.jsonl",
            [
                {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "turn-a"}},
                {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"total_tokens": 165000}, "model_context_window": 200000}}},
                {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "turn-a"}},
            ],
        )
        r_arch = self._write_rollout(
            "arch.jsonl",
            [
                {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "turn-b"}},
                {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"total_tokens": 195000}, "model_context_window": 200000}}},
                {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "turn-b"}},
            ],
        )
        r_sub = self._write_rollout(
            "sub.jsonl",
            [
                {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "turn-c"}},
                {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"total_tokens": 195000}, "model_context_window": 200000}}},
                {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "turn-c"}},
            ],
        )
        self._create_state_db([
            ("tid-ok", str(r_ok), str(self.repo), "vscode", 0, int(now), now_ms),
            ("tid-arch", str(r_arch), str(self.repo), "vscode", 1, int(now), now_ms),
            ("tid-sub", str(r_sub), str(self.repo), '{"subagent":"review"}', 0, int(now), now_ms),
        ])

        calls = []

        def fake_compact(_exe, _cwd, tid):
            calls.append(tid)
            return {"thread_id": tid, "status": "completed", "error": ""}

        # Disabled by default
        cfg_off, _, _ = config.load_config(self.data)
        self.assertFalse(cfg_off["autoCompact"]["enabled"])
        self.assertEqual(cfg_off["autoCompact"]["thresholdPercent"], 80)
        self.assertEqual(
            codex_auto_compact.scan_and_compact_once(self.codex, self.data, cfg_off, compact_fn=fake_compact, now=now),
            [],
        )
        self.assertEqual(calls, [])

        # Enable and trigger once
        saved = config.save_auto_compact_config(enabled=True, threshold_percent=80, explicit_data_dir=self.data)
        self.assertTrue(saved["autoCompact"]["enabled"])
        cfg_on, _, _ = config.load_config(self.data)
        triggered = codex_auto_compact.scan_and_compact_once(
            self.codex, self.data, cfg_on, compact_fn=fake_compact, now=now
        )
        self.assertEqual([t["thread_id"] for t in triggered], ["tid-ok"])
        self.assertEqual(calls, ["tid-ok"])

        # Same turn_id must not re-trigger even after cooldown
        triggered_again = codex_auto_compact.scan_and_compact_once(
            self.codex, self.data, cfg_on, compact_fn=fake_compact, now=now + 500
        )
        self.assertEqual(triggered_again, [])

        # New turn within cooldown must not re-trigger
        self._write_rollout(
            "ok.jsonl",
            [
                {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "turn-a2"}},
                {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"total_tokens": 170000}, "model_context_window": 200000}}},
                {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "turn-a2"}},
            ],
        )
        triggered_cd = codex_auto_compact.scan_and_compact_once(
            self.codex, self.data, cfg_on, compact_fn=fake_compact, now=now + 30
        )
        self.assertEqual(triggered_cd, [])

        # New turn after cooldown triggers cleanly
        triggered_next = codex_auto_compact.scan_and_compact_once(
            self.codex, self.data, cfg_on, compact_fn=fake_compact, now=now + 200
        )
        self.assertEqual([t["thread_id"] for t in triggered_next], ["tid-ok"])
        self.assertEqual(calls, ["tid-ok", "tid-ok"])

    def test_save_auto_compact_config_validation(self):
        with self.assertRaises(ValueError):
            config.save_auto_compact_config(threshold_percent=30, explicit_data_dir=self.data)
        with self.assertRaises(ValueError):
            config.save_auto_compact_config(threshold_percent=99, explicit_data_dir=self.data)
        res = config.save_auto_compact_config(enabled=True, threshold_percent=85, explicit_data_dir=self.data)
        self.assertTrue(res["autoCompact"]["enabled"])
        self.assertEqual(res["autoCompact"]["thresholdPercent"], 85)

    def test_scan_does_not_resolve_codex_binary_when_below_threshold(self):
        now = time.time()
        now_ms = int(now * 1000)
        r_low = self._write_rollout(
            "below.jsonl",
            [
                {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "t-low"}},
                {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"total_tokens": 100000}, "model_context_window": 200000}}},
                {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "t-low"}},
            ],
        )
        self._create_state_db([
            ("tid-low", str(r_low), str(self.repo), "vscode", 0, int(now), now_ms),
        ])
        config.save_auto_compact_config(enabled=True, threshold_percent=80, explicit_data_dir=self.data)
        cfg_on, _, _ = config.load_config(self.data)
        with patch.object(codex_auto_compact, "find_codex_binary") as mock_find:
            res = codex_auto_compact.scan_and_compact_once(self.codex, self.data, cfg_on, now=now)
        self.assertEqual(res, [])
        mock_find.assert_not_called()

    def test_try_scan_lock_is_mutually_exclusive(self):
        lock_path = self.data / codex_auto_compact.LOCK_FILENAME
        with codex_auto_compact._try_scan_lock(lock_path) as first:
            self.assertTrue(first)
            with codex_auto_compact._try_scan_lock(lock_path) as second:
                self.assertFalse(second)
        with codex_auto_compact._try_scan_lock(lock_path) as third:
            self.assertTrue(third)


if __name__ == "__main__":
    unittest.main()
