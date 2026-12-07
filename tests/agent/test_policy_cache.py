"""Policy qua restart: dùng DB tạm, không chạm Service hoặc khóa desktop."""

from contextlib import closing
from datetime import date
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from agent.ogk_agent.policy.demo_policy import get_demo_policy, get_updated_demo_policy
from agent.ogk_agent.service import console
from agent.ogk_agent.storage.counter_store import CounterStore


ROOT = Path(__file__).resolve().parents[2]


class PolicyCacheTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix=".ogk-policy-", dir=ROOT)
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name)
        self.assertTrue(self.path.resolve().is_relative_to(ROOT.resolve()))

    def test_old_database_migrates_without_losing_usage(self):
        with closing(sqlite3.connect(self.path / "agent.db")) as db:
            db.execute("CREATE TABLE counter_state (id INTEGER PRIMARY KEY, quota_day TEXT, used_seconds REAL)")
            db.execute("INSERT INTO counter_state VALUES (1, ?, 17)", (date.today().isoformat(),))
            db.commit()
        console.initialize_state(self.path)
        self.assertEqual(console.counter.used_seconds, 17)
        self.assertEqual(console.counter_store.load_policy(), get_demo_policy())
        self.assertEqual(console.counter_store.load()[2]["remaining_seconds"], 0)

    def test_restart_restores_policy_and_usage_together(self):
        console.initialize_state(self.path)
        console.counter_store.save_policy(get_updated_demo_policy())
        console.counter_store.save(date.today(), 17)
        console.initialize_state(self.path)
        self.assertEqual(console.active_policy["version"], 2)
        self.assertEqual(console.counter.used_seconds, 17)
        self.assertEqual(console.counter.remaining_seconds, 583)
        # Mạng không tham gia initialize_state: cache vẫn dùng được khi offline.

    def test_invalid_or_wrong_child_cache_does_not_fall_back_to_demo(self):
        store = CounterStore(self.path / "agent.db")
        wrong_child = get_updated_demo_policy()
        wrong_child["child_id"] = 2
        invalid_rule = get_updated_demo_policy()
        invalid_rule["content"]["weekday_seconds"] = -1
        for payload in ("invalid json", "[]", json.dumps(wrong_child), json.dumps(invalid_rule)):
            with self.subTest(payload=payload[:30]):
                with closing(sqlite3.connect(store.db_path)) as db:
                    db.execute("INSERT OR REPLACE INTO policy_state VALUES (1, ?)", (payload,))
                    db.commit()
                with self.assertRaises(ValueError):
                    console.initialize_state(self.path)

    def run_one_tick(self):
        # Chạy chính vòng Counter; chỉ thay đồng hồ và API desktop để thử nhanh.
        with patch.object(console.stop_event, "wait", side_effect=[False, True]), \
             patch.object(console.time, "monotonic", side_effect=[100.0, 101.0, 101.0]), \
             patch.object(console, "USE_TRAY_ACTIVITY", False), \
             patch.object(console, "get_idle_seconds", return_value=0), \
             patch.object(console, "is_session_locked", return_value=False), \
             patch.object(console, "lock_workstation", side_effect=AssertionError("No desktop lock")):
            console.run_counter()

    def test_pending_policy_is_persisted_when_counter_applies_it(self):
        console.initialize_state(self.path)
        self.assertTrue(console.submit_policy(get_updated_demo_policy()))
        self.run_one_tick()
        self.assertIsNone(console.pending_policy)
        self.assertEqual(console.active_policy["version"], 2)
        console.initialize_state(self.path)
        self.assertEqual(console.active_policy["version"], 2)
        self.assertEqual(console.counter.used_seconds, 1)
        self.assertEqual(console.counter.remaining_seconds, 599)

    def test_failed_policy_write_does_not_publish_new_version(self):
        console.initialize_state(self.path)
        original_quota = console.counter.quota_seconds
        self.assertTrue(console.submit_policy(get_updated_demo_policy()))
        with patch.object(console.counter_store, "save_policy", side_effect=sqlite3.OperationalError("disk full")):
            with self.assertRaises(sqlite3.OperationalError):
                self.run_one_tick()
        self.assertEqual(console.active_policy["version"], 1)
        self.assertEqual(console.counter.quota_seconds, original_quota)
        self.assertEqual(console.counter_store.load_policy()["version"], 1)
        self.assertEqual(console.pending_policy["version"], 2)


if __name__ == "__main__":
    unittest.main()
