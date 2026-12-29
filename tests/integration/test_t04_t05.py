"""Exercise the real T05 app over ASGI, with isolated Server and Agent databases."""

from contextlib import ExitStack, closing, contextmanager
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import importlib
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import tempfile
import threading
import time
from queue import Queue
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import event as sqlalchemy_event
from sqlalchemy.exc import IntegrityError

from agent.ogk_agent.network import http_client
from agent.ogk_agent.network.device_client import DeviceClient, enroll
from agent.ogk_agent.network.event_sync import event_sync_epoch, run_event_sync, send_batch
from agent.ogk_agent.service import console
from agent.ogk_agent.service.emergency_commands import EmergencyCommandController
from agent.ogk_agent.storage.counter_store import CounterStore
from agent.ogk_agent.storage.event_queue import EventQueue
from agent.ogk_agent.tray.tray_ui_custom import agent_status_text, block_event_text
from contracts.event_batch import BATCH_ENDPOINT, batch_key
from contracts.command_protocol import COMMAND_TTL, PURGE_COMMAND, sign_command, utc_text


ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://127.0.0.1"


@contextmanager
def server_app(folder: Path, key: str):
    modules = ("main", "database", "models", "schemas", "command_delivery",
               "api.event_batch", "api.activity_purge", "api.profile_erasure", "api")
    previous = {name: sys.modules.pop(name) for name in modules if name in sys.modules}
    with patch.dict(os.environ, {
        "DEVICE_JWT_SECRET": secrets.token_urlsafe(32),
        "POLICY_HMAC_SECRET": key,
    }):
        sys.path.insert(0, str(ROOT / "server" / "ogk_server"))
        old_cwd = Path.cwd()
        os.chdir(folder)
        try:
            server = importlib.import_module("main")
            with TestClient(server.app, base_url=ORIGIN, client=("127.0.0.1", 50000)) as client:
                yield server, client
        finally:
            if "database" in sys.modules:
                sys.modules["database"].engine.dispose()
            os.chdir(old_cwd)
            sys.path.pop(0)
            for name in modules:
                sys.modules.pop(name, None)
            sys.modules.update(previous)


