"""Isolated Agent with real AF_PIPE + SQLite. No installed tasks, real policy or desktop lock."""
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch, Mock
from uuid import uuid4

from agent.ogk_agent.service import console as c
from agent.ogk_agent.tray import activity as t
from agent.ogk_agent.time_tracking.tray_readiness import TrayWatchdog


class Recovery(unittest.TestCase):
    def test_watchdog_has_a_hard_stop(self):
        for peer, windows in (("running",2), ("exited",1), ("unknown",2)):
            w = TrayWatchdog()
            report = {"icon_ready":True}
            self.assertEqual(w.decide(7, report, peer), "recover")
            self.assertEqual(w.decide(7 + windows*w.window + .1, report, peer), "stop")
            self.assertTrue(w.fresh(17))
            self.assertEqual(w.decide(20, {"icon_ready":False}, peer), "stop")

    def test_midnight_locked_and_stale(self):
        origin = datetime(2026,12,23,23,59,52)
        clock = Mock()
        clock.monotonic.return_value = 100
        clock.time.return_value = origin.timestamp()
        dt = Mock()
        dt.now.return_value = origin
        stop = Mock()
        def wait(seconds):
            now = clock.monotonic.return_value + seconds
            if now > 114:
                return True
            clock.monotonic.return_value = now
            dt.now.return_value = origin + timedelta(seconds=now-100)
            clock.time.return_value = dt.now.return_value.timestamp()
            if now == 108:
                c.submit_policy(c.get_updated_demo_policy())
            if now >= 110:
                c.update_tray_activity(dict(icon_ready=True,is_locked=now<113,idle_seconds=0))
            return False
        stop.wait.side_effect = wait
        with tempfile.TemporaryDirectory() as tmp, patch.object(c, "time", clock), patch.object(c, "datetime", dt), \
             patch.object(c, "USE_TRAY_ACTIVITY",True), patch.object(c,"stop_event",stop), \
             patch.object(c,"app_controller",None), patch.object(c,"request_stop") as shutdown:
            c.initialize_state(Path(tmp))
            c.counter.used_seconds=45
            c.counter.set_bonus_seconds(origin.date(),900)
            c.update_tray_activity(dict(icon_ready=True,is_locked=True,idle_seconds=0))
            c.run_counter(TrayWatchdog())
            shutdown.assert_not_called()
            self.assertEqual(c.counter.current_day, (origin+timedelta(days=1)).date())
            self.assertEqual(c.counter.used_seconds, 2)
            self.assertEqual(c.counter.bonus_seconds, 0)
            self.assertEqual(c.counter.quota_seconds,600)
            self.assertEqual(c.active_policy["version"],2)

    def test_real_pipe_delays_and_absence(self):
        pipe = r"\\.\pipe\ogk-soak-" + uuid4().hex
        stop = threading.Event()
        icon = threading.Event()
        icon.set()
        poller = t.AgentPoller(icon)
        start = time.monotonic()
        errors = []
        transitions = []
        phase = [0]
        locked = [True]
        def sample():
            elapsed = time.monotonic()-start
            if phase[0] == 0 and elapsed > 3:
                phase[0] = 1
                time.sleep(8.19)
            return locked[0]

        def dispatch():
            try:
                c.run_agent(use_tray_activity=True, data_dir=Path(tmp))
            except BaseException as exc:
                errors.append(exc)
                stop.set()

        with tempfile.TemporaryDirectory() as tmp, patch.object(c,"PIPE_NAME",pipe), \
             patch.object(t,"PIPE_NAME",pipe), patch.object(c,"stop_event",stop), \
             patch.object(t,"is_session_locked",side_effect=sample), \
             patch.object(t,"get_idle_seconds",return_value=0), patch.object(t,"lock_workstation") as lock:
            thread = threading.Thread(target=dispatch, daemon=True)
            thread.start()
            poller.start()
            try:
                while time.monotonic()-start < 65:
                    elapsed = time.monotonic()-start
                    # A full blackout longer than the old 6 + 1.5 second shutdown window.
                    if 14 <= elapsed < 22.19:
                        icon.clear()
                    else:
                        icon.set()
                    if 21 < elapsed < 21.5 and c.active_policy["version"] == 1 and c.pending_policy is None:
                        c.submit_policy(c.get_updated_demo_policy())
                    if elapsed > 23:
                        locked[0] = int(elapsed/3) % 2 == 0
                    response, error = poller.latest()
                    if response and not error:
                        current = response["data"]["is_locked"]
                        if not transitions or transitions[-1] != current:
                            transitions.append(current)
                    self.assertFalse(stop.is_set(), errors)
                    time.sleep(.1)
                self.assertEqual(c.active_policy["version"],2)
                self.assertGreaterEqual(len(transitions),10)
                self.assertTrue(thread.is_alive())
                print("continuous_seconds=%.2f transitions=%d" % (time.monotonic()-start,len(transitions)-1))
                poller.stop()
                self.assertTrue(stop.wait(16), "watchdog failed to stop on permanent loss")
                lock.assert_not_called()
            finally:
                poller.stop()
                c.request_stop()
                thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])

    def test_stalled_ipc_client_does_not_block_tray_activity(self):
        from agent.ogk_agent.ipc.client import connect_pipe
        pipe = r"\\.\pipe\ogk-ipc-hol-" + uuid4().hex
        stop = threading.Event()
        icon = threading.Event()
        icon.set()
        poller = t.AgentPoller(icon)
        errors = []
        stalled_clients = []

        def dispatch():
            try:
                c.run_agent(use_tray_activity=True, data_dir=Path(tmp))
            except BaseException as exc:
                errors.append(exc)
                stop.set()

        with tempfile.TemporaryDirectory() as tmp, patch.object(c, "PIPE_NAME", pipe), \
             patch.object(t, "PIPE_NAME", pipe), patch.object(c, "stop_event", stop), \
             patch.object(t, "is_session_locked", return_value=False), \
             patch.object(t, "get_idle_seconds", return_value=0.0), \
             patch.object(t, "lock_workstation") as lock:
            thread = threading.Thread(target=dispatch, daemon=True)
            thread.start()
            poller.start()
            try:
                # Wait until the Agent pipe is up and responding.
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    resp, err = poller.latest()
                    if resp and not err:
                        break
                    time.sleep(0.05)
                self.assertIsNone(poller.latest()[1])

                # Open 2 silent stalled clients that never send bytes.
                for _ in range(2):
                    stalled_clients.append(connect_pipe(pipe))

                # Poller must keep getting fresh responses while stalled clients sit open.
                ok_count = 0
                for _ in range(8):
                    time.sleep(0.25)
                    resp, err = poller.latest()
                    self.assertFalse(stop.is_set(), errors)
                    if resp and not err and resp.get("ok"):
                        ok_count += 1
                self.assertGreaterEqual(ok_count, 5)
                lock.assert_not_called()
            finally:
                for conn in stalled_clients:
                    conn.close()
                poller.stop()
                c.request_stop()
                thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])

    def test_lock_dispatch_non_blocking_and_skips_when_already_locked(self):
        ready = threading.Event()
        ready.set()
        poller = t.AgentPoller(ready)
        lock_started = threading.Event()
        release_lock = threading.Event()
        locked_flag = [True]
        lock_calls = []

        def fake_send(cmd_type, icon_ready=False, **kwargs):
            return {
                "ok": True,
                "data": {"lock_requested": True, "is_locked": locked_flag[0], "app_budgets": []},
            }, None

        def blocking_handle(response):
            lock_calls.append(response)
            lock_started.set()
            release_lock.wait(5)

        with patch.object(t, "send_command", side_effect=fake_send), \
             patch.object(t, "handle_lock_request", side_effect=blocking_handle):
            poller.start()
            try:
                # While already locked, handle_lock_request must NOT be called.
                time.sleep(0.4)
                self.assertEqual(len(lock_calls), 0)

                # Once unlocked, lock dispatch runs off-thread without stalling poller.latest().
                locked_flag[0] = False
                self.assertTrue(lock_started.wait(3))
                for _ in range(6):
                    time.sleep(0.2)
                    resp, err = poller.latest()
                    self.assertIsNone(err)
                    self.assertTrue(resp["ok"])
                self.assertEqual(len(lock_calls), 1)
            finally:
                release_lock.set()
                poller.stop()

    def test_ws_down_heartbeat_fallback_and_connected_60s(self):
        from types import SimpleNamespace
        for ws_state, expected_wait in (("connected", 57.0), ("disconnected", 27.0)):
            with self.subTest(ws_state=ws_state):
                clock = SimpleNamespace(now=100.0)
                waits = []

                class Stop:
                    def is_set(self):
                        return len(waits) >= 1

                    def wait(self, seconds):
                        waits.append(seconds)
                        clock.now += seconds
                        return True

                def req(*args, **kwargs):
                    clock.now += 3.0
                    return {"latest_policy_version": 1, "needs_policy_update": False}

                with patch.object(c, "time", SimpleNamespace(monotonic=lambda: clock.now)), \
                     patch.object(c, "stop_event", Stop()), \
                     patch.object(c, "network_status", {"websocket": ws_state, "heartbeat": "not_started"}), \
                     patch.object(c, "build_heartbeat_payload", return_value={"policy_version": 1}), \
                     patch.object(c, "logging", Mock()):
                    c.run_heartbeat(SimpleNamespace(request=req))
                self.assertEqual(waits, [expected_wait])
