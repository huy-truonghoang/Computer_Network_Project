"""Các kịch bản nghiệp vụ bắt buộc, thời gian được tăng tốc, không khóa desktop."""

from datetime import date, datetime
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from agent.ogk_agent.ipc.security import get_process_user_sid
from agent.ogk_agent.service.config import PROJECT_ROOT, load_service_config
from agent.ogk_agent.time_tracking.counter import TimeCounter
from agent.ogk_agent.time_tracking.grace import GracePeriod
from agent.ogk_agent.time_tracking.schedule import WeeklySchedule
from agent.ogk_agent.time_tracking.warnings import WarningTracker


class TimeRulesTests(unittest.TestCase):
    def test_three_minute_quota_and_grace_deadline(self):
        counter = TimeCounter(180, 300, date(2026, 11, 27))
        counter.update(180, active=True)
        self.assertEqual(counter.remaining_seconds, 0)
        grace = GracePeriod(60)
        grace.update(counter.exhausted, 100)
        self.assertEqual(grace.state, "grace")
        grace.update(counter.exhausted, 159)
        self.assertEqual(grace.remaining_seconds, 1)
        grace.update(counter.exhausted, 160)
        self.assertEqual(grace.state, "blocked")

    def test_hour_trace_with_idle_lock_and_irregular_ticks(self):
        counter = TimeCounter(7200, 7200, date(2026, 12, 14))
        # Integer millisecond timeline. Five minutes idle, then two minutes locked.
        tick = 0
        for step in range(5000):
            end = min(3600000, tick + (920, 1100, 1017)[step % 3])
            inactive = 900000 <= end < 1200000 or 2400000 <= end < 2520000
            counter.update((end - tick) / 1000, active=not inactive)
            tick = end
            if tick == 3600000:
                break
        self.assertEqual(tick, 3600000)
        print(f"T13 simulated hour expected=3180 actual={counter.used_seconds:.3f}")
        self.assertAlmostEqual(counter.used_seconds, 3180, delta=30)

    def test_warning_thresholds_and_no_repeat(self):
        tracker = WarningTracker()
        for threshold, minutes in ((600, 10), (300, 5), (60, 1)):
            self.assertEqual(tracker.check(threshold + 1, threshold - 1), minutes)
            self.assertIsNone(tracker.check(threshold - 1, threshold - 2))

    def test_schedule_idle_and_lock_pause_usage(self):
        slots = [[True] * 48 for _ in range(7)]
        slots[4][24] = False
        schedule = WeeklySchedule(slots)
        self.assertFalse(schedule.is_allowed(datetime(2026, 11, 27, 12, 0)))
        self.assertTrue(schedule.is_allowed(datetime(2026, 11, 27, 12, 30)))
        counter = TimeCounter(180, 300, date(2026, 11, 27))
        for allowed, idle, locked in ((False, False, False), (True, True, False), (True, False, True)):
            counter.update(5, active=allowed and not idle and not locked)
        self.assertEqual(counter.used_seconds, 0)

    def test_new_day_and_quota_update_preserve_correct_usage(self):
        counter = TimeCounter(180, 300, date(2026, 11, 27))
        counter.update(120, active=True)
        counter.set_quota(600, 600)
        self.assertEqual(counter.remaining_seconds, 480)
        self.assertTrue(counter.advance_day(date(2026, 11, 28)))
        self.assertEqual(counter.used_seconds, 0)
        self.assertFalse(counter.advance_day(date(2026, 11, 27)))