class T04T05IntegrationTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="ogk-t05-")))
        self.lab = folder / "agent"
        self.key = secrets.token_urlsafe(32)
        self.server, self.api = stack.enter_context(server_app(folder, self.key))
        self.requests = []
        stack.enter_context(patch.object(http_client._opener, "open", side_effect=self.asgi_open))
        stack.enter_context(patch.object(console, "stop_event", threading.Event()))
        stack.enter_context(patch.object(console, "USE_TRAY_ACTIVITY", False))
        stack.enter_context(patch.object(console, "lock_workstation", side_effect=AssertionError("Lab must not lock")))

    def asgi_open(self, request, *, timeout):
        body = json.loads(request.data) if request.data else None
        response = self.api.request(
            request.method, request.full_url, headers=dict(request.header_items()),
            content=request.data,
        )
        path = response.request.url.path
        # Record only non-secret heartbeat fields and route/status evidence.
        self.requests.append((path, response.status_code, body if path.endswith("/heartbeat") else None))
        if not response.is_success:
            raise HTTPError(
                request.full_url, response.status_code, response.reason_phrase,
                response.headers, BytesIO(response.content),
            )
        stream = BytesIO(response.content)
        stream.status = response.status_code
        return stream

    def api_json(self, status, response):
        self.assertEqual(response.status_code, status, response.request.url.path)
        return response.json()

    def pair(self):
        account = {"username": "parent-" + secrets.token_hex(4), "password": secrets.token_urlsafe(24)}
        parent = self.api_json(201, self.api.post("/parents", json=account))
        session = self.api_json(200, self.api.post("/auth/login", json=account))
        self.csrf = {"X-CSRF-Token": session["csrf_token"]}
        child = self.api_json(201, self.api.post(
            f"/parents/{parent['id']}/children", headers=self.csrf, json={"display_name": "T04 lab"}
        ))
        code = self.api_json(201, self.api.post(
            "/enrollment-codes", headers=self.csrf, json={"child_id": child["id"]}
        ))
        # Make T05 issue a genuinely expired access token at enrollment.
        with patch.object(self.server, "ACCESS_TOKEN_EXPIRE_SECONDS", -1):
            device_id, child_id = enroll(
                self.lab, ORIGIN, code["enrollment_code"], "T04 test device", secrets.token_hex(12)
            )
        self.assertEqual(child_id, child["id"])
        device = DeviceClient.load(self.lab, self.key.encode())
        self.assertEqual((device.device_id, device.child_id), (device_id, child_id))
        console.initialize_state(self.lab, device)
        return device

    def tick_counter(self):
        with patch.object(console.stop_event, "wait", side_effect=[False, True]), \
             patch.object(console, "get_idle_seconds", return_value=0), \
             patch.object(console, "is_session_locked", return_value=True):
            console.run_counter()

    def test_remote_purge_offline_restart_expiry_lost_ack_and_multiple_devices(self):
        with patch.dict(os.environ, {"COMMAND_HMAC_MASTER_KEY": secrets.token_hex(32)}):
            device = self.pair()
            queue = console.event_queue
            assert queue is not None
            controller = console.build_emergency_controller(device)
            path = f"/children/{device.child_id}/purges"
            headers = {**self.csrf, "Idempotency-Key": str(uuid4())}
            body = console.build_heartbeat_payload
            initial = queue.prepare("blocked_app", "old.exe", policy_id=None)
            queue.enqueue(initial)
            send_batch(device, queue, [initial])
            request_key = str(uuid4())
            time_request = {"request_type": "extra_time", "requested_minutes": 10, "reason": "lab"}
            device.request("/devices/requests", method="POST", payload=time_request, idempotency_key=request_key)

            code = self.api_json(201, self.api.post("/enrollment-codes", headers=self.csrf,
                                                    json={"child_id": device.child_id}))
            second_folder = self.lab / "device-2"
            enroll(second_folder, ORIGIN, code["enrollment_code"], "Second lab", secrets.token_hex(12))
            second = DeviceClient.load(second_folder, self.key.encode())
            assert second.command_key is not None
            second_store = CounterStore(second_folder / "counter.db")
            second_queue = EventQueue(second_store.db_path, second.device_id, second.child_id)
            second_controller = EmergencyCommandController(
                second_store, second.device_id, second.command_key, event_queue=second_queue,
            )
            second_queue.enqueue(second_queue.prepare("blocked_app", "also-old.exe", policy_id=None))

            report = console.forward_tray_data(device, {"type": "get_report", "period": "day", "tz_offset": 7})
            self.assertTrue(report["ok"])
            self.assertEqual(report["data"]["report"]["blocks"]["total"], 1)
            self.assertEqual(len(report["data"]["requests"]), 1)
            page = self.api.get(path + "/ui")
            self.assertEqual(page.status_code, 200)
            self.assertIn("Xóa dữ liệu hoạt động", page.text)
            self.api_json(403, self.api.delete(path.replace("/purges", "/data"), headers={"Idempotency-Key": str(uuid4())}))
            job = self.api_json(202, self.api.delete(path.replace("/purges", "/data"), headers=headers))
            self.assertEqual(job["pending_device_ids"], [device.device_id, second.device_id])
            self.assertEqual(job["purge_epoch"], 1)
            report = console.forward_tray_data(device, {"type": "get_report", "period": "day", "tz_offset": 7})
            self.assertTrue(report["ok"])
            self.assertEqual(report["data"]["report"]["blocks"]["total"], 0)
            self.assertEqual(len(report["data"]["requests"]), 1)
            self.assertEqual(self.api_json(202, self.api.delete(path.replace("/purges", "/data"), headers=headers))["purge_epoch"], job["purge_epoch"])

            with patch.object(http_client._opener, "open", side_effect=URLError("offline")):
                queue.enqueue(queue.prepare("blocked_app", "offline.exe", policy_id=None))
                with self.assertRaises(URLError):
                    event_sync_epoch(device, queue, body, controller)
            prepared_before_purge = queue.prepare("blocked_app", "prepared-before.exe", policy_id=None)
            self.assertEqual(len(queue.read_pending()), 1)
            with self.assertRaises(HTTPError) as rejected:
                send_batch(device, queue, [initial])
            self.assertEqual(rejected.exception.code, 409)
            rejected.exception.close()
            legacy_headers = {"Authorization": "Bearer " + device.get_access_token()}
            self.api_json(409, self.api.post("/events", json=initial.event, headers=legacy_headers))
            self.api_json(409, self.api.post("/events", json=initial.event,
                                            headers={**legacy_headers, "X-Event-Epoch": "1"}))

            heartbeat = device.request("/devices/heartbeat", method="POST", payload=body())
            old = heartbeat["pending_commands"][0]
            self.assertEqual(old["command_type"], PURGE_COMMAND)
            expiry = datetime.fromisoformat(old["expires_at"])
            self.assertEqual(controller.process(old, now=expiry).reason, "expired")
            self.assertEqual(queue.current_epoch(), 0)
            with self.server.SessionLocal() as db:
                delivery = db.get(importlib.import_module("models").DeviceCommandDelivery, old["command_id"])
                delivery.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
                db.commit()

            def lose_result(request, *, timeout):
                if request.full_url.endswith("/commands/result"):
                    raise URLError("command ACK lost before Server commit")
                return self.asgi_open(request, timeout=timeout)

            with patch.object(http_client._opener, "open", side_effect=lose_result):
                self.assertIsNone(event_sync_epoch(device, queue, body, controller))
            self.assertEqual(queue.current_epoch(), 1)
            self.assertEqual(queue.read_pending(), [])
            self.assertFalse(queue.enqueue(prepared_before_purge))
            queue.acknowledge([initial.event_id],
                              {"idempotency_key": batch_key([initial.event_id]), "acked_event_ids": [initial.event_id]})
            progress = self.api_json(200, self.api.get(path + "/1"))
            self.assertEqual(progress["pending_device_ids"], job["pending_device_ids"])

            console.initialize_state(self.lab, device)
            queue = console.event_queue
            assert queue is not None
            controller = console.build_emergency_controller(device)
            fresh = queue.prepare("app_start", "new.exe", policy_id=None)
            queue.enqueue(fresh)
            with self.assertRaises(HTTPError) as blocked:
                send_batch(device, queue, [fresh])
            self.assertEqual(blocked.exception.code, 409)
            blocked.exception.close()
            with self.server.SessionLocal() as db:
                target = db.get(self.server.ActivityPurgeDevice, (device.child_id, device.device_id))
                command_id = target.command_id
                self.assertNotEqual(command_id, old["command_id"])
                delivery = db.get(importlib.import_module("models").DeviceCommandDelivery, command_id)
                delivery.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
                db.commit()

            def lose_confirmation(request, *, timeout):
                response = self.asgi_open(request, timeout=timeout)
                if request.full_url.endswith("/commands/result"):
                    response.close()
                    raise URLError("command ACK confirmation lost after Server commit")
                return response

            with patch.object(http_client._opener, "open", side_effect=lose_confirmation):
                self.assertIsNone(event_sync_epoch(device, queue, body, controller))
            self.assertEqual(queue.read_pending(), [fresh])  # Retried command after restart was a no-op.
            stop = threading.Event()
            first_request = len(self.requests)

            def finish_when_idle(_delay):
                self.assertEqual(queue.read_pending(), [])
                stop.set()
                return True

            with patch.object(stop, "wait", side_effect=finish_when_idle):
                run_event_sync(device, queue, stop, body, controller)
            self.assertEqual([entry[:2] for entry in self.requests[first_request:]],
                             [("/devices/heartbeat", 200), (BATCH_ENDPOINT, 201)])
            with self.assertRaises(HTTPError) as reused_uuid:
                send_batch(device, queue, [replace(initial, purge_epoch=1)])
            self.assertEqual(reused_uuid.exception.code, 409)
            reused_uuid.exception.close()
            device.request("/devices/requests", method="POST", payload=time_request, idempotency_key=request_key)
            self.assertEqual(self.api_json(200, self.api.get(path + "/1"))["pending_device_ids"], [second.device_id])
            self.assertIsNone(event_sync_epoch(second, second_queue, body, second_controller))
            self.assertEqual(second_queue.read_pending(), [])
            self.assertEqual(event_sync_epoch(second, second_queue, body, second_controller), 1)
            self.assertEqual(self.api_json(200, self.api.get(path + "/1"))["status"], "complete")

            with self.server.SessionLocal() as db:
                self.assertEqual([row.subject for row in db.query(self.server.Event)], ["new.exe"])
                self.assertEqual(db.query(self.server.ChildRequest).count(), 1)
            self.assertEqual(self.api_json(202, self.api.delete(path.replace("/purges", "/data"), headers=headers))["purge_epoch"], 1)
            job2 = self.api_json(202, self.api.delete(path.replace("/purges", "/data"), headers={**headers, "Idempotency-Key": str(uuid4())}))
            self.assertEqual(job2["purge_epoch"], 2)
            confirm = device.request("/devices/commands/result", method="POST",
                                     payload={"type": "ack", "command_id": command_id})
            self.assertEqual(confirm["type"], "ack_ok")
            self.assertEqual(self.api_json(200, self.api.get(path + "/2"))["pending_device_ids"],
                             job["pending_device_ids"])

    def test_remote_purge_migrates_existing_commands_and_receipts(self):
        from sqlalchemy.schema import CreateTable, CreateIndex

        with patch.dict(os.environ, {"COMMAND_HMAC_MASTER_KEY": secrets.token_hex(32)}):
            device = self.pair()
            issued = self.api_json(200, self.api.post(f"/devices/{device.device_id}/commands",
                                                      headers=self.csrf, json={"command_type": "unlock"}))
            queue = console.event_queue
            assert queue is not None
            record = queue.prepare("app_start", "migration.exe", policy_id=None)
            queue.enqueue(record)
            send_batch(device, queue, [record])
            table = self.server.DeviceCommand.__table__
            old_table = str(CreateTable(table).compile(self.server.engine)).replace(
                "CREATE TABLE device_commands", "CREATE TABLE device_commands_before_migration", 1,
            ).replace(", 'purge_events'", "")
            with closing(self.server.engine.raw_connection()) as conn, closing(conn.cursor()) as cursor:
                cursor.execute("BEGIN IMMEDIATE")
                cursor.execute(old_table)
                cursor.execute("INSERT INTO device_commands_before_migration SELECT * FROM device_commands")
                cursor.execute("DROP TABLE device_commands")
                cursor.execute("ALTER TABLE device_commands_before_migration RENAME TO device_commands")
                for index in table.indexes:
                    cursor.execute(str(CreateIndex(index).compile(self.server.engine)))
                cursor.execute("ALTER TABLE event_batch_receipts DROP COLUMN purge_epoch")
                conn.commit()
            for _ in range(2):
                self.server.migrate_activity_purge(self.server.engine)
            send_batch(device, queue, [record])
            with self.server.SessionLocal() as db:
                self.assertEqual(db.get(self.server.DeviceCommand, issued["id"]).command_type, "unlock")
                self.assertEqual(db.query(self.server.Event).count(), 1)
            controller = console.build_emergency_controller(device)
            path = f"/children/{device.child_id}/purges"
            self.api_json(202, self.api.delete(path.replace("/purges", "/data"), headers={**self.csrf, "Idempotency-Key": str(uuid4())}))
            self.assertIsNone(event_sync_epoch(device, queue, console.build_heartbeat_payload, controller))
            self.assertEqual(event_sync_epoch(device, queue, console.build_heartbeat_payload, controller), 1)

    def test_remote_purge_serializes_an_inflight_batch_in_both_orders(self):
        for purge_first in (False, True):
            with self.subTest(purge_first=purge_first):
                self.lab = self.lab.parent / f"agent-race-{purge_first}"
                device = self.pair()
                queue = console.event_queue
                assert queue is not None
                path = f"/children/{device.child_id}/purges"
                headers = {**self.csrf, "Idempotency-Key": str(uuid4())}
                token = {"Authorization": "Bearer " + device.refresh_access_token()}
                record = queue.prepare("blocked_app", "race.exe", policy_id=None)
                payload = {"purge_epoch": 0, "events": [{**record.event, "client_event_id": record.event_id}]}
                entered, competing, release = threading.Event(), threading.Event(), threading.Event()
                owner = self.server
                symbol = "request_activity_purge" if purge_first else "remember_event"
                original = getattr(owner, symbol)

                def hold_write_transaction(*args, **kwargs):
                    result = original(*args, **kwargs)
                    entered.set()
                    if not release.wait(4):
                        raise TimeoutError("Write transaction was not released")
                    return result

                def batch():
                    return self.api.post(BATCH_ENDPOINT, json=payload, headers=token)

                def purge():
                    return self.api.delete(path.replace("/purges", "/data"), headers=headers)

                def observe_competitor(_conn, _cursor, statement, *_args):
                    if entered.is_set() and statement == "BEGIN IMMEDIATE":
                        competing.set()

                first, second = (purge, batch) if purge_first else (batch, purge)
                sqlalchemy_event.listen(self.server.engine, "before_cursor_execute", observe_competitor)
                try:
                    with patch.object(owner, symbol, side_effect=hold_write_transaction), ThreadPoolExecutor(2) as pool:
                        a = pool.submit(first)
                        try:
                            self.assertTrue(entered.wait(3))
                            b = pool.submit(second)
                            self.assertTrue(competing.wait(3))
                        finally:
                            release.set()
                        self.assertEqual(a.result(timeout=5).status_code, 202 if purge_first else 201)
                        self.assertEqual(b.result(timeout=5).status_code, 409 if purge_first else 202)
                finally:
                    sqlalchemy_event.remove(self.server.engine, "before_cursor_execute", observe_competitor)
                with self.server.SessionLocal() as db:
                    self.assertEqual(db.query(self.server.Event).count(), 0)

    def test_remote_purge_rolls_back_local_delete_and_rejects_bad_or_stale_commands(self):
        with patch.dict(os.environ, {"COMMAND_HMAC_MASTER_KEY": secrets.token_hex(32)}):
            device = self.pair()
            queue = console.event_queue
            assert queue is not None and device.command_key is not None
            controller = console.build_emergency_controller(device)
            pending = queue.prepare("blocked_app", "pending.exe", policy_id=None)
            queue.enqueue(pending)

            def envelope(command_id, child_id, epoch):
                now = datetime.now(timezone.utc)
                message = {
                    "command_id": command_id, "device_id": device.device_id, "command_type": PURGE_COMMAND,
                    "payload": {"child_id": child_id, "purge_epoch": epoch},
                    "created_at": utc_text(now), "expires_at": utc_text(now + COMMAND_TTL),
                }
                return {**message, "signature": sign_command(message, device.command_key)}

            valid = envelope(1, device.child_id, 2)
            self.assertEqual(controller.process({**valid, "signature": "0" * 64}).reason, "invalid_signature")
            self.assertEqual(controller.process(envelope(2, device.child_id + 1, 2)).reason, "rejected")
            with closing(sqlite3.connect(queue.path)) as db, db:
                db.execute("""CREATE TRIGGER fail_purge BEFORE INSERT ON event_queue_epoch
                           BEGIN SELECT RAISE(ABORT, 'lab error'); END""")
            self.assertEqual(controller.process(valid).reason, "temporary_failure")
            self.assertEqual(queue.read_pending(), [pending])
            self.assertEqual(queue.current_epoch(), 0)
            with closing(sqlite3.connect(queue.path)) as db, db:
                db.execute("DROP TRIGGER fail_purge")
            self.assertIsNone(controller.process(valid).reason)
            fresh = queue.prepare("app_start", "fresh.exe", policy_id=None)
            queue.enqueue(fresh)
            self.assertIsNone(controller.process(envelope(3, device.child_id, 1)).reason)
            self.assertIsNone(controller.process(valid).reason)
            self.assertEqual(queue.current_epoch(), 2)
            self.assertEqual(queue.read_pending(), [fresh])

    def test_offline_then_batch_lost_ack_restart_and_local_retention(self):
        device = self.pair()
        queue = EventQueue(console.counter_store.db_path, device.device_id, device.child_id)
        now = datetime.now(timezone.utc)
        first = queue.prepare("blocked_app", "lab.exe", policy_id=None)
        first = replace(first, event={**first.event, "ts": (now - timedelta(days=91)).isoformat()})
        queue.enqueue(first)
        with patch.object(http_client._opener, "open", side_effect=URLError("offline")):
            with self.assertRaises(URLError):
                send_batch(device, queue, queue.read_pending())
        self.assertEqual(queue.purge_expired(now=now), 0)
        self.assertEqual(queue.read_pending(), [first])
        with self.server.SessionLocal() as db:
            self.assertEqual(db.query(self.server.Event).count(), 0)

        def lose_ack(request, *, timeout):
            response = self.asgi_open(request, timeout=timeout)
            if request.full_url.endswith(BATCH_ENDPOINT):
                response.close()
                raise URLError("ACK lost after Server commit")
            return response

        with patch.object(http_client._opener, "open", side_effect=lose_ack):
            with self.assertRaises(URLError):
                send_batch(device, queue, queue.read_pending())
        self.assertEqual(queue.purge_expired(now=now), 0)  # Server commit without a received ACK.
        console.initialize_state(self.lab, DeviceClient.load(self.lab, self.key.encode()))
        restarted = EventQueue(queue.path, device.device_id, device.child_id)
        self.assertEqual(restarted.read_pending(), [first])
        second = restarted.prepare("quota_warning", "5m", policy_id=None)
        restarted.enqueue(second)
        send_batch(device, restarted, restarted.read_pending())
        self.assertEqual(EventQueue(queue.path, device.device_id, device.child_id).read_pending(), [])
        self.assertEqual(restarted.purge_expired(now=now), 1)
        # A replay after local purge reaches the Server receipt and Agent tombstone.
        send_batch(device, restarted, [first])
        with closing(sqlite3.connect(queue.path)) as db:
            self.assertEqual(db.execute("SELECT event_id FROM event_queue").fetchall(), [(second.event_id,)])
            self.assertEqual(db.execute("SELECT event_id FROM event_purge_receipts").fetchall(), [(first.event_id,)])
        with self.server.SessionLocal() as db:
            self.assertEqual(db.query(self.server.Event).count(), 2)

    def test_batch_conflict_rolls_back_new_event_and_receipt(self):
        device = self.pair()
        queue = EventQueue(console.counter_store.db_path, device.device_id, device.child_id)
        old = queue.prepare("blocked_app", "lab.exe", policy_id=None)
        new = queue.prepare("quota_warning", "5m", policy_id=None)
        queue.enqueue(old)
        send_batch(device, queue, [old])
        queue.enqueue(new)
        payload = {
            "events": [
                {**new.event, "client_event_id": new.event_id},
                {**old.event, "client_event_id": old.event_id, "subject": "changed.exe"},
            ],
        }
        with self.assertRaises(HTTPError) as exc:
            device.request(BATCH_ENDPOINT, method="POST", payload=payload)
        self.assertEqual(exc.exception.code, 409)
        with self.server.SessionLocal() as db:
            self.assertEqual(db.query(self.server.Event).count(), 1)
        self.assertEqual(queue.read_pending(), [new])
        # Retrying the new UUID alone proves the aborted receipt was rolled back too.
        send_batch(device, queue, [new])
        with self.server.SessionLocal() as db:
            self.assertEqual(db.query(self.server.Event).count(), 2)

    def test_batch_rejects_wrong_device_child_and_epoch_without_inserting(self):
        device = self.pair()
        queue = EventQueue(console.counter_store.db_path, device.device_id, device.child_id)
        event = queue.prepare("locked", "session_locked", policy_id=None)
        for status, epoch, fields in (
            (403, 0, {"device_id": device.device_id + 1}),
            (403, 0, {"child_id": device.child_id + 1}),
            (422, -1, {}),
        ):
            with self.subTest(status=status, fields=fields), self.assertRaises(HTTPError) as exc:
                device.request(BATCH_ENDPOINT, method="POST", payload={
                    "purge_epoch": epoch,
                    "events": [{**event.event, **fields, "client_event_id": event.event_id}],
                })
            self.assertEqual(exc.exception.code, status)
        with self.server.SessionLocal() as db:
            self.assertEqual(db.query(self.server.Event).count(), 0)

    def test_t08_time_request_event_atomic_retry_and_privacy(self):
        device = self.pair()
        key = str(uuid4())
        tray_request = {"request_key": key, "minutes": 15, "note": "Fixture private text"}

        def lose_response(request, *, timeout):
            response = self.asgi_open(request, timeout=timeout)
            if request.full_url.endswith("/devices/requests"):
                response.close()
                raise URLError("response lost after commit")
            return response

        with patch.object(http_client._opener, "open", side_effect=lose_response):
            lost = console.forward_time_request(device, tray_request)
        self.assertEqual(lost["error"]["retryable"], True)
        retried = console.forward_time_request(device, tray_request)
        self.assertEqual(retried, console.forward_time_request(device, tray_request))
        self.assertTrue(retried["ok"])
        conflict = console.forward_time_request(device, {**tray_request, "minutes": 30})
        self.assertFalse(conflict["error"]["retryable"])
        with self.server.SessionLocal() as db:
            req = db.query(self.server.ChildRequest).one()
            event = db.query(self.server.Event).one()
            self.assertEqual(req.id, retried["data"]["id"])
            self.assertEqual(req.reason, tray_request["note"])
            self.assertEqual((event.type, event.subject, event.duration_sec), ("unlock_request", "quota_daily", 0))
            self.assertEqual((event.device_id, event.child_id, event.ts), (req.device_id, req.child_id, req.created_at))
            # BUG-12: only one pending extra_time request is permitted per device at a time.
            pending_blocked = console.forward_time_request(device, {**tray_request, "request_key": str(uuid4())})
            self.assertEqual(
                pending_blocked,
                {"ok": False, "error": {"code": "pending_time_request_exists", "retryable": False}},
            )
            # Review (reject) request #1 so the subsequent SQLite rollback test reaches event insertion.
            self.api_json(200, self.api.post(
                f"/requests/{retried['data']['id']}/review", headers=self.csrf,
                json={"decision": "reject", "review_note": "QA reset"},
            ))
            db.connection().exec_driver_sql("""
                CREATE TRIGGER fail_unlock_event BEFORE INSERT ON events WHEN NEW.type = 'unlock_request'
                BEGIN SELECT RAISE(ABORT, 'fixture'); END
            """)
            db.commit()
        retry_after_rollback = {**tray_request, "request_key": str(uuid4())}
        with self.assertRaises(IntegrityError):
            console.forward_time_request(device, retry_after_rollback)
        with self.server.SessionLocal() as db:
            self.assertEqual(db.query(self.server.ChildRequestReceipt).count(), 1)
            self.assertEqual(db.query(self.server.ChildRequest).count(), 1)
            self.assertEqual(db.query(self.server.Event).count(), 1)
            db.connection().exec_driver_sql("DROP TRIGGER fail_unlock_event")
            db.commit()
        self.assertTrue(console.forward_time_request(device, retry_after_rollback)["ok"])
        queue = EventQueue(console.counter_store.db_path, device.device_id, device.child_id)
        self.assertEqual(queue.read_pending(), [])  # Server-origin Event is never enqueued by the Agent.
        fake = queue.prepare("unlock_request", "quota_daily", policy_id=None)
        for upload in (
            lambda: device.request("/events", method="POST", payload=fake.event),
            lambda: send_batch(device, queue, [fake]),
        ):
            with self.assertRaises(HTTPError) as exc:
                upload()
            self.assertEqual(exc.exception.code, 422)

    def test_t08_rate_limit_keeps_retry_available_and_does_not_log_false_positive(self):
        device = self.pair()
        args = {"method": "POST", "payload": {"request_type": "extra_time", "requested_minutes": 15}}
        keys = [str(uuid4()) for _ in range(10)]
        results = []
        for key in keys:
            created = device.request("/devices/requests", idempotency_key=key, **args)
            results.append(created)
            # Reject each request after creation so BUG-12 allows testing the 10/min rate limit.
            self.api_json(200, self.api.post(
                f"/requests/{created['id']}/review", headers=self.csrf,
                json={"decision": "reject", "review_note": "QA rate-limit setup"},
            ))
        with self.assertRaises(HTTPError) as exc:
            device.request("/devices/requests", idempotency_key=str(uuid4()), **args)
        self.assertEqual(exc.exception.code, 429)
        replayed = device.request("/devices/requests", idempotency_key=keys[0], **args)
        self.assertEqual(replayed["id"], results[0]["id"])
        self.assertEqual(replayed["status"], "rejected")
        device.request("/devices/requests", method="POST", payload={
            "request_type": "unblock_mistake", "target": "a.example.com",
        })
        with self.server.SessionLocal() as db:
            self.assertEqual(db.query(self.server.ChildRequest).count(), 11)
            self.assertEqual(db.query(self.server.Event).filter_by(type="unlock_request").count(), 10)

    def test_policy_key_required_and_legacy_app_signature(self):
        with patch.dict(os.environ):
            os.environ.pop("POLICY_HMAC_SECRET", None)
            for value in (None, " ", "short"):
                if value is not None:
                    os.environ["POLICY_HMAC_SECRET"] = value
                with self.assertRaisesRegex(RuntimeError, "POLICY_HMAC_SECRET"):
                    with TestClient(self.server.app):
                        pass
        device = self.pair()
        path = f"/children/{device.child_id}/policy"
        original = self.api_json(200, self.api.get(path))
        content = original["content"]
        rule = {"rule_id":"legacy", "process_name":"lab.exe", "set_by":"parent:1"}
        content["app_rules"] = [rule]
        legacy = dict(original, signature=self.server.sign_policy(content, original["version"]))
        wire = self.server.PolicyDetailResponse.model_validate(legacy).model_dump(exclude_unset=True)
        self.assertNotIn("action", wire["content"]["app_rules"][0])
        self.assertEqual(device.verify_policy(wire)["content"]["app_rules"][0]["action"], "block")
        rule["action"] = "allow"
        self.api_json(200, self.api.put(path, headers=self.csrf, json={"content":content}))
        signed = device.request("/devices/policy")
        self.assertEqual(device.verify_policy(signed)["content"]["app_rules"][0]["action"], "allow")
        signed["content"]["app_rules"][0]["action"] = "block"
        with self.assertRaises(ValueError):
            device.verify_policy(signed)
        rule["action"] = "skip"
        self.assertEqual(self.api.put(path, headers=self.csrf, json={"content":content}).status_code, 422)

    def test_family_https_session_and_revocation(self):
        account = {"username": "test-" + secrets.token_hex(4), "password": secrets.token_hex(16)}
        self.api_json(201, self.api.post("/parents", json=account))
        login = self.api.post("https://127.0.0.1/auth/login", json=account)
        self.assertIn("secure", login.headers["set-cookie"].lower())
        csrf = {"X-CSRF-Token": login.json()["csrf_token"]}
        self.api_json(200, self.api.post("https://127.0.0.1/auth/logout", headers=csrf))
        self.assertEqual(self.api.get("https://127.0.0.1/family/devices").status_code, 401)
        device = self.pair()
        before = self.api_json(200, self.api.get("/family/devices"))
        self.assertEqual(before["children"], [{"id": device.child_id, "name": "T04 lab", "age": None}])
        self.assertEqual(len(before["items"]), 1)
        self.api_json(200, self.api.post(f"/devices/{device.device_id}/revoke", headers=self.csrf))
        after = self.api_json(200, self.api.get("/family/devices"))
        self.assertEqual(after, {"items": [], "children": before["children"]})

    def test_family_budget_and_reward_roundtrip(self):
        with patch.dict(os.environ, {"COMMAND_HMAC_MASTER_KEY": secrets.token_hex(32)}):
            device = self.pair()
            child = f"/children/{device.child_id}"
            path = f"{child}/devices/{device.device_id}/rewards"
            self.assertIn("Giao nhiệm vụ", self.api.get("/family").text)
            self.assertEqual(self.api.get("/family/devices").json()["items"][0]["device_id"], device.device_id)
            original = self.api_json(200, self.api.get(child + "/policy"))
            self.assertNotIn("app_budgets", original["content"])
            groups = [
                {"group_id": "study", "limit_minutes": None, "apps": [{"process_name": "learn.exe"}]},
                {"group_id": "game", "limit_minutes": 1, "apps": [{"process_name": "play.exe"}]},
            ]
            content = dict(original["content"], app_budgets=groups, schedule=[[1]*48 for _ in range(7)])
            def update(data, version):
                return self.api.put(child + "/policy", headers=self.csrf,
                                    json={"content": data, "expected_version": version})
            self.assertEqual(update(dict(content, app_budgets=groups*2), 1).status_code, 422)
            self.api_json(200, update(content, 1))
            self.assertEqual(update(content, 1).status_code, 409)
            legacy = self.api_json(200, update({k:v for k,v in content.items() if k != "app_budgets"}, 2))
            self.assertEqual(legacy["content"]["app_budgets"], groups)
            ctrl = console.build_emergency_controller(device)
            console.sync_policy_once(device, ctrl)
            self.tick_counter()
            budgets = console.build_status_data()["app_budgets"]
            self.assertIsNone(budgets["study"]["limit_seconds"])
            self.assertEqual(budgets["game"]["remaining_seconds"], 60)
            console.sync_policy_once(device, ctrl)
            snapshot = self.api_json(200, self.api.get(path))["snapshot"]
            self.assertEqual(snapshot["version"], 3)
            self.assertEqual(set(snapshot["usage"]), {"day", "study", "game"})
            from agent.ogk_agent.app_control.controller import AppController
            with patch.object(sys, "path", [str(ROOT / "tests/agent"), *sys.path]):
                from test_app_control import sleeping_lab
            groups[1]["limit_minutes"] = 0
            self.api_json(200, update(content, 3))
            controller = AppController()
            with (sleeping_lab("play.exe") as (_, game, child_proc),
                  sleeping_lab("learn.exe") as (_, study, book),
                  patch.object(console, "app_controller", controller)):
                console.sync_policy_once(device, ctrl)
                self.tick_counter()
                controller.scan_once([game, study])
                self.assertEqual(child_proc.wait(timeout=3), 1)
                block = console.build_status_data()["last_block"]
                self.assertEqual((block["subject"], block["blocked_reason"]), ("play.exe", "app_budget_exhausted"))
                self.assertIsNone(book.poll())
                self.assertFalse(console.counter.exhausted)

            body = {"title": "Đọc sách", "reward_min": 15}
            self.assertEqual(self.api.post(path, json=body).status_code, 403)
            self.assertEqual(self.api.post(child + "/devices/999/rewards", headers=self.csrf,
                                           json=body).status_code, 404)
            task = self.api_json(201, self.api.post(path, headers=self.csrf, json=body))["id"]
            approve = path + "/" + task + "/approve"
            self.assertEqual(self.api.post(approve, headers=self.csrf).status_code, 409)
            def tray_status():
                return console.forward_tray_data(device, {"type":"get_rewards"})["data"]["reward_tasks"][0]
            self.assertEqual(tray_status()["id"], task)
            for _ in range(2):
                self.assertTrue(console.forward_tray_data(device, {"type":"complete_reward","task_id":task})["ok"])
            self.assertEqual(tray_status()["status"], "submitted")
            with patch.object(self.server, "queue_command", side_effect=RuntimeError("abort")):
                with self.assertRaises(RuntimeError):
                    self.api.post(approve, headers=self.csrf)
            self.assertEqual(tray_status()["status"], "submitted")
            with ThreadPoolExecutor(max_workers=2) as pool:
                ids = list(pool.map(lambda _: self.api_json(200, self.api.post(
                    approve, headers=self.csrf))["command_id"], range(2)))
            self.assertEqual(ids[0], ids[1])
            self.assertEqual(tray_status()["status"], "approved")
            console.sync_policy_once(device, ctrl)
            self.assertEqual(self.api_json(200, self.api.get(path))["reward_tasks"][0]["status"], "acked")
            console.initialize_state(self.lab, device)
            self.assertEqual(console.counter.bonus_seconds, 900)
            with closing(sqlite3.connect(console.counter_store.db_path)) as db:
                self.assertEqual(db.execute("SELECT reward_id, minutes FROM applied_rewards").fetchall(), [(task, 15)])

    def test_app_policy_api_signature_cache_and_worker_ipc(self):
        from agent.ogk_agent.app_control.controller import AppController
        device = self.pair()
        # Existing v1 has no app_rules. Response serialization must not alter its HMAC.
        legacy = device.request("/devices/policy")
        self.assertNotIn("app_rules", legacy["content"])
        device.verify_policy(legacy)
        content = {"daily_quota_minutes": {"weekday": 30, "weekend": 30},
                   "grace_period_sec": 0, "schedule": [[1] * 48 for _ in range(7)],
                   "app_rules": [{"rule_id": "app-demo", "process_name": "lab.exe", "set_by": "spoofed"}]}
        updated = self.api_json(200, self.api.put(
            f"/children/{device.child_id}/policy", headers=self.csrf, json={"content": content},
        ))
        self.assertEqual(updated["content"]["app_rules"][0]["set_by"], "parent:1")
        console.sync_policy_once(device)
        self.tick_counter()
        self.assertEqual(console.active_policy["version"], 2)
        self.assertEqual(console.policy_content["app_rules"][0]["rule_id"], "app-demo")
        tampered = deepcopy(updated)
        tampered["content"]["app_rules"][0]["process_name"] = "tampered.exe"
        with self.assertRaises(ValueError):
            device.verify_policy(tampered)
        console.initialize_state(self.lab, device)
        controller = AppController(terminate=lambda identity: "terminated")
        # Real worker obtains rules from the verified cached Policy; no process may be killed by this test.
        with patch.object(console, "app_controller", controller), \
             patch.object(controller, "scan_once") as scan, \
             patch.object(console.stop_event, "wait", return_value=True):
            console.run_app_control()
            scan.assert_called_once()
            self.assertEqual(console.build_status_data()["app_control"]["rule_count"], 1)
        for rules in ([{"rule_id": "bad", "sha256": "x", "set_by": "parent:1"}],
                      [{"rule_id": "bad", "process_name": "*.exe", "set_by": "parent:1"}]):
            invalid = {**content, "app_rules": rules}
            self.assertEqual(self.api.put(f"/children/{device.child_id}/policy", headers=self.csrf,
                                         json={"content": invalid}).status_code, 422)
        # Removing rules is a normal signed Policy update.
        removed = self.api_json(200, self.api.put(
            f"/children/{device.child_id}/policy", headers=self.csrf,
            json={"content": {**content, "app_rules": []}},
        ))
        self.assertEqual(device.verify_policy(removed)["content"]["app_rules"], [])

    def test_t07_agent_lifecycle_with_dns_apps_signed_ws_and_tray(self):
        """Real Agent/T08/SQLite/lab process; ASGI WS and in-memory IPC replace blocked transports."""
        from agent.ogk_agent.dns.runtime import DnsSettings
        from agent.ogk_agent.network.ws_client import DeviceWebSocketClient
        import dns.message
        import dns.rcode
        import hashlib
        with patch.object(sys, "path", [str(ROOT / "tests/agent"), *sys.path]):
            from test_app_control import sleeping_lab
        inbox = Queue()
        stop, ws_gate = threading.Event(), threading.Event()
        errors = []
        class Connection:
            def __init__(self):
                self.done = threading.Event()
                self.response = None
            def poll(self, timeout):
                return True
            def recv_bytes(self, limit):
                return json.dumps({"type": "get_status", "activity": {
                    "idle_seconds": 0, "is_locked": False, "icon_ready": True}}).encode()
            def send_bytes(self, raw):
                self.response = json.loads(raw)["data"]
                self.done.set()
            def close(self):
                pass
        listener = SimpleNamespace(accept=inbox.get, close=Mock())
        def ipc():
            connection = Connection()
            inbox.put(connection)
            if not connection.done.wait(3):
                raise TimeoutError("Lab IPC transport timed out")
            return connection.response
        def until(check, timeout=5):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if errors:
                    raise AssertionError(errors)
                if check():
                    return
                time.sleep(0.03)
            self.fail("Agent integration condition timed out")
        def asgi_ws(client, event):
            while not ws_gate.wait(0.05):
                if event.is_set():
                    return
            with self.api.websocket_connect("/ws/device", headers={
                "Authorization": f"Bearer {client._device.get_access_token()}"},
            ) as ws:
                client._set_state("connected")
                for _ in range(3):
                    client._handle_message(SimpleNamespace(send=ws.send_text), ws.receive_json())
                    client._handle_message(SimpleNamespace(send=ws.send_text), ws.receive_json())
                event.wait(5)
            client._set_state("stopped")
        with patch.dict(os.environ, {"COMMAND_HMAC_MASTER_KEY": secrets.token_hex(32)}), sleeping_lab() as (exe, process, child):
            device = self.pair()
            device.request("/devices/policy")  # T05 lazily creates the initial v1 Policy.
            updated = self.api_json(200, self.api.put(f"/children/{device.child_id}/policy", headers=self.csrf,
                json={"content": {"daily_quota_minutes": {"weekday": 3, "weekend": 3}, "grace_period_sec": 0,
                    "schedule": [[1] * 48 for _ in range(7)], "app_rules": [{"rule_id": "app-live",
                    "sha256": hashlib.sha256(exe.read_bytes()).hexdigest(), "set_by": "untrusted"}],
                    "dns_rules": {"blacklist": [{"domain": "blocked.example", "rule_id": "dns-live", "set_by": "untrusted"}]}}}))
            self.assertEqual(updated["version"], 2)
            def run():
                try:
                    console.run_agent(use_tray_activity=True, data_dir=self.lab,
                                      dns_config=DnsSettings(enabled=True, upstream="1.1.1.1", port=0))
                except BaseException as error:
                    errors.append(error)
            with patch.dict(os.environ, {"OGK_POLICY_HMAC_SECRET": self.key}), \
                 patch.object(console, "stop_event", stop), patch.object(console, "Listener", return_value=listener), \
                 patch.object(console, "dns_runtime", None), patch.object(console, "app_controller", None), \
                 patch.object(console, "is_session_locked", return_value=True), \
                 patch.object(console, "lock_workstation", side_effect=AssertionError("Service must not lock desktop")), \
                 patch.object(console, "wake_ipc", side_effect=lambda: inbox.put(Connection())), \
                 patch.object(DeviceWebSocketClient, "run_forever", new=asgi_ws), \
                 patch("agent.ogk_agent.app_control.controller.psutil.process_iter", return_value=[process]):
                worker = threading.Thread(target=run, name="lab-agent", daemon=True)
                worker.start()
                try:
                    until(lambda: ipc()["policy_version"] == 2)
                    until(lambda: ipc()["dns_control"]["policy_version"] == 2)
                    self.assertEqual(child.wait(timeout=3), 1)
                    ws_gate.set()
                    until(lambda: ipc()["network"]["websocket"] == "connected")
                    # In-memory lab transport has no WTS session; mock WTS boundary only (does NOT prove real OS desktop lock).
                    console.verified_session = 7
                    for kind in ("lock", "unlock", "add_time"):
                        started = time.monotonic()
                        issued = self.api_json(200, self.api.post(f"/devices/{device.device_id}/commands",
                            headers=self.csrf, json={"command_type": kind}))
                        def applied():
                            data = ipc()
                            if kind == "lock":
                                return data["blocked_reason"] == "emergency_lock" and data["lock_requested"]
                            if kind == "unlock":
                                return data["blocked_reason"] is None and not data["lock_requested"]
                            return data["quota_seconds"] == 1080 and data["remaining_seconds"] > 900
                        until(applied)
                        self.assertLess(time.monotonic() - started, 5)
                        def acked():
                            with self.server.SessionLocal() as db:
                                return db.get(importlib.import_module("models").DeviceCommand, issued["id"]).status == "acked"
                        until(acked)
                    runtime = console.dns_runtime
                    assert runtime is not None
                    reply = runtime._handle(dns.message.make_query("a.blocked.example", "A"))
                    # BUG-02: Blocked domains return fast NXDOMAIN.
                    self.assertEqual(reply.rcode(), dns.rcode.NXDOMAIN)
                    data = ipc()
                    self.assertEqual(data["last_block"]["rule_id"], "dns-live")
                    self.assertEqual(data["last_block"]["set_by"], "parent:1")
                    self.assertIn("danh sách chặn", block_event_text(data))
                    self.assertIn("Bố/Mẹ", block_event_text(data))
                    self.assertEqual(agent_status_text(data)[1], "Em còn thời gian sử dụng máy.")
                    self.assertEqual(data["app_control"]["last_event"]["rule_id"], "app-live")
                finally:
                    console.verified_session = None
                    stop.set()
                    inbox.put(Connection())
                    worker.join(timeout=10)
                self.assertFalse(worker.is_alive())
                self.assertEqual(errors, [])
                assert console.dns_runtime is not None
                self.assertEqual(console.dns_runtime.status()["state"], "stopped")
            console.initialize_state(self.lab, device)
            self.assertEqual(console.counter.bonus_seconds, 900)
            self.assertEqual(console.policy_content["dns_rules"]["blacklist"][0]["rule_id"], "dns-live")

    def test_enroll_refresh_initial_update_restart_and_offline(self):
        device = self.pair()
        with console.state_lock:
            console.counter.update(17.9, active=True)
        self.assertEqual(console.active_policy["version"], 1)
        self.assertEqual(console.build_heartbeat_payload()["policy_version"], 0)

        console.sync_policy_once(device)
        self.assertIn(("/devices/heartbeat", 401, {
            "status": "locked", "policy_version": 0, "quota_used_sec": 17,
        }), self.requests)
        self.assertIn(("/devices/refresh", 200, None), self.requests)
        self.assertIn(("/devices/heartbeat", 200, {
            "status": "locked", "policy_version": 0, "quota_used_sec": 17,
        }), self.requests)
        self.assertIn(("/devices/policy", 200, None), self.requests)
        self.tick_counter()
        self.assertEqual(console.active_policy["version"], 1)
        self.assertEqual(console.build_status_data()["policy_source"], "server")
        self.assertEqual(console.policy_content["weekend_seconds"], 180 * 60)
        self.assertIs(console.policy_content["schedule"][0][0], False)
        self.assertIs(console.policy_content["schedule"][0][12], True)
        version_one = console.counter_store.load_policy()

        result = self.api_json(200, self.api.put(
            f"/children/{device.child_id}/policy", headers=self.csrf,
            json={"content": {"daily_quota_minutes": {"weekday": 30, "weekend": 30},
                              "grace_period_sec": 42, "schedule": [[1] * 48 for _ in range(7)]}},
        ))
        self.assertEqual(result["version"], 2)
        console.sync_policy_once(device)
        self.assertIn(("/devices/heartbeat", 200, {
            "status": "locked", "manual_locked": False, "policy_version": 1, "quota_used_sec": 17, "bonus_sec": 0,
        }), self.requests)
        self.assertEqual(console.pending_policy["version"], 2)
        self.assertFalse(console.submit_policy(result))
        self.tick_counter()
        self.assertFalse(console.submit_policy(version_one))
        self.assertEqual(console.counter.used_seconds, 17.9)
        self.assertEqual(console.grace_period.duration_seconds, 42)
        self.assertEqual(console.IDLE_TIMEOUT_SECONDS, 300)
        status = console.build_status_data()
        self.assertEqual(status["policy_version"], 2)
        self.assertEqual(status["remaining_seconds"], 1782.1)
        self.assertIn("1782/1800", agent_status_text(status)[0])
        self.assertIn("v2", agent_status_text(status)[0])
        self.assertEqual(console.counter_store.load_policy(), result)

        reloaded = DeviceClient.load(self.lab, self.key.encode())
        console.initialize_state(self.lab, reloaded)
        self.assertEqual(console.build_status_data()["remaining_seconds"], 1782.1)
        self.requests.clear()
        console.sync_policy_once(reloaded)
        self.assertEqual(self.requests, [("/devices/heartbeat", 200, {
            "status": "online", "manual_locked": False, "policy_version": 2, "quota_used_sec": 17, "bonus_sec": 0,
        }), ("/devices/policy", 200, None)])

        with patch.object(http_client._opener, "open", side_effect=URLError("network unavailable")), \
             patch.object(console.stop_event, "wait", return_value=True):
            console.run_heartbeat(reloaded)
        self.assertEqual(console.active_policy["version"], 2)
        self.assertEqual(console.counter.used_seconds, 17.9)

        for updates in ({"child_id": device.child_id + 1}, {"device_id": device.device_id + 1}):
            new_pairing = {**reloaded._pairing, **updates}
            console.initialize_state(self.lab, DeviceClient(reloaded._path, new_pairing, self.key.encode()))
            self.assertEqual(console.counter.used_seconds, 0)
            self.assertEqual(console.build_status_data()["policy_source"], "demo")
            self.assertEqual(console.build_heartbeat_payload()["policy_version"], 0)
        console.initialize_state(self.lab, reloaded)
        self.assertEqual(console.active_policy["version"], 2)

    def test_reject_tampered_policy_wrong_child_stale_policy_and_cache(self):
        device = self.pair()
        console.sync_policy_once(device)
        self.tick_counter()
        saved = console.counter_store.load_policy()
        self.assertFalse(console.submit_policy(saved))

        bad_signature = {**saved, "version": 2, "signature": "0" * 64}
        with self.assertRaisesRegex(ValueError, "signature"):
            console.submit_policy(bad_signature)
        with self.assertRaisesRegex(ValueError, "child"):
            console.submit_policy({**saved, "child_id": device.child_id + 1})
        broken = deepcopy(saved)
        broken["version"] = 2
        broken["content"]["schedule"][5][1] = True
        broken["signature"] = self.server.sign_policy(broken["content"], 2)
        with self.assertRaisesRegex(ValueError, "schedule"):
            console.submit_policy(broken)

        self.api_json(200, self.api.put(
            f"/children/{device.child_id}/policy", headers=self.csrf, json={"content": saved["content"]},
        ))
        with self.server.SessionLocal() as db:
            policy_row = db.query(self.server.Policy).filter_by(child_id=device.child_id).one()
            policy_row.signature = "0" * 64
            db.commit()
        with self.assertRaisesRegex(ValueError, "signature"):
            console.sync_policy_once(device)
        self.assertIsNone(console.pending_policy)
        self.assertEqual(console.active_policy["version"], 1)
        self.assertEqual(console.counter_store.load_policy(), saved)

        with closing(sqlite3.connect(console.counter_store.db_path)) as db:
            db.execute("UPDATE policy_state SET policy_json = ?", (json.dumps(bad_signature),))
            db.commit()
        console.initialize_state(self.lab, device)
        self.assertEqual(console.build_status_data()["blocked_reason"], "policy_unconfirmed")


if __name__ == "__main__":
    unittest.main()
