"""Exercise the real T05 app over ASGI, with isolated Server and Agent databases."""

from contextlib import ExitStack, closing, contextmanager
from copy import deepcopy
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

from fastapi.testclient import TestClient

from agent.ogk_agent.network import http_client
from agent.ogk_agent.network.device_client import DeviceClient, enroll
from agent.ogk_agent.service import console
from agent.ogk_agent.tray.tray_ui import agent_status_text


ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://127.0.0.1"


@contextmanager
def server_app(folder: Path, key: str):
    modules = ("main", "database", "models", "schemas", "command_delivery")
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
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT, prefix=".ogk-t05-")))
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
            raise HTTPError(request.full_url, response.status_code, response.reason_phrase, None, None)
        return BytesIO(response.content)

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
                    self.assertEqual(reply.rcode(), dns.rcode.REFUSED)
                    data = ipc()
                    self.assertEqual(data["last_block"]["rule_id"], "dns-live")
                    self.assertEqual(data["last_block"]["set_by"], "parent:1")
                    self.assertIn("dns-live", agent_status_text(data)[1])
                    self.assertEqual(data["app_control"]["last_event"]["rule_id"], "app-live")
                finally:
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
            "status": "online", "policy_version": 0, "quota_used_sec": 17,
        }), self.requests)
        self.assertIn(("/devices/refresh", 200, None), self.requests)
        self.assertIn(("/devices/heartbeat", 200, {
            "status": "online", "policy_version": 0, "quota_used_sec": 17,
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
            "status": "locked", "policy_version": 1, "quota_used_sec": 17,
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
            "status": "online", "policy_version": 2, "quota_used_sec": 17,
        })])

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
        with self.assertRaisesRegex(ValueError, "signature"):
            console.initialize_state(self.lab, device)


if __name__ == "__main__":
    unittest.main()