class ServiceConfigTests(unittest.TestCase):
    def test_valid_config_and_rejected_invalid_fields(self):
        with tempfile.TemporaryDirectory(prefix=".ogk-config-", dir=PROJECT_ROOT) as folder:
            self.assertTrue(Path(folder).resolve().is_relative_to(PROJECT_ROOT.resolve()))
            path = Path(folder) / "config.json"
            base = {"allowed_user_sid": get_process_user_sid()}
            path.write_text(json.dumps(base), encoding="utf-8")
            config = load_service_config(path)
            self.assertIsNone(config["heartbeat_url"])
            from agent.ogk_agent.service.storage_location import program_data_dir
            self.assertEqual(config["data_dir"], program_data_dir())
            for key, value in (("allowed_session_id", True), ("allowed_session_id", 0),
                               ("data_dir", ""), ("heartbeat_url", "file:///secret"),
                               ("policy_url", 3), ("api_access_token", 7)):
                with self.subTest(key=key, value=value):
                    path.write_text(json.dumps({**base, key: value}), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_service_config(path)

    def test_recovery_configuration_and_readback(self):
        from agent.ogk_agent.service import windows_service as service
        scm = service.win32service
        actions = ((scm.SC_ACTION_RESTART, 60000), (scm.SC_ACTION_RESTART, 60000), (scm.SC_ACTION_NONE, 0))
        policy = {"ResetPeriod": 86400, "Actions": actions, "RebootMsg": "", "Command": ""}
        with (patch.object(scm, "OpenSCManager"), patch.object(scm, "OpenService", return_value=42),
              patch.object(scm, "ChangeServiceConfig2") as change, patch.object(scm, "CloseServiceHandle"),
              patch.object(scm, "QueryServiceConfig2", side_effect=[policy, True, policy, False])):
            service.configure_recovery()
            change.assert_any_call(42, scm.SERVICE_CONFIG_FAILURE_ACTIONS, policy)
            change.assert_any_call(42, scm.SERVICE_CONFIG_FAILURE_ACTIONS_FLAG, True)
            with self.assertRaises(RuntimeError):
                service.configure_recovery()

    def test_service_start_and_stop_callbacks_without_scm(self):
        from agent.ogk_agent.service import windows_service as service
        with tempfile.TemporaryDirectory(prefix=".ogk-service-", dir=PROJECT_ROOT) as folder:
            fake_console = SimpleNamespace(run_agent=Mock(), request_stop=Mock())
            config = {"data_dir": Path(folder), "allowed_user_sid": get_process_user_sid(),
                      "allowed_session_id": None, "heartbeat_url": None, "policy_url": None}
            instance = service.OpenGuardAgentService.__new__(service.OpenGuardAgentService)
            instance._service_stopping = service.threading.Event()
            instance.ReportServiceStatus = Mock()
            with (patch.object(service, "console", fake_console),
                  patch.object(service, "validate_managed_config") as check_config,
                  patch.object(service, "validate_cache_tree") as check_cache,
                  patch.object(service, "load_service_config", return_value=config)):
                instance.SvcDoRun()
                check_config.assert_called_once()
                check_cache.assert_called_once_with(Path(folder))
                fake_console.run_agent.assert_called_once_with(
                    use_tray_activity=True, secure_pipe=True,
                    allowed_user_sid=config["allowed_user_sid"],
                    allowed_session_id=None, data_dir=Path(folder), dns_config=None, check_profile_erasure=False,
                )
                instance.SvcStop()
                self.assertTrue(instance._service_stopping.is_set())
                fake_console.request_stop.assert_called_once()
            instance.ReportServiceStatus.assert_called_once_with(service.win32service.SERVICE_STOP_PENDING, waitHint=15000)


class HeartbeatTests(unittest.TestCase):
    def test_heartbeat_status_and_units(self):
        from agent.ogk_agent.service import console
        with tempfile.TemporaryDirectory(prefix=".ogk-heartbeat-", dir=PROJECT_ROOT) as folder:
            console.initialize_state(Path(folder))
            console.counter.update(17.9, active=True)
            for time_state, idle, locked, status in (
                ("active", False, False, "online"),
                ("active", True, False, "idle"),
                ("active", True, True, "locked"),
                ("blocked", False, False, "locked"),
            ):
                with self.subTest(time_state=time_state, idle=idle, locked=locked):
                    console.time_status["state"] = time_state
                    console.activity_status.update(is_idle=idle, is_locked=locked)
                    self.assertEqual(console.build_heartbeat_payload(), {
                        "status": status, "quota_used_sec": 17, "policy_version": 0,
                    })

    def test_sixty_second_cadence_including_network_failure(self):
        from agent.ogk_agent.service import console
        for fail_first in (False, True):
            with self.subTest(fail_first=fail_first):
                clock = SimpleNamespace(now=100.0)
                sends = []
                waits = []

                class Stop:
                    def is_set(self):
                        return False

                    def wait(self, seconds):
                        waits.append(seconds)
                        clock.now += seconds
                        return len(waits) == 2

                def request(**kwargs):
                    sends.append(clock.now)
                    clock.now += 3
                    if fail_first and len(sends) == 1:
                        raise OSError("simulated offline")
                    return {"latest_policy_version": 1, "needs_policy_update": True}

                with patch.object(console, "time", SimpleNamespace(monotonic=lambda: clock.now)), \
                     patch.object(console, "stop_event", Stop()), \
                     patch.object(console, "build_heartbeat_payload", return_value={"policy_version": 0}), \
                     patch.object(console, "latest_policy_version", return_value=1), \
                     patch.object(console, "logging", Mock()):
                    console.run_heartbeat(SimpleNamespace(request=lambda *a, **kw: request(**kw)))
                self.assertEqual(sends, [100.0, 160.0])
                self.assertEqual(waits, [57.0, 57.0])

    def test_stop_after_post_does_not_start_policy_get(self):
        from agent.ogk_agent.service import console
        import threading
        stop = threading.Event()

        def request(*args, **kwargs):
            stop.set()
            return {"latest_policy_version": 2, "needs_policy_update": True}

        device = SimpleNamespace(request=Mock(side_effect=request))
        with patch.object(console, "stop_event", stop), \
             patch.object(console, "build_heartbeat_payload", return_value={"policy_version": 1}):
            console.run_heartbeat(device)
        device.request.assert_called_once_with(
            "/devices/heartbeat", method="POST", payload={"policy_version": 1}
        )

    def test_reinitialization_restores_usage_from_sqlite(self):
        from agent.ogk_agent.service import console
        with tempfile.TemporaryDirectory(prefix=".ogk-restore-", dir=PROJECT_ROOT) as folder:
            console.initialize_state(Path(folder))
            console.counter.update(17, active=True)
            console.counter_store.save(console.counter.current_day, 17)
            console.initialize_state(Path(folder))
            self.assertEqual(console.counter.used_seconds, 17)


if __name__ == "__main__":
    unittest.main()
