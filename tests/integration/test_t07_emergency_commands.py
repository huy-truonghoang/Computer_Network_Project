"""End-to-end integration tests for T07 Module 4 Emergency Commands with T08 & IPC."""

from __future__ import annotations

from contextlib import ExitStack
import importlib
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from uuid import uuid4

from agent.ogk_agent.ipc.client import connect_pipe
from agent.ogk_agent.network import http_client
from agent.ogk_agent.network.device_client import DeviceClient
from agent.ogk_agent.service import console
from agent.ogk_agent.service.workstation import configure_locking
from agent.ogk_agent.time_tracking.schedule import WeeklySchedule
from datetime import datetime, timedelta, timezone
from test_t04_t05 import ORIGIN, server_app
from test_t07_ws_client import _EnrollmentFixture, _wait_until, live_t08_server

ROOT = Path(__file__).resolve().parents[2]


def _unique_pipe_name() -> str:
    return rf"\\.\pipe\ogk-t07-em-{uuid4().hex}"


def _ipc_get_status(pipe_name: str, *, is_locked: bool = False) -> dict:
    with connect_pipe(pipe_name) as conn:
        conn.send_bytes(json.dumps({
            "type": "get_status",
            "activity": {
                "idle_seconds": 0.0,
                "is_locked": is_locked,
                "icon_ready": True,
            },
        }).encode("utf-8"))
        if not conn.poll(3.0):
            raise TimeoutError("Agent IPC timed out")
        return json.loads(conn.recv_bytes(65536).decode("utf-8"))["data"]


