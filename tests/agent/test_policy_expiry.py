import hashlib
import hmac
import json
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch
from urllib.error import URLError

from agent.ogk_agent.dns.runtime import DnsRuntime, DnsSettings
from agent.ogk_agent.network.device_client import DeviceClient
from agent.ogk_agent.policy.expiry import PolicyConfirmation, PolicyExpiry, VALIDITY_SECONDS
from agent.ogk_agent.service import console


class PolicyExpiryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.key = b"expiry-test-key"
        self.wall = 1_800_000_000.0
        self.monotonic = 100.0
        for name, value in (("stop_event", Event()), ("USE_TRAY_ACTIVITY", False),
                            ("dns_runtime", None), ("app_controller", None)):
            self.enterContext(patch.object(console, name, value))
        self.enterContext(patch.object(console.time, "time", side_effect=lambda: self.wall))
        self.enterContext(patch.object(console.time, "monotonic", side_effect=lambda: self.monotonic))
        self.device = DeviceClient(self.folder / "pairing", {
            "origin": "https://parent.example", "child_id": 5, "device_id": 2,
            "access_token": "test", "refresh_token": "test",
        }, self.key)
        self.wire = self.signed_policy()
        self.restart()

    def signed_policy(self, version=1, minutes=10):
        content = {"daily_quota_minutes": {"weekday": minutes, "weekend": minutes},
                   "grace_period_sec": 0, "schedule": [[1] * 48 for _ in range(7)]}
        canonical = json.dumps(content, sort_keys=True, separators=(",", ":"))
        signature = hmac.new(self.key, f"{version}:{canonical}".encode(), hashlib.sha256).hexdigest()
        return {"policy_id": "p5", "child_id": 5, "version": version, "content": content, "signature": signature}

    def restart(self):
        console.initialize_state(self.folder, self.device)

    def status(self):
        return console.build_status_data()

    def tick(self):
        def wait(_seconds):
            self.advance(1)
            return False

        with patch.object(console.stop_event, "wait") as loop, \
             patch.object(console, "get_idle_seconds", return_value=0.0), \
             patch.object(console, "is_session_locked", return_value=False), \
             patch.object(console, "lock_workstation", return_value=False) as lock:
            loop.side_effect = lambda seconds: True if loop.call_count > 1 else wait(seconds)
            console.run_counter()
            return lock.call_count

    def advance(self, seconds):
        self.wall += seconds
        self.monotonic += seconds

    def test_t10_offline_ten_minutes_preserves_quota_policy_and_events_after_restart(self):
        wire = self.signed_policy(minutes=20)
        self.sync(wire)
        self.tick()
        before = console.counter.used_seconds
        offline_ticks = 600

        def wait(_seconds):
            nonlocal offline_ticks
            if not offline_ticks:
                return True
            offline_ticks -= 1
            self.advance(1)
            return False

        with patch.object(self.device, "request", side_effect=URLError("offline")), \
             patch.object(console.stop_event, "wait", side_effect=wait), \
             patch.object(console, "get_idle_seconds", return_value=0.0), \
             patch.object(console, "is_session_locked", return_value=False), \
             patch.object(console, "lock_workstation", side_effect=AssertionError("Offline quota must still be available")):
            with self.assertRaises(URLError):
                console.sync_policy_once(self.device)
            console.run_counter()
            self.restart()
            self.assertEqual(self.status()["policy_expiry"]["state"], "valid")

        self.assertEqual(console.counter.used_seconds, before + 600)
        self.assertEqual(console.counter_store.load_policy(), wire)
        events = console.event_queue.read_pending()
        self.assertEqual([(r.event["type"], r.event["subject"]) for r in events],
                         [("quota_warning", "remaining_minutes:10")])

    def sync(self, wire=None, commands=None):
        wire = self.wire if wire is None else wire
        heartbeat = {"latest_policy_version": wire["version"],
                     "needs_policy_update": wire["version"] > console.build_heartbeat_payload()["policy_version"],
                     "pending_commands": [{"command_id": 1}]}
        with patch.object(self.device, "request", side_effect=[heartbeat, wire]) as request:
            console.sync_policy_once(self.device, commands)
            self.assertEqual(request.call_args.args, ("/devices/policy",))

    def test_enrolled_without_confirmation_and_legacy_cache_are_restricted(self):
        self.assertEqual(self.status()["blocked_reason"], "policy_unconfirmed")
        console.counter_store.save_policy(self.wire)
        self.restart()
        self.assertEqual(self.status()["policy_source"], "server")
        self.assertEqual(self.status()["policy_expiry"]["state"], "unconfirmed")
        self.assertEqual(self.tick(), 1)
        self.assertEqual(console.counter.used_seconds, 0)

    def test_confirmation_restart_and_exact_boundary(self):
        self.sync()
        self.assertEqual(self.status()["policy_expiry"]["state"], "unconfirmed")
        self.tick()
        confirmation = self.status()["policy_expiry"]["confirmed_at_unix"]
        self.assertEqual(self.status()["policy_expiry"]["state"], "valid")
        self.advance(VALIDITY_SECONDS - 2)
        self.restart()
        self.assertEqual(self.status()["policy_expiry"]["confirmed_at_unix"], confirmation)
        self.assertEqual(self.status()["policy_expiry"]["state"], "valid")
        self.advance(1)
        self.assertEqual(self.status()["blocked_reason"], "policy_expired")
        used = console.counter.used_seconds
        self.assertEqual(self.tick(), 1)
        self.assertEqual(console.counter.used_seconds, used)

    def test_ipc_requests_lock_in_tray_mode_while_policy_unconfirmed(self):
        with patch.object(console, "USE_TRAY_ACTIVITY", True):
            self.assertTrue(console.update_tray_activity({"idle_seconds": 0.0, "is_locked": False, "icon_ready": True}))
            self.assertTrue(console.build_status_data(activity_accepted=True)["lock_requested"])
            self.assertEqual(console.build_status_data(activity_accepted=True)["blocked_reason"], "policy_unconfirmed")

    def test_rollback_persists_and_only_verified_reconnect_renews(self):
        self.sync()
        self.tick()
        self.advance(20)
        self.tick()
        remaining = self.status()["remaining_seconds"]
        self.wall -= 3 * 3600
        with self.assertLogs(level="WARNING") as audit:
            self.tick()
        self.assertIn("policy_clock_rollback", " ".join(audit.output))
        self.assertLessEqual(self.status()["remaining_seconds"], remaining)
        print("T13 rollback -10800s", remaining, self.status()["remaining_seconds"], audit.output)
        self.wall += 3 * 3600 - 10
        self.assertEqual(self.status()["blocked_reason"], "policy_clock_rollback")
        self.wall += 20
        self.restart()
        self.assertEqual(self.status()["blocked_reason"], "policy_clock_rollback")
        commands = Mock()
        with self.assertRaisesRegex(ValueError, "signature"):
            self.sync({**self.wire, "signature": "0" * 64}, commands)
        commands.report_heartbeat.assert_called_once_with(self.device, [{"command_id": 1}])
        self.assertEqual(self.status()["blocked_reason"], "policy_clock_rollback")
        with self.assertRaisesRegex(ValueError, "version increment"):
            self.sync(self.signed_policy(minutes=1))
        self.sync()
        self.assertIsNone(self.status()["blocked_reason"])
        self.assertEqual(self.status()["policy_expiry"]["confirmed_at_unix"], self.wall)
        self.restart()
        self.assertEqual(self.status()["policy_expiry"]["state"], "valid")

    def test_restart_detects_clock_set_back_while_stopped(self):
        self.sync()
        self.tick()
        self.advance(100)
        self.tick()
        self.wall -= 60
        self.restart()
        self.assertEqual(self.status()["policy_expiry"]["state"], "clock_rollback")

    def test_monotonic_time_counts_with_frozen_wall_clock(self):
        tracker = PolicyExpiry(PolicyConfirmation(self.wall, self.wall), wall=self.wall, monotonic=100)
        self.assertEqual(tracker.observe(wall=self.wall, monotonic=100 + VALIDITY_SECONDS), "policy_expired")

    def test_expiry_preserves_only_essential_and_server_dns_exceptions(self):
        runtime = DnsRuntime(DnsSettings(), recovery_hostname=self.device.server_hostname)
        whitelist = {"whitelist": [{"domain": "play.example", "rule_id": "w", "set_by": "parent"}]}
        runtime.set_policy(whitelist, 1, restriction="policy_expired")
        for name in ("school.edu.vn", "parent.example."):
            self.assertEqual(runtime._decide(name)[0], "allow")
        for name in ("play.example", "sub.parent.example", "unknown.example"):
            self.assertEqual(runtime._decide(name), ("block", "policy_expired"))
        runtime.set_policy(whitelist, 1)
        self.assertEqual(runtime._decide("play.example")[0], "allow")
