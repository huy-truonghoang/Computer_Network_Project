"""Targeted tests for FR-01: changing today's applicable quota resets today's daily bonus to 0."""

from datetime import date, datetime, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from agent.ogk_agent.service import console as c


def _make_policy(version: int, weekday_sec: int, weekend_sec: int, *, app_rules=None, dns_rules=None):
    return {
        "policy_id": f"policy_v{version}",
        "child_id": 1,
        "version": version,
        "content": {
            "weekday_seconds": weekday_sec,
            "weekend_seconds": weekend_sec,
            "schedule": [[True] * 48 for _ in range(7)],
            "grace_seconds": 60,
            "idle_timeout_seconds": 300,
            "app_rules": app_rules or [],
            "dns_rules": dns_rules or {"whitelist": [], "blacklist": []},
        },
    }


def _tick_once(moment: datetime):
    stop = Mock()
    ticks = [0]

    def wait(_sec):
        ticks[0] += 1
        return ticks[0] > 1

    stop.wait.side_effect = wait
    stop.is_set.return_value = False
    dt_mock = Mock()
    dt_mock.now.return_value = moment
    with patch.object(c, "datetime", dt_mock), patch.object(c, "stop_event", stop), \
         patch.object(c, "USE_TRAY_ACTIVITY", False), \
         patch.object(c, "get_idle_seconds", return_value=0.0), \
         patch.object(c, "is_session_locked", return_value=True), \
         patch.object(c, "app_controller", None):
        c.run_counter()


class FR01QuotaBonusTests(unittest.TestCase):
    def test_change_today_quota_resets_bonus_preserves_used_and_survives_reboot(self):
        monday = datetime(2026, 12, 21, 10, 0, 0)  # weekday
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            c.initialize_state(folder)
            # Initial v1: 120m weekday, 180m weekend
            c.submit_policy(_make_policy(2, 7200, 10800))
            _tick_once(monday)
            # Grant 15m bonus and record 20m used
            c.counter.current_day = monday.date()
            c.counter.used_seconds = 1200.0
            c.counter.set_bonus_seconds(monday.date(), 900.0)
            c.counter_store.save(monday.date(), 1200.0)
            import sqlite3
            from contextlib import closing
            with closing(sqlite3.connect(c.counter_store.db_path)) as db:
                db.execute(
                    "INSERT OR REPLACE INTO emergency_state (id, emergency_locked, bonus_day, bonus_seconds, pending_os_lock) "
                    "VALUES (1, 0, ?, 900.0, 0)",
                    (monday.date().isoformat(),),
                )
                db.commit()
            self.assertEqual(c.counter.quota_seconds, 8100)  # 120m + 15m
            self.assertEqual(c.counter.remaining_seconds, 6900)  # 115m

            # Change today's weekday quota 120m -> 60m (3600s)
            c.submit_policy(_make_policy(3, 3600, 10800))
            _tick_once(monday)
            self.assertEqual(c.counter.bonus_seconds, 0.0)
            self.assertEqual(c.counter.used_seconds, 1200.0)
            self.assertEqual(c.counter.quota_seconds, 3600)
            self.assertEqual(c.counter.remaining_seconds, 2400.0)  # 40m

            # Simulate reboot: reload state from SQLite
            dt_mock = Mock()
            dt_mock.now.return_value = monday
            with patch.object(c, "datetime", dt_mock):
                c.initialize_state(folder)
            self.assertEqual(c.counter.bonus_seconds, 0.0)
            self.assertEqual(c.counter.used_seconds, 1200.0)
            self.assertEqual(c.counter.quota_seconds, 3600)

    def test_same_quota_or_other_day_quota_keeps_bonus(self):
        monday = datetime(2026, 12, 21, 10, 0, 0)  # weekday
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            c.initialize_state(folder)
            c.submit_policy(_make_policy(2, 7200, 10800))
            _tick_once(monday)
            c.counter.current_day = monday.date()
            c.counter.used_seconds = 600.0
            c.counter.set_bonus_seconds(monday.date(), 900.0)

            # Policy v3: change rules only (same weekday/weekend quota) -> keep bonus
            c.submit_policy(_make_policy(
                3, 7200, 10800,
                dns_rules={"whitelist": [], "blacklist": [{"rule_id": "r1", "domain": "example.org", "set_by": "parent"}]},
            ))
            _tick_once(monday)
            self.assertEqual(c.counter.bonus_seconds, 900.0)
            self.assertEqual(c.counter.quota_seconds, 8100)

            # Policy v4: change weekend quota only on Monday -> keep today's bonus
            c.submit_policy(_make_policy(4, 7200, 5400))
            _tick_once(monday)
            self.assertEqual(c.counter.bonus_seconds, 900.0)
            self.assertEqual(c.counter.quota_seconds, 8100)

            # Re-submitting same version v4 -> keep bonus
            self.assertFalse(c.submit_policy(_make_policy(4, 7200, 5400)))
            _tick_once(monday)
            self.assertEqual(c.counter.bonus_seconds, 900.0)


if __name__ == "__main__":
    unittest.main()