class T07EmergencyCommandsLiveAgentTests(_EnrollmentFixture, unittest.TestCase):
    def setUp(self):
        configure_locking(False)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.folder = Path(self.stack.enter_context(
            tempfile.TemporaryDirectory(dir=ROOT, prefix=".ogk-t07-em-live-")
        ))
        self.agent_dir = self.folder / "agent"
        self.hmac_key = secrets.token_urlsafe(32)
        self.server, self.api, self.origin = self.stack.enter_context(
            live_t08_server(self.folder, self.hmac_key)
        )

    def _delivery(self, command_id: int):
        with self.server.SessionLocal() as db:
            row = db.get(importlib.import_module("models").DeviceCommandDelivery, command_id)
            return row.attempts, row.outcome, row.reason

    def test_real_agent_ws_lock_unlock_add_time_under_5s_and_restart_safe(self):
        metrics = self.stack.enter_context(self.assertLogs("uvicorn.error", level="INFO"))
        device, csrf = self._enroll_device()
        device.request("/devices/policy")  # Enrollment does not create the initial Policy row.
        # Allow all 7x48 slots and set an initial 3-minute weekday/weekend quota.
        r_pol = self.api.put(
            f"/children/{device.child_id}/policy",
            headers=csrf,
            json={"content": {
                "daily_quota_minutes": {"weekday": 3, "weekend": 3},
                "grace_period_sec": 0,
                "schedule": [[1] * 48 for _ in range(7)],
            }},
        )
        self.assertEqual(r_pol.status_code, 200)

        pipe_name = _unique_pipe_name()
        stop = threading.Event()
        errors: list[BaseException] = []
        with patch.dict(os.environ, {"OGK_POLICY_HMAC_SECRET": self.hmac_key}), \
             patch.object(console, "PIPE_NAME", pipe_name), \
             patch.object(console, "stop_event", stop), \
             patch.object(console, "is_session_locked", return_value=True), \
             patch.object(console, "lock_workstation", side_effect=AssertionError("Service must not lock desktop")):
            def run():
                try:
                    console.run_agent(use_tray_activity=True, secure_pipe=False, data_dir=self.agent_dir)
                except BaseException as exc:
                    errors.append(exc)

            agent_thread = threading.Thread(target=run, daemon=True)
            agent_thread.start()
            try:
                # Wait for Pipe + initial policy v2 sync.
                def pipe_ready():
                    try:
                        return _ipc_get_status(pipe_name)["policy_version"] == 2
                    except OSError:
                        return False

                self.assertTrue(_wait_until(pipe_ready, timeout=5.0), errors)
                # Wait briefly so WebSocket handshake completes against Uvicorn.
                self.assertTrue(_wait_until(lambda: device.device_id in self.server.ws_manager.active_devices, timeout=5.0))

                # Lab transport is not a secure Windows session. Simulate the WTS boundary only.
                console.verified_session = 7
                # 1. Parent sends emergency lock -> enforced < 5s, ACKed in DB.
                t_lock = time.monotonic()
                r_lock = self.api.post(
                    f"/devices/{device.device_id}/commands",
                    headers=csrf,
                    json={"command_type": "lock"},
                )
                self.assertEqual(r_lock.status_code, 200)
                lock_id = r_lock.json()["id"]

                status_locked = {}

                def is_emergency_locked():
                    nonlocal status_locked
                    status_locked = _ipc_get_status(pipe_name)
                    return status_locked["blocked_reason"] == "emergency_lock" and status_locked["lock_requested"]

                self.assertTrue(_wait_until(is_emergency_locked, timeout=5.0))
                print(f"lock_request_to_ipc_ms={(time.monotonic()-t_lock)*1000:.1f}")
                self.assertLess(time.monotonic() - t_lock, 5.0)
                self.assertTrue(_wait_until(lambda: self._delivery(lock_id)[1] == "acked", timeout=5.0))

                # 2. Parent sends unlock -> clears emergency lock < 5s, ACKed in DB.
                t_unlock = time.monotonic()
                r_unlock = self.api.post(
                    f"/devices/{device.device_id}/commands",
                    headers=csrf,
                    json={"command_type": "unlock"},
                )
                self.assertEqual(r_unlock.status_code, 200)
                unlock_id = r_unlock.json()["id"]

                status_unlocked = {}

                def is_unlocked():
                    nonlocal status_unlocked
                    status_unlocked = _ipc_get_status(pipe_name)
                    return status_unlocked["blocked_reason"] is None and not status_unlocked["lock_requested"]

                self.assertTrue(_wait_until(is_unlocked, timeout=5.0))
                print(f"unlock_request_to_ipc_ms={(time.monotonic()-t_unlock)*1000:.1f}")
                self.assertLess(time.monotonic() - t_unlock, 5.0)
                self.assertTrue(_wait_until(lambda: self._delivery(unlock_id)[1] == "acked", timeout=5.0))

                # 3. Exhaust quota by switching policy to 0 minutes, verify blocked, then approve +15m request.
                saved_start = time.monotonic()
                r_zero = self.api.put(
                    f"/children/{device.child_id}/policy",
                    headers=csrf,
                    json={"content": {
                        "daily_quota_minutes": {"weekday": 0, "weekend": 0},
                        "grace_period_sec": 0,
                        "schedule": [[1] * 48 for _ in range(7)],
                    }},
                )
                self.assertEqual(r_zero.status_code, 200)
                # Observe natural WS delivery. Do not force a heartbeat after Save.
                self.assertTrue(_wait_until(
                    lambda: _ipc_get_status(pipe_name)["blocked_reason"] == "quota_exhausted", timeout=5.0,
                ))
                print(f"save_request_to_ipc_ms={(time.monotonic()-saved_start)*1000:.1f}")
                expected = "version=" + str(r_zero.json()["version"]) + " save_to_receipt_ms="
                self.assertTrue(_wait_until(lambda: any(expected in line for line in metrics.output), timeout=4))
                exhausted = _ipc_get_status(pipe_name)
                self.assertEqual(exhausted["policy_expiry"]["state"], "valid")
                self.assertEqual(exhausted["quota_seconds"], 0)
                used_before_add = exhausted["used_seconds"]

                r_req = self.api.post(
                    "/devices/requests",
                    headers={"Authorization": f"Bearer {device.get_access_token()}"},
                    json={"request_type": "extra_time", "requested_minutes": 15, "reason": "Cần thêm giờ"},
                )
                self.assertEqual(r_req.status_code, 201)
                t_add = time.monotonic()
                r_rev = self.api.post(
                    f"/requests/{r_req.json()['id']}/review",
                    headers=csrf,
                    json={"decision": "approve", "granted_minutes": 15},
                )
                self.assertEqual(r_rev.status_code, 200)

                status_added = {}

                def unblocked_with_bonus():
                    nonlocal status_added
                    status_added = _ipc_get_status(pipe_name)
                    return (
                        status_added["blocked_reason"] is None
                        and not status_added["quota_exhausted"]
                        and status_added["quota_seconds"] >= 900
                    )

                self.assertTrue(_wait_until(unblocked_with_bonus, timeout=5.0))
                print(f"add_request_to_ipc_ms={(time.monotonic()-t_add)*1000:.1f}")
                self.assertLess(time.monotonic() - t_add, 5.0)
                self.assertGreaterEqual(status_added["used_seconds"], used_before_add)
                self.assertLess(status_added["used_seconds"], used_before_add + 5.0)
                self.assertTrue(_wait_until(lambda: any("action=add_time issue_to_ack_ms=" in line for line in metrics.output)))
                for line in metrics.output:
                    if "F4.04" in line or "issue_to_ack_ms" in line:
                        print(line)
            finally:
                console.request_stop()
                agent_thread.join(timeout=8.0)

        self.assertFalse(agent_thread.is_alive())
        self.assertEqual(errors, [])

        # 4. Restart state restoration preserves granted bonus without double-counting.
        reloaded = DeviceClient.load(self.agent_dir, self.hmac_key.encode("utf-8"))
        console.initialize_state(self.agent_dir, reloaded)
        self.assertGreaterEqual(console.counter.quota_seconds, 900)
        self.assertFalse(console.counter.exhausted)


