"""Integration tests verifying DeviceWebSocketClient against real T08 FastAPI/Uvicorn WS."""

from __future__ import annotations

from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timedelta, timezone
import importlib
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from uuid import uuid4

import httpx
import uvicorn
from websockets.sync.client import connect as ws_connect

from agent.ogk_agent.network.device_client import DeviceClient, enroll
from agent.ogk_agent.network import http_client
from agent.ogk_agent.network.command_processor import CommandProcessor, CommandRejected
from agent.ogk_agent.network.event_sync import event_sync_epoch
from agent.ogk_agent.network.ws_client import DeviceWebSocketClient, parse_server_message
from agent.ogk_agent.service import console
from agent.ogk_agent.service.emergency_commands import EmergencyCommandController
from agent.ogk_agent.storage.counter_store import CounterStore
from agent.ogk_agent.storage.event_queue import EventQueue
from contracts.command_protocol import sign_command
from test_t04_t05 import ORIGIN, server_app

ROOT = Path(__file__).resolve().parents[2]


def _wait_until(predicate, timeout: float = 5.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


@contextmanager
def live_t08_server(folder: Path, hmac_key: str):
    modules = ("main", "database", "models", "schemas", "command_delivery",
               "api.event_batch", "api.activity_purge", "api.profile_erasure", "api")
    previous = {name: sys.modules.pop(name) for name in modules if name in sys.modules}
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.listen(32)
    sock.setblocking(False)
    origin = f"http://127.0.0.1:{port}"

    with patch.dict(os.environ, {
        "DEVICE_JWT_SECRET": secrets.token_urlsafe(32),
        "POLICY_HMAC_SECRET": hmac_key,
        "COMMAND_HMAC_MASTER_KEY": secrets.token_hex(32),
    }):
        sys.path.insert(0, str(ROOT / "server" / "ogk_server"))
        old_cwd = Path.cwd()
        os.chdir(folder)
        uv_server = None
        uv_thread = None
        try:
            server = importlib.import_module("main")
            config = uvicorn.Config(server.app, host="127.0.0.1", port=port, log_level="error")
            uv_server = uvicorn.Server(config)
            uv_thread = threading.Thread(target=uv_server.run, kwargs={"sockets": [sock]}, daemon=True)
            uv_thread.start()
            if not _wait_until(lambda: uv_server.started, timeout=5.0):
                raise RuntimeError("Uvicorn server failed to start in time")
            with httpx.Client(base_url=origin, timeout=5.0, trust_env=False) as http_api:
                yield server, http_api, origin
        finally:
            if uv_server is not None:
                uv_server.should_exit = True
            if uv_thread is not None:
                uv_thread.join(timeout=5.0)
            sock.close()
            if "database" in sys.modules:
                sys.modules["database"].engine.dispose()
            os.chdir(old_cwd)
            sys.path.pop(0)
            for name in modules:
                sys.modules.pop(name, None)
            sys.modules.update(previous)


class _EnrollmentFixture:
    def _enroll_device(self, *, expired_access_token: bool = False):
        account = {"username": "parent-" + secrets.token_hex(4), "password": secrets.token_urlsafe(20)}
        r_parent = self.api.post("/parents", json=account)
        self.assertEqual(r_parent.status_code, 201)
        parent = r_parent.json()

        r_login = self.api.post("/auth/login", json=account)
        self.assertEqual(r_login.status_code, 200)
        csrf = {"X-CSRF-Token": r_login.json()["csrf_token"]}

        r_child = self.api.post(
            f"/parents/{parent['id']}/children",
            headers=csrf,
            json={"display_name": "T07 WS Kid"},
        )
        self.assertEqual(r_child.status_code, 201)
        child_id = r_child.json()["id"]

        r_code = self.api.post("/enrollment-codes", headers=csrf, json={"child_id": child_id})
        self.assertEqual(r_code.status_code, 201)
        code = r_code.json()["enrollment_code"]

        if expired_access_token:
            with patch.object(self.server, "ACCESS_TOKEN_EXPIRE_SECONDS", -1):
                device_id, enrolled_child = enroll(
                    self.agent_dir, self.origin, code, "T07 lab PC", secrets.token_hex(12)
                )
        else:
            device_id, enrolled_child = enroll(
                self.agent_dir, self.origin, code, "T07 lab PC", secrets.token_hex(12)
            )
        self.assertEqual(enrolled_child, child_id)
        device = DeviceClient.load(self.agent_dir, self.hmac_key.encode("utf-8"))
        return device, csrf


class T07T08WebSocketIntegrationTests(_EnrollmentFixture, unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.folder = Path(self.stack.enter_context(
            tempfile.TemporaryDirectory(dir=ROOT, prefix=".ogk-t07-ws-")
        ))
        self.agent_dir = self.folder / "agent"
        self.hmac_key = secrets.token_urlsafe(32)
        self.server, self.api, self.origin = self.stack.enter_context(
            live_t08_server(self.folder, self.hmac_key)
        )

    def test_purge_delivered_via_websocket_ack_opens_heartbeat_gate(self):
        device, csrf = self._enroll_device()
        assert device.command_key is not None
        store = CounterStore(self.agent_dir / "purge-test.db")
        queue = EventQueue(store.db_path, device.device_id, device.child_id)
        controller = EmergencyCommandController(store, device.device_id, device.command_key, event_queue=queue)
        queue.enqueue(queue.prepare("app_start", "offline.exe", policy_id=None))
        path = f"/children/{device.child_id}/purges"
        result = self.api.delete(path.replace("/purges", "/data"), headers={**csrf, "Idempotency-Key": str(uuid4())})
        self.assertEqual(result.status_code, 202)

        stop = threading.Event()
        acked = threading.Event()
        client = DeviceWebSocketClient(device, controller.process, signed_commands=True,
                                       on_ack_ok=lambda _: acked.set(), recv_timeout=0.1)
        worker = threading.Thread(target=client.run_forever, args=(stop,), daemon=True)
        worker.start()
        try:
            self.assertTrue(acked.wait(5))
            self.assertEqual(queue.current_epoch(), 1)
            self.assertEqual(queue.read_pending(), [])
            self.assertEqual(event_sync_epoch(
                device, queue, lambda: {"status": "online", "quota_used_sec": 0, "policy_version": 0}, controller,
            ), 1)
            self.assertEqual(self.api.get(path + "/1").json()["status"], "complete")
        finally:
            stop.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())

    def test_end_to_end_t08_commands_refresh_ping_and_reconnect(self):
        device, csrf = self._enroll_device(expired_access_token=True)

        # 1. Queue an offline command before WS connects.
        r_offline_cmd = self.api.post(
            f"/devices/{device.device_id}/commands",
            headers=csrf,
            json={"command_type": "lock"},
        )
        self.assertEqual(r_offline_cmd.status_code, 200)
        offline_cmd_id = r_offline_cmd.json()["id"]

        received: list[dict] = []
        acked_ids: list[int] = []
        ack_lock = threading.Lock()
        stop_event = threading.Event()

        def on_command(db, msg: dict) -> dict:
            db.execute("CREATE TABLE IF NOT EXISTS fixture_effects (command_id INTEGER)")
            db.execute("INSERT INTO fixture_effects VALUES (?)", (msg["command_id"],))
            with ack_lock:
                received.append({"msg": msg, "received_at": time.monotonic()})
            return {"simulated": True}

        def on_ack_ok(cmd_id: int) -> None:
            with ack_lock:
                acked_ids.append(cmd_id)

        states: list[str] = []
        processor = CommandProcessor(
            self.agent_dir / "agent-state.db", device.device_id, device.command_key, on_command,
        )
        ws_client = DeviceWebSocketClient(
            device,
            on_command=processor.process,
            signed_commands=True,
            on_ack_ok=on_ack_ok,
            on_state_change=states.append,
            recv_timeout=0.1,
            ping_interval=0.25,
            ping_timeout=0.5,
            backoff_initial=0.05,
            backoff_max=0.2,
        )
        ws_thread = threading.Thread(target=ws_client.run_forever, args=(stop_event,), daemon=True)
        ws_thread.start()
        try:
            # Expired token refreshes automatically and picks up pending offline lock command.
            self.assertTrue(_wait_until(lambda: offline_cmd_id in acked_ids, timeout=5.0))
            self.assertEqual(received[0]["msg"]["command_type"], "lock")

            # 2. Live commands: unlock, add_time (+15), and approved extra_time request (< 5s latency).
            t_unlock = time.monotonic()
            r_unlock = self.api.post(
                f"/devices/{device.device_id}/commands",
                headers=csrf,
                json={"command_type": "unlock"},
            )
            self.assertEqual(r_unlock.status_code, 200)
            unlock_id = r_unlock.json()["id"]
            self.assertTrue(_wait_until(lambda: unlock_id in acked_ids, timeout=5.0))

            t_add = time.monotonic()
            r_add = self.api.post(
                f"/devices/{device.device_id}/commands",
                headers=csrf,
                json={"command_type": "add_time", "minutes": 15},
            )
            self.assertEqual(r_add.status_code, 200)
            add_id = r_add.json()["id"]
            self.assertTrue(_wait_until(lambda: add_id in acked_ids, timeout=5.0))

            # Child requests +15 via device endpoint; parent approves -> T08 pushes add_time over WS.
            token = device.get_access_token()
            r_child_req = self.api.post(
                "/devices/requests",
                headers={"Authorization": f"Bearer {token}"},
                json={"request_type": "extra_time", "requested_minutes": 15, "reason": "Nộp bài"},
            )
            self.assertEqual(r_child_req.status_code, 201)
            req_id = r_child_req.json()["id"]
            r_review = self.api.post(
                f"/requests/{req_id}/review",
                headers=csrf,
                json={"decision": "approve", "granted_minutes": 15},
            )
            self.assertEqual(r_review.status_code, 200)
            self.assertTrue(_wait_until(lambda: len(acked_ids) >= 4, timeout=5.0))

            with ack_lock:
                by_id = {entry["msg"]["command_id"]: entry for entry in received}
            self.assertLess(by_id[unlock_id]["received_at"] - t_unlock, 5.0)
            self.assertLess(by_id[add_id]["received_at"] - t_add, 5.0)
            self.assertEqual(by_id[add_id]["msg"]["payload"], {"minutes": 15})
            req_push = [e["msg"] for e in received if e["msg"]["payload"].get("request_id") == req_id]
            self.assertEqual(len(req_push), 1)
            self.assertEqual(req_push[0]["command_type"], "add_time")

            # Verify DB status transitioned to acked for all delivered commands.
            with self.server.SessionLocal() as db:
                rows = db.query(self.server.DeviceCommand).order_by(self.server.DeviceCommand.id.asc()).all()
                self.assertEqual(len(rows), 4)
                self.assertTrue(all(row.status == "acked" and row.acked_at is not None for row in rows))

            # 3. Verify ping/pong prevents pong timeout across multiple intervals (> 0.25 + 0.5 = 0.75s).
            connected_count_before_ping = states.count("connected")
            time.sleep(0.95)
            self.assertEqual(ws_client.state, "connected")
            self.assertEqual(states.count("connected"), connected_count_before_ping)

            # 4. Simulate transient WS replacement / disconnect -> reconnects and receives next pending cmd.
            with ws_connect(
                device.websocket_url(),
                additional_headers={"Authorization": f"Bearer {device.get_access_token()}"},
            ) as hijacker:
                # Sending invalid JSON exercises server error frame cleanly; closing triggers reconnect.
                hijacker.send("not-json")
                err_frame = json.loads(hijacker.recv(timeout=2.0))
                self.assertEqual(err_frame["type"], "error")

            r_after_drop = self.api.post(
                f"/devices/{device.device_id}/commands",
                headers=csrf,
                json={"command_type": "lock"},
            )
            self.assertEqual(r_after_drop.status_code, 200)
            after_id = r_after_drop.json()["id"]
            self.assertTrue(_wait_until(lambda: after_id in acked_ids, timeout=5.0))
        finally:
            stop_event.set()
            ws_thread.join(timeout=3.0)

        self.assertFalse(ws_thread.is_alive())
        self.assertEqual(ws_client.state, "stopped")

    def test_revoked_device_enters_auth_failed_and_backs_off_cleanly(self):
        device, csrf = self._enroll_device(expired_access_token=False)
        r_revoke = self.api.post(f"/devices/{device.device_id}/revoke", headers=csrf)
        self.assertEqual(r_revoke.status_code, 200)

        states: list[str] = []
        stop_event = threading.Event()
        ws_client = DeviceWebSocketClient(
            device,
            on_command=lambda _: True,
            on_state_change=states.append,
            recv_timeout=0.05,
            backoff_initial=0.05,
            backoff_max=0.1,
        )
        ws_thread = threading.Thread(target=ws_client.run_forever, args=(stop_event,), daemon=True)
        ws_thread.start()
        try:
            self.assertTrue(_wait_until(lambda: "auth_failed" in states, timeout=3.0))
            self.assertNotIn("connected", states)
        finally:
            stop_event.set()
            ws_thread.join(timeout=3.0)

        self.assertFalse(ws_thread.is_alive())
        self.assertEqual(ws_client.state, "stopped")

    def test_ws_server_clock_acks_first_attempt_when_local_clock_lags_20s(self):
        from agent.ogk_agent.network import command_processor as cp_mod

        device, csrf = self._enroll_device()
        clock = cp_mod.ServerClock()
        real_dt = cp_mod.datetime

        class LaggedLocalDateTime:
            @staticmethod
            def now(tz=None):
                return real_dt.now(tz) - timedelta(seconds=20)

            @staticmethod
            def fromisoformat(value):
                return real_dt.fromisoformat(value)

        acked: list[int] = []
        ack_lock = threading.Lock()
        stop_event = threading.Event()

        def on_command(db, msg: dict) -> dict:
            return {"ok": True, "id": msg["command_id"]}

        processor = CommandProcessor(
            self.agent_dir / "skew-state.db", device.device_id, device.command_key,
            on_command, clock=clock.now,
        )
        ws_client = DeviceWebSocketClient(
            device,
            on_command=processor.process,
            signed_commands=True,
            on_ack_ok=lambda cid: (ack_lock.acquire(), acked.append(cid), ack_lock.release()),
            on_server_time=clock.observe,
            recv_timeout=0.1,
            ping_interval=60.0,
            ping_timeout=5.0,
        )
        with patch.object(cp_mod, "datetime", LaggedLocalDateTime):
            self.assertLess((real_dt.now(timezone.utc) - cp_mod.datetime.now(timezone.utc)).total_seconds(), 25.0)
            self.assertGreater((real_dt.now(timezone.utc) - cp_mod.datetime.now(timezone.utc)).total_seconds(), 15.0)
            ws_thread = threading.Thread(target=ws_client.run_forever, args=(stop_event,), daemon=True)
            ws_thread.start()
            try:
                self.assertTrue(_wait_until(lambda: ws_client.state == "connected", timeout=5.0))
                self.assertLess(abs((real_dt.now(timezone.utc) - clock.now()).total_seconds()), 2.0)

                for command_type, extra in (("lock", {}), ("unlock", {}), ("add_time", {"minutes": 15})):
                    started = time.monotonic()
                    resp = self.api.post(
                        f"/devices/{device.device_id}/commands",
                        headers=csrf,
                        json={"command_type": command_type, **extra},
                    )
                    self.assertEqual(resp.status_code, 200)
                    cmd_id = resp.json()["id"]
                    self.assertTrue(_wait_until(lambda cid=cmd_id: cid in acked, timeout=2.0))
                    self.assertLess(time.monotonic() - started, 1.0)
                    with self.server.SessionLocal() as db:
                        model = importlib.import_module("models").DeviceCommandDelivery
                        row = db.get(model, cmd_id)
                        self.assertEqual(row.attempts, 1)
                        self.assertEqual(row.outcome, "acked")
            finally:
                stop_event.set()
                ws_thread.join(timeout=3.0)
        self.assertFalse(ws_thread.is_alive())


class T07CommandDeliveryIntegrationTests(_EnrollmentFixture, unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT, prefix=".ogk-t07-command-")))
        self.agent_dir = folder / "agent"
        self.hmac_key = secrets.token_urlsafe(32)
        self.origin = ORIGIN
        stack.enter_context(patch.dict(os.environ, {"COMMAND_HMAC_MASTER_KEY": secrets.token_hex(32)}))
        self.server, self.api = stack.enter_context(server_app(folder, self.hmac_key))
        stack.enter_context(patch.object(http_client._opener, "open", self._open_asgi))
        self.device, self.csrf = self._enroll_device()
        self.assertEqual(len(self.device.command_key), 32)
        pairing_file = self.agent_dir / "device-pairing.dpapi"
        self.assertNotIn(self.device.command_key.hex().encode(), pairing_file.read_bytes())
        self.command_db = folder / "agent-state.db"

    def _open_asgi(self, request, *, timeout):
        response = self.api.request(
            request.method, request.full_url, headers=dict(request.header_items()), content=request.data,
        )
        if not response.is_success:
            raise HTTPError(request.full_url, response.status_code, response.reason_phrase, None, None)
        if response.request.url.path == "/devices/enroll":
            self.assertEqual(response.headers.get("Cache-Control"), "no-store")
        return BytesIO(response.content)

    def _issue(self) -> int:
        response = self.api.post(
            f"/devices/{self.device.device_id}/commands",
            headers=self.csrf, json={"command_type": "add_time"},
        )
        self.assertEqual(response.status_code, 200)
        return response.json()["id"]

    def _delivery(self, command_id):
        with self.server.SessionLocal() as db:
            model = importlib.import_module("models").DeviceCommandDelivery
            row = db.get(model, command_id)
            return row.attempts, row.outcome, row.reason

    def _make_due(self, command_id, *, expire: bool = False, attempts: int | None = None):
        with self.server.SessionLocal() as db:
            delivery = db.get(importlib.import_module("models").DeviceCommandDelivery, command_id)
            delivery.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            if expire:
                delivery.expires_at = delivery.next_attempt_at
            if attempts is not None:
                delivery.attempts = attempts
            db.commit()

    def _effect(self, db, fields):
        db.execute("CREATE TABLE IF NOT EXISTS fixture_effects (command_id INTEGER)")
        db.execute("INSERT INTO fixture_effects VALUES (?)", (fields["command_id"],))
        return {"simulated": True}

    def _processor(self, handler=None):
        return CommandProcessor(self.command_db, self.device.device_id, self.device.command_key, handler or self._effect)

    def _headers(self):
        return {"Authorization": "Bearer " + self.device.get_access_token()}

    def _heartbeat(self):
        response = self.device.request("/devices/heartbeat", method="POST", payload={
            "status": "online", "quota_used_sec": 0, "policy_version": 1,
        })
        return response["pending_commands"]

    def test_reconnect_resends_same_signature_and_replays_ack_after_restart(self):
        command_id = self._issue()
        with self.api.websocket_connect("/ws/device", headers=self._headers()) as first:
            envelope = first.receive_json()
            self.assertEqual(envelope["command_id"], command_id)
            self.assertEqual(envelope["device_id"], self.device.device_id)
            self.assertEqual(self._processor().process(envelope).message(), {"type": "ack", "command_id": command_id})
            # The socket is closed before the ACK reaches the Server.
        self.assertEqual(self._delivery(command_id), (1, None, None))

        self._make_due(command_id)
        restarted = self._processor(lambda *_: self.fail("durable command executed twice"))
        client = DeviceWebSocketClient(self.device, on_command=restarted.process, signed_commands=True)
        with self.api.websocket_connect("/ws/device", headers=self._headers()) as second:
            resend = parse_server_message(second.receive_text(), signed_commands=True)
            self.assertEqual(resend, envelope)
            client._handle_message(SimpleNamespace(send=second.send_text), resend)
            self.assertEqual(second.receive_json(), {"type": "ack_ok", "command_id": command_id})
            client._handle_message(SimpleNamespace(send=second.send_text), resend)
            self.assertEqual(second.receive_json(), {"type": "ack_ok", "command_id": command_id})
        self.assertEqual(self._delivery(command_id), (2, "acked", None))
        self.assertEqual(self._heartbeat(), [])
        with closing(sqlite3.connect(self.command_db)) as db:
            self.assertEqual(db.execute("SELECT command_id FROM fixture_effects").fetchall(), [(command_id,)])

    def test_heartbeat_retry_and_expiration_with_persistent_result(self):
        command_id = self._issue()
        first, = self._heartbeat()
        self.assertEqual(first["command_id"], command_id)
        self.assertEqual(self._heartbeat(), [])
        self.assertEqual(self._processor().process(first).reason, None)
        self._make_due(command_id)
        # Exercise the real T04 heartbeat integration with the callback re-created.
        processor = self._processor(lambda *_: self.fail("heartbeat repeated a committed effect"))
        with patch.object(console, "stop_event", threading.Event()), patch.object(
            console, "build_heartbeat_payload", return_value={"status": "online", "quota_used_sec": 0, "policy_version": 1}
        ):
            console.sync_policy_once(self.device, processor)
        self.assertEqual(self._delivery(command_id), (2, "acked", None))

        expired_id = self._issue()
        self._make_due(expired_id, expire=True)
        exhausted_id = self._issue()
        count = len(importlib.import_module("command_delivery").RETRY_DELAYS)
        self._make_due(exhausted_id, attempts=count)
        self.assertEqual(self._heartbeat(), [])
        self.assertEqual(self._delivery(expired_id), (0, "expired", None))
        self.assertEqual(self._delivery(exhausted_id), (count, "exhausted", None))

    def test_websocket_temporary_nack_retries_and_permanent_nack_stops(self):
        command_id = self._issue()
        attempts = []

        def reject_first(db, fields):
            attempts.append(fields["command_id"])
            self._effect(db, fields)
            raise CommandRejected(retryable=len(attempts) == 1)

        processor = self._processor(reject_first)
        client = DeviceWebSocketClient(self.device, on_command=processor.process, signed_commands=True)
        dispatch = importlib.import_module("command_delivery")
        with patch.object(dispatch, "RETRY_DELAYS", (0.02, 0.02, 0.02)), self.api.websocket_connect(
            "/ws/device", headers=self._headers(),
        ) as ws:
            for confirm in ("nack_ok", "nack_ok"):
                message = ws.receive_json()
                self.assertEqual(message["command_id"], command_id)
                client._handle_message(SimpleNamespace(send=ws.send_text), message)
                self.assertEqual(ws.receive_json(), {"type": confirm, "command_id": command_id})
        self.assertEqual(attempts, [command_id, command_id])
        self.assertEqual(self._delivery(command_id), (2, "nacked", "rejected"))
        self.assertEqual(self._heartbeat(), [])
        with closing(sqlite3.connect(self.command_db)) as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name = 'fixture_effects'").fetchone())

    def test_signed_websocket_client_recovers_after_losing_ack(self):
        command_id = self._issue()
        connections = []
        stop = threading.Event()
        processor = self._processor()

        @contextmanager
        def open_socket(url, *, additional_headers, **kwargs):
            connections.append(url)
            first = len(connections) == 1
            with self.api.websocket_connect("/ws/device", headers=additional_headers) as socket:
                def send(raw):
                    message = json.loads(raw)
                    if first and message["type"] == "ack":
                        self._make_due(command_id)
                        raise EOFError("simulated disconnect before delivery of ACK")
                    socket.send_text(raw)

                yield SimpleNamespace(recv=lambda timeout: socket.receive_text(), send=send)

        client = DeviceWebSocketClient(
            self.device, processor.process, signed_commands=True,
            connect_fn=open_socket, on_ack_ok=lambda _: stop.set(),
            backoff_initial=0.01, backoff_max=0.02,
        )
        client.run_forever(stop)
        self.assertEqual(len(connections), 2)
        self.assertEqual(self._delivery(command_id), (2, "acked", None))
        with closing(sqlite3.connect(self.command_db)) as db:
            self.assertEqual(db.execute("SELECT command_id FROM fixture_effects").fetchall(), [(command_id,)])

    def test_tampering_wrong_device_and_expiration_with_real_t08_nack(self):
        command_id = self._issue()
        (envelope,) = self._heartbeat()
        processor = self._processor()

        wrong_device = {**envelope, "device_id": self.device.device_id + 1}
        wrong_device["signature"] = sign_command(wrong_device, self.device.command_key)
        for corrupted, reason in (
            ({**envelope, "signature": "0" * 64}, "invalid_signature"),
            ({**envelope, "payload": {"minutes": 999}}, "invalid_signature"),
            (wrong_device, "wrong_device"),
        ):
            result = processor.process(corrupted)
            self.assertEqual(result.reason, reason)
            self.assertEqual(self.device.request(
                "/devices/commands/result", method="POST", payload=result.message(),
            ), {"type": "nack_ok", "command_id": command_id})
            self.assertEqual(self._delivery(command_id), (1, None, reason))

        result = processor.process(envelope)
        self.assertIsNone(result.reason)
        self.device.request("/devices/commands/result", method="POST", payload=result.message())
        self.assertEqual(self._delivery(command_id), (1, "acked", None))

        expired_id = self._issue()
        (expired,) = self._heartbeat()
        result = processor.process(expired, now=datetime.fromisoformat(expired["expires_at"]))
        self.assertEqual(result.reason, "expired")
        self.device.request("/devices/commands/result", method="POST", payload=result.message())
        self.assertEqual(self._delivery(expired_id), (1, "nacked", "expired"))
        with closing(sqlite3.connect(self.command_db)) as db:
            self.assertEqual(db.execute("SELECT command_id FROM fixture_effects").fetchall(), [(command_id,)])


if __name__ == "__main__":
    unittest.main()
