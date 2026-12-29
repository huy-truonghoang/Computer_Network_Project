"""Unit tests for T07 Module 4 Emergency Commands (lock, unlock, add_time, recovery)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import secrets
import tempfile
import threading
import unittest
from unittest.mock import patch

from agent.ogk_agent.service import console
from agent.ogk_agent.service.config import PROJECT_ROOT
from agent.ogk_agent.service.emergency_commands import (
    EmergencyCommandController,
    evaluate_time_status,
)
from agent.ogk_agent.service.workstation import configure_locking
from agent.ogk_agent.time_tracking.counter import TimeCounter
from agent.ogk_agent.time_tracking.schedule import WeeklySchedule
from contracts.command_protocol import sign_command, utc_text


def _signed_command(
    key: bytes,
    command_id: int,
    command_type: str,
    *,
    device_id: int = 11,
    payload: dict | None = None,
    created: datetime | None = None,
    ttl: timedelta = timedelta(minutes=2),
) -> dict:
    moment = created or (datetime.now(timezone.utc) - timedelta(seconds=1))
    envelope = {
        "type": "command",
        "command_id": command_id,
        "device_id": device_id,
        "command_type": command_type,
        "payload": {} if payload is None else payload,
        "created_at": utc_text(moment),
        "expires_at": utc_text(moment + ttl),
    }
    return {**envelope, "signature": sign_command(envelope, key)}


class EmergencyRulesUnitTests(unittest.TestCase):
    def test_evaluate_time_status_precedence(self):
        self.assertEqual(evaluate_time_status(True, "active", True), ("blocked", "emergency_lock"))
        self.assertEqual(evaluate_time_status(False, "active", True), ("blocked", "emergency_lock"))
        self.assertEqual(evaluate_time_status(False, "active", False), ("blocked", "outside_schedule"))
        self.assertEqual(evaluate_time_status(True, "blocked", False), ("blocked", "quota_exhausted"))
        self.assertEqual(evaluate_time_status(True, "grace", False), ("grace", None))
        self.assertEqual(evaluate_time_status(True, "active", False), ("active", None))

    def test_time_counter_bonus_preserves_used_policy_update_and_day_rollover(self):
        day = date(2026, 12, 7)  # Monday
        counter = TimeCounter(1800, 3600, day)
        counter.update(120.5, active=True)
        counter.set_bonus_seconds(day, 900.0)
        self.assertEqual(counter.used_seconds, 120.5)
        self.assertEqual(counter.quota_seconds, 2700)
        self.assertIs(type(counter.quota_seconds), int)
        self.assertEqual(counter.remaining_seconds, 2579.5)

        # Updating daily policy on the same day keeps today's emergency bonus.
        counter.set_quota(1200, 2400)
        self.assertEqual(counter.quota_seconds, 2100)
        self.assertEqual(counter.used_seconds, 120.5)

        # Advancing to the next day clears yesterday's bonus.
        self.assertTrue(counter.advance_day(date(2026, 12, 8)))
        self.assertEqual(counter.bonus_seconds, 0.0)
        self.assertEqual(counter.quota_seconds, 1200)
        self.assertEqual(counter.used_seconds, 0.0)


class EmergencyCommandsConsoleTests(unittest.TestCase):
    def setUp(self):
        configure_locking(False)
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.folder = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=PROJECT_ROOT, prefix=".ogk-em-")))
        self.key = secrets.token_bytes(32)
        self.device_id = 11
        stack.enter_context(patch.object(console, "stop_event", threading.Event()))
        stack.enter_context(patch.object(console, "USE_TRAY_ACTIVITY", False))
        console.initialize_state(self.folder)
        with console.state_lock:
            console.weekly_schedule = WeeklySchedule([[True] * 48 for _ in range(7)])
            console.counter.set_quota(180, 180)
            console.time_status["state"] = "active"
            console.time_status["blocked_reason"] = None

    def _controller(self) -> EmergencyCommandController:
        return EmergencyCommandController(
            console.counter_store,
            self.device_id,
            self.key,
            on_state_synced=console.sync_emergency_state,
            snapshot_ram_usage=console.snapshot_ram_usage,
            enforce_os_lock=console.enforce_pending_os_lock,
        )

    def _tick(self, *, active_moment: datetime | None = None):
        moment = active_moment or datetime(2026, 12, 6, 12, 0)
        with patch.object(console.stop_event, "wait", side_effect=[False, True]), \
             patch.object(console, "datetime", type("DT", (), {"now": staticmethod(lambda: moment)})), \
             patch.object(console, "get_idle_seconds", return_value=0.0), \
             patch.object(console, "is_session_locked", return_value=False):
            console.run_counter()

    def test_reward_atomic_retry_restart_conflict_and_ordinary_time(self):
        ctrl = self._controller()

        def command(cid, minutes=15, reward="task-8"):
            return _signed_command(self.key, cid, "add_time", payload={"minutes": minutes, "reward_id": reward})

        for cid, invalid in enumerate(("", None, 1, True, " bad", "x" * 129), 20):
            self.assertEqual(ctrl.process(command(cid, reward=invalid)).reason, "rejected")
        first = command(1)
        def receipts():
            with closing(sqlite3.connect(console.counter_store.db_path)) as db:
                return db.execute("SELECT reward_id, minutes FROM applied_rewards").fetchall()

        self.assertEqual(ctrl.process({**first, "signature": "0" * 64}).reason, "invalid_signature")
        with patch.object(ctrl, "_record_override", side_effect=RuntimeError("rollback")):
            self.assertEqual(ctrl.process(first).reason, "temporary_failure")
        self.assertEqual(console.counter_store.load_emergency_state(date.today())["bonus_seconds"], 0)
        self.assertEqual(receipts(), [])
        self.assertIsNone(ctrl.process(first).reason)
        self.assertEqual(console.counter_store.load_emergency_state(date.today())["bonus_seconds"], 900)
        self.assertIsNone(ctrl.process(first).reason)
        console.initialize_state(self.folder)
        restarted = self._controller()
        self.assertIsNone(restarted.process(command(2)).reason)
        self.assertEqual(restarted.process(command(3, 20)).reason, "rejected")
        self.assertEqual(console.counter.bonus_seconds, 900)
        ordinary = _signed_command(self.key, 4, "add_time", payload={"minutes": 1})
        self.assertIsNone(restarted.process(ordinary).reason)
        self.assertEqual(console.counter.bonus_seconds, 960)
        self.assertEqual(receipts(), [("task-8", 15)])
        self.assertEqual(console.counter_store.load_emergency_state(date.today())["bonus_seconds"], 960)

    def test_reward_concurrent_different_ids(self):
        controllers = [self._controller(), self._controller()]
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(ctrl.process, _signed_command(
                self.key, i, "add_time", payload={"minutes": 5, "reward_id": "r"}))
                for i, ctrl in enumerate(controllers, 1)]
            self.assertEqual([job.result().reason for job in jobs], [None, None])
        self.assertEqual(console.counter_store.load_emergency_state(date.today())["bonus_seconds"], 300)

    def test_hmac_rejection_and_invalid_add_time_payload_do_not_mutate_state(self):
        ctrl = self._controller()
        valid_lock = _signed_command(self.key, 1, "lock", device_id=self.device_id)
        wrong_device = _signed_command(self.key, 2, "lock", device_id=self.device_id + 1)
        expired = _signed_command(
            self.key, 3, "lock", device_id=self.device_id,
            created=datetime.now(timezone.utc) - timedelta(minutes=5),
            ttl=timedelta(minutes=1),
        )

        with patch.object(console, "lock_workstation", side_effect=AssertionError("Must not lock")) as lock_mock:
            self.assertEqual(ctrl.process({**valid_lock, "signature": "0" * 64}).reason, "invalid_signature")
            self.assertEqual(ctrl.process(wrong_device).reason, "wrong_device")
            self.assertEqual(ctrl.process(expired).reason, "expired")
            for index, bad_minutes in enumerate((0, 241, True, "15", None)):
                bad_cmd = _signed_command(
                    self.key, 20 + index, "add_time",
                    device_id=self.device_id,
                    payload={} if bad_minutes is None else {"minutes": bad_minutes},
                )
                res = ctrl.process(bad_cmd)
                self.assertEqual(res.reason, "rejected")
                self.assertFalse(res.message()["retryable"])
            lock_mock.assert_not_called()

        self.assertFalse(console.emergency_status["locked"])
        self.assertEqual(console.counter.quota_seconds, 180)
        self.assertEqual(console.time_status["state"], "active")

    def test_lock_unlock_and_policy_conflicts_including_stale_lock_replay(self):
        ctrl = self._controller()
        lock_cmd = _signed_command(self.key, 1, "lock", device_id=self.device_id)
        with patch.object(console, "is_session_locked", return_value=False), \
             patch.object(console, "lock_workstation", return_value=False) as lock_mock:
            res = ctrl.process(lock_cmd)
            self.assertIsNone(res.reason)
            self.assertEqual(lock_mock.call_count, 1)

        self.assertTrue(console.emergency_status["locked"])
        self.assertEqual(console.time_status, {"state": "blocked", "blocked_reason": "emergency_lock"})

        # Quota must not be consumed while emergency locked.
        used_before = console.counter.used_seconds
        with patch.object(console, "lock_workstation", return_value=False):
            self._tick()
        self.assertEqual(console.counter.used_seconds, used_before)

        # Unlock when outside schedule -> clears emergency_lock, preserves outside_schedule block.
        with console.state_lock:
            console.weekly_schedule = WeeklySchedule([[False] * 48 for _ in range(7)])
        unlock_cmd = _signed_command(self.key, 2, "unlock", device_id=self.device_id)
        self.assertIsNone(ctrl.process(unlock_cmd).reason)
        self.assertFalse(console.emergency_status["locked"])
        self.assertEqual(console.time_status, {"state": "blocked", "blocked_reason": "outside_schedule"})

        # Out-of-order stale retry of command_id=1 (lock) must replay ACK without re-locking!
        with patch.object(console, "lock_workstation", side_effect=AssertionError("Must not re-lock")):
            replay = ctrl.process(lock_cmd)
        self.assertIsNone(replay.reason)
        self.assertFalse(console.emergency_status["locked"])

        # Unlock when quota is exhausted -> stays blocked by quota_exhausted.
        with console.state_lock:
            console.weekly_schedule = WeeklySchedule([[True] * 48 for _ in range(7)])
            console.counter.update(180, active=True)
            console.grace_period.update(True, 100.0)
            console.grace_period.update(True, 200.0)
        lock2 = _signed_command(self.key, 3, "lock", device_id=self.device_id)
        with patch.object(console, "is_session_locked", return_value=False), \
             patch.object(console, "lock_workstation", return_value=False):
            self.assertIsNone(ctrl.process(lock2).reason)
        unlock2 = _signed_command(self.key, 4, "unlock", device_id=self.device_id)
        self.assertIsNone(ctrl.process(unlock2).reason)
        self.assertFalse(console.emergency_status["locked"])
        self.assertEqual(console.time_status, {"state": "blocked", "blocked_reason": "quota_exhausted"})

    def test_add_time_preserves_used_seconds_unblocks_after_grace_and_respects_locks(self):
        ctrl = self._controller()
        # Simulate quota=180 + 60s grace overrun -> used_seconds=240.0, blocked by quota_exhausted.
        with console.state_lock:
            console.counter.update(240.0, active=True)
            console.grace_period.update(True, 100.0)
            console.grace_period.update(True, 200.0)
            console.time_status.update(state="blocked", blocked_reason="quota_exhausted")

        add_cmd = _signed_command(self.key, 10, "add_time", device_id=self.device_id, payload={"minutes": 15})
        self.assertIsNone(ctrl.process(add_cmd).reason)
        self.assertEqual(console.counter.used_seconds, 240.0)
        self.assertEqual(console.counter.remaining_seconds, 900.0)
        self.assertEqual(console.grace_period.state, "active")
        self.assertEqual(console.time_status, {"state": "active", "blocked_reason": None})

        # add_time while emergency_locked adds quota but does NOT unlock emergency_lock.
        with patch.object(console, "is_session_locked", return_value=False), \
             patch.object(console, "lock_workstation", return_value=False):
            self.assertIsNone(ctrl.process(_signed_command(self.key, 11, "lock", device_id=self.device_id)).reason)
        self.assertIsNone(
            ctrl.process(_signed_command(self.key, 12, "add_time", device_id=self.device_id, payload={"minutes": 15})).reason
        )
        self.assertEqual(console.counter.remaining_seconds, 1800.0)
        self.assertEqual(console.counter.used_seconds, 240.0)
        self.assertEqual(console.time_status, {"state": "blocked", "blocked_reason": "emergency_lock"})

        # Unlock restores active state with full remaining bonus; outside_schedule still overrides add_time.
        self.assertIsNone(ctrl.process(_signed_command(self.key, 13, "unlock", device_id=self.device_id)).reason)
        self.assertEqual(console.time_status, {"state": "active", "blocked_reason": None})

        with console.state_lock:
            console.weekly_schedule = WeeklySchedule([[False] * 48 for _ in range(7)])
        self.assertIsNone(
            ctrl.process(_signed_command(self.key, 14, "add_time", device_id=self.device_id, payload={"minutes": 15})).reason
        )
        self.assertEqual(console.counter.remaining_seconds, 2700.0)
        self.assertEqual(console.time_status, {"state": "blocked", "blocked_reason": "outside_schedule"})

    def test_duplicate_add_time_across_threads_and_restart_persistence(self):
        ctrl = self._controller()
        with console.state_lock:
            console.counter.update(50.0, active=True)
            console.counter_store.save(
                console.counter.current_day,
                50.0,
                base_quota_seconds=float(console.counter.quota_for_day(console.counter.current_day)),
            )

        add_cmd = _signed_command(self.key, 100, "add_time", device_id=self.device_id, payload={"minutes": 15})
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: ctrl.process(add_cmd), range(8)))
        self.assertTrue(all(res.reason is None for res in results))
        self.assertEqual(console.counter.used_seconds, 50.0)
        self.assertEqual(console.counter.quota_seconds, 1080)

        # Also apply lock before restarting.
        with patch.object(console, "is_session_locked", return_value=False), \
             patch.object(console, "lock_workstation", return_value=False):
            self.assertIsNone(ctrl.process(_signed_command(self.key, 101, "lock", device_id=self.device_id)).reason)

        # Restart Agent (fresh initialize_state) and reapply the demo quota update policy rule.
        console.initialize_state(self.folder)
        self.assertTrue(console.emergency_status["locked"])
        self.assertEqual(console.time_status, {"state": "blocked", "blocked_reason": "emergency_lock"})
        self.assertEqual(console.counter.used_seconds, 50.0)
        # Demo policy base is 70s; saved emergency bonus 900s -> 970s without losing bonus!
        self.assertEqual(console.counter.bonus_seconds, 900.0)
        self.assertEqual(console.counter.quota_seconds, 970)

        # Retrying the already-committed add_time after restart must NOT double-credit.
        restarted_ctrl = self._controller()
        self.assertIsNone(restarted_ctrl.process(add_cmd).reason)
        self.assertEqual(console.counter.bonus_seconds, 900.0)
        self.assertEqual(console.counter.used_seconds, 50.0)

    def test_add_time_persists_across_restart_even_before_first_counter_save(self):
        ctrl = self._controller()
        self.assertIsNone(console.counter_store.load())
        console.counter.update(42.0, active=True)
        add_cmd = _signed_command(self.key, 200, "add_time", device_id=self.device_id, payload={"minutes": 15})
        self.assertIsNone(ctrl.process(add_cmd).reason)
        self.assertEqual(console.counter.quota_seconds, 1080)

        # Restart before run_counter ever wrote counter_state.
        console.initialize_state(self.folder)
        self.assertEqual(console.counter.used_seconds, 42.0)
        self.assertEqual(console.counter.bonus_seconds, 900.0)
        self.assertEqual(console.counter.quota_seconds, 970)

    def test_today_bonus_survives_old_counter_row_and_stale_usage_save(self):
        from datetime import timedelta
        store = console.counter_store
        today = console.counter.current_day
        store.save(today - timedelta(days=1), 120.0)
        ctrl = self._controller()
        console.counter.update(42.0, active=True)
        cmd = _signed_command(self.key, 250, "add_time", payload={"minutes": 15})
        self.assertIsNone(ctrl.process(cmd).reason)
        # An older tick snapshot may be written after the command transaction.
        store.save(today, 40.0)
        self.assertEqual(store.load()[1], 42.0)
        # A prior-day counter row must not hide today's separately saved bonus.
        store.save(today - timedelta(days=1), 120.0)
        console.initialize_state(self.folder)
        self.assertEqual(console.counter.bonus_seconds, 900.0)

    def test_os_lock_failure_defers_ack_and_recovers_on_tick_and_restart(self):
        ctrl = self._controller()
        lock_cmd = _signed_command(self.key, 300, "lock", device_id=self.device_id)

        with patch.object(console, "is_session_locked", return_value=False), \
             patch.object(console, "lock_workstation", side_effect=OSError("desktop unavailable")):
            res = ctrl.process(lock_cmd)
        self.assertEqual(res.reason, "temporary_failure")
        self.assertTrue(res.message()["retryable"])
        self.assertTrue(console.emergency_status["locked"])
        self.assertTrue(console.emergency_status["pending_os_lock"])
        self.assertEqual(console.time_status, {"state": "blocked", "blocked_reason": "emergency_lock"})

        # Simulate restart while pending_os_lock is still True.
        console.initialize_state(self.folder)
        self.assertTrue(console.emergency_status["locked"])
        self.assertTrue(console.emergency_status["pending_os_lock"])

        # run_counter tick enforces Windows lock and clears pending_os_lock.
        with patch.object(console, "lock_workstation", return_value=True) as lock_mock:
            self._tick()
            lock_mock.assert_called_once()
        self.assertFalse(console.emergency_status["pending_os_lock"])
        self.assertFalse(console.counter_store.load_emergency_state()["pending_os_lock"])

        # Server retry now receives ACK without calling lock_workstation again.
        restarted_ctrl = self._controller()
        with patch.object(console, "lock_workstation", side_effect=AssertionError("Already enforced")):
            ack = restarted_ctrl.process(lock_cmd)
        self.assertIsNone(ack.reason)

    def test_tray_mode_never_calls_os_lock_and_sets_ipc_lock_requested(self):
        with patch.object(console, "USE_TRAY_ACTIVITY", True), \
             patch.object(console, "lock_workstation", side_effect=AssertionError("Session 0 cannot lock")):
            ctrl = self._controller()
            lock_cmd = _signed_command(self.key, 400, "lock", device_id=self.device_id)
            with patch.object(console.stop_event, "wait", return_value=True), patch.object(console, "verified_session", None):
                self.assertEqual(ctrl.process(lock_cmd).reason, "temporary_failure")
            self.assertTrue(console.emergency_status["pending_os_lock"])
            self.assertTrue(console.update_tray_activity({"idle_seconds": 0.0, "is_locked": False, "icon_ready": True}))
            status = console.build_status_data(activity_accepted=True)
            self.assertTrue(status["lock_requested"])
            self.assertEqual(status["blocked_reason"], "emergency_lock")

            with patch.object(console, "verified_session", 7), patch.object(console, "is_session_locked", return_value=True) as check:
                self.assertIsNone(ctrl.process(lock_cmd).reason)
                check.assert_called_once_with(7)
            self.assertFalse(console.emergency_status["pending_os_lock"])
            unlock_cmd = _signed_command(self.key, 401, "unlock", device_id=self.device_id)
            self.assertIsNone(ctrl.process(unlock_cmd).reason)
            status_after = console.build_status_data(activity_accepted=True)
            self.assertFalse(status_after["lock_requested"])
            self.assertIsNone(status_after["blocked_reason"])


if __name__ == "__main__":
    unittest.main()