class T07EmergencyHeartbeatFallbackTests(_EnrollmentFixture, unittest.TestCase):
    def setUp(self):
        configure_locking(False)
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.folder = Path(stack.enter_context(
            tempfile.TemporaryDirectory(dir=ROOT, prefix=".ogk-t07-em-hb-")
        ))
        self.agent_dir = self.folder / "agent"
        self.hmac_key = secrets.token_urlsafe(32)
        self.origin = ORIGIN
        stack.enter_context(patch.dict(os.environ, {"COMMAND_HMAC_MASTER_KEY": secrets.token_hex(32)}))
        self.server, self.api = stack.enter_context(server_app(self.folder, self.hmac_key))
        stack.enter_context(patch.object(http_client._opener, "open", self._open_asgi))
        stack.enter_context(patch.object(console, "stop_event", threading.Event()))
        stack.enter_context(patch.object(console, "USE_TRAY_ACTIVITY", False))
        self.device, self.csrf = self._enroll_device()
        console.initialize_state(self.agent_dir, self.device)
        console.sync_policy_once(self.device)
        with patch.object(console.stop_event, "wait", side_effect=[False, True]), \
             patch.object(console, "get_idle_seconds", return_value=0.0), \
             patch.object(console, "is_session_locked", return_value=True):
            console.run_counter()
        with console.state_lock:
            console.weekly_schedule = WeeklySchedule([[True] * 48 for _ in range(7)])
            console.counter.set_quota(180, 180)
            console.counter.update(180.0, active=True)
            console.grace_period.update(True, 100.0)
            console.grace_period.update(True, 200.0)
            console.time_status.update(state="blocked", blocked_reason="quota_exhausted")

    def _open_asgi(self, request, *, timeout):
        response = self.api.request(
            request.method, request.full_url, headers=dict(request.header_items()), content=request.data,
        )
        if not response.is_success:
            raise HTTPError(request.full_url, response.status_code, response.reason_phrase, None, None)
        return BytesIO(response.content)

    def test_lost_ack_and_heartbeat_fallback_do_not_double_add_time(self):
        r_cmd = self.api.post(
            f"/devices/{self.device.device_id}/commands",
            headers=self.csrf,
            json={"command_type": "add_time", "minutes": 15},
        )
        self.assertEqual(r_cmd.status_code, 200)
        cmd_id = r_cmd.json()["id"]

        ctrl = console.build_emergency_controller(self.device)
        # First WS delivery commits +15m locally, but ACK is lost before reaching server.
        with self.api.websocket_connect(
            "/ws/device", headers={"Authorization": f"Bearer {self.device.get_access_token()}"},
        ) as ws:
            envelope = ws.receive_json()
            self.assertEqual(ctrl.process(envelope).reason, None)

        self.assertEqual(console.counter.used_seconds, 180.0)
        self.assertEqual(console.counter.quota_seconds, 1080)
        self.assertEqual(console.time_status, {"state": "active", "blocked_reason": None})

        # Make due and let heartbeat fallback deliver the exact same command again.
        with self.server.SessionLocal() as db:
            delivery = db.get(importlib.import_module("models").DeviceCommandDelivery, cmd_id)
            delivery.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()

        console.sync_policy_once(self.device, ctrl)
        self.assertEqual(console.counter.quota_seconds, 1080)
        self.assertEqual(console.counter.used_seconds, 180.0)
        with self.server.SessionLocal() as db:
            row = db.get(importlib.import_module("models").DeviceCommand, cmd_id)
            self.assertEqual(row.status, "acked")

    def test_signed_ws_lock_unlock_and_add_time_update_tray_status(self):
        ctrl = console.build_emergency_controller(self.device)
        with patch.object(console, "USE_TRAY_ACTIVITY", True), \
             patch.object(console, "verified_session", 7), \
             patch.object(console, "is_session_locked", return_value=True), \
             patch.object(console, "lock_workstation", side_effect=AssertionError("Physical lock forbidden")):
            self.assertTrue(console.update_tray_activity({
                "idle_seconds": 0.0, "is_locked": False, "icon_ready": True,
            }))
            for kind in ("lock", "unlock", "add_time"):
                started = time.monotonic()
                response = self.api.post(
                    f"/devices/{self.device.device_id}/commands", headers=self.csrf,
                    json={"command_type": kind, **({"minutes": 15} if kind == "add_time" else {})},
                )
                self.assertEqual(response.status_code, 200)
                with self.api.websocket_connect(
                    "/ws/device", headers={"Authorization": f"Bearer {self.device.get_access_token()}"},
                ) as ws:
                    result = ctrl.process(ws.receive_json())
                    self.assertIsNone(result.reason)
                    ws.send_json(result.message())
                    self.assertEqual(ws.receive_json()["type"], "ack_ok")
                self.assertLess(time.monotonic() - started, 5.0)
                status = console.build_status_data(activity_accepted=True)
                self.assertEqual(status["lock_requested"], kind != "add_time")
                self.assertEqual(status["blocked_reason"],
                                 "emergency_lock" if kind == "lock" else
                                 "quota_exhausted" if kind == "unlock" else None)
            self.assertEqual(status["remaining_seconds"], 900.0)
            self.assertEqual(status["used_seconds"], 180.0)


if __name__ == "__main__":
    unittest.main()
