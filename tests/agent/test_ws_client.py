"""Unit tests for T07 WebSocket client helpers, auth refresh, and reconnect behavior."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from websockets.exceptions import ConnectionClosedError, InvalidStatus, InvalidStatusCode
from websockets.frames import Close
from websockets.http11 import Response

from agent.ogk_agent.network.device_client import DeviceClient
from agent.ogk_agent.network.ws_client import (
    MAX_WS_MESSAGE_BYTES,
    DeviceWebSocketClient,
    build_ws_headers,
    compute_reconnect_delay,
    is_auth_rejection,
    parse_server_message,
)
from agent.ogk_agent.service.config import PROJECT_ROOT


class FakeWebSocket:
    def __init__(self, incoming: list[object], *, close_on_empty: bool = False) -> None:
        self._incoming = list(incoming)
        self._close_on_empty = close_on_empty
        self.sent: list[dict] = []
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.closed = True
        return False

    def recv(self, timeout: float | None = None):
        if self._incoming:
            item = self._incoming.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        if self._close_on_empty:
            raise ConnectionClosedError(Close(1000, "done"), None)
        raise TimeoutError()

    def send(self, data: str) -> None:
        self.sent.append(json.loads(data))


class FakeDevice:
    def __init__(self, origin: str = "http://127.0.0.1:8000", token: str = "tok-1") -> None:
        self.device_id = 7
        self.child_id = 3
        self._origin = origin
        self.token = token
        self.refresh_calls: list[str | None] = []
        self.refresh_behavior = None

    def websocket_url(self, endpoint: str = "/ws/device") -> str:
        scheme = "wss" if self._origin.startswith("https://") else "ws"
        return f"{scheme}://{self._origin.split('://', 1)[1]}{endpoint}"

    def get_access_token(self) -> str:
        return self.token

    def refresh_access_token(self, *, failed_token: str | None = None) -> str:
        self.refresh_calls.append(failed_token)
        if self.refresh_behavior is not None:
            return self.refresh_behavior(failed_token)
        self.token = f"tok-{len(self.refresh_calls) + 1}"
        return self.token


class WebSocketHelpersTests(unittest.TestCase):
    def test_device_client_websocket_url_and_concurrent_refresh(self):
        with tempfile.TemporaryDirectory(prefix=".ogk-ws-dc-", dir=PROJECT_ROOT) as folder:
            pairing = {
                "origin": "https://guard.example",
                "device_id": 2,
                "child_id": 5,
                "access_token": "expired-token",
                "refresh_token": "refresh-1",
            }
            client = DeviceClient(Path(folder) / "device-pairing.dpapi", pairing, b"policy-secret")
            self.assertEqual(client.websocket_url(), "wss://guard.example/ws/device")
            loopback = DeviceClient(
                Path(folder) / "loop.dpapi", {**pairing, "origin": "http://127.0.0.1:8000"}, b"policy-secret"
            )
            self.assertEqual(loopback.websocket_url(), "ws://127.0.0.1:8000/ws/device")
            with self.assertRaises(ValueError):
                client.websocket_url("ws/device")

            refresh_count = 0
            barrier = threading.Barrier(2)

            def fake_request_json(url, method="GET", payload=None, access_token=None):
                nonlocal refresh_count
                refresh_count += 1
                self.assertEqual(payload, {"refresh_token": "refresh-1"})
                return {
                    "token_type": "Bearer",
                    "access_token": "fresh-token",
                    "refresh_token": "refresh-2",
                }

            with patch("agent.ogk_agent.network.device_client.request_json", side_effect=fake_request_json), \
                 patch("agent.ogk_agent.network.device_client._save_pairing"):
                results = []

                def worker():
                    barrier.wait()
                    results.append(client.refresh_access_token(failed_token="expired-token"))

                t1 = threading.Thread(target=worker)
                t2 = threading.Thread(target=worker)
                t1.start()
                t2.start()
                t1.join(timeout=3)
                t2.join(timeout=3)

            self.assertEqual(refresh_count, 1)
            self.assertEqual(results, ["fresh-token", "fresh-token"])
            self.assertEqual(client.get_access_token(), "fresh-token")

    def test_headers_and_message_validation(self):
        self.assertEqual(build_ws_headers("abc"), {"Authorization": "Bearer abc"})
        with self.assertRaises(ValueError):
            build_ws_headers("  ")

        cmd = parse_server_message(
            json.dumps({
                "type": "command",
                "command_id": 12,
                "command_type": "add_time",
                "payload": {"minutes": 15},
                "created_at": "2026-12-06T07:00:00+00:00",
            })
        )
        self.assertEqual(cmd["command_id"], 12)
        self.assertEqual(cmd["payload"], {"minutes": 15})

        default_payload = parse_server_message(
            json.dumps({"type": "command", "command_id": 1, "command_type": "lock"})
        )
        self.assertEqual(default_payload["payload"], {})

        for bad in (
            b'{"type":"pong"}',
            "{not-json",
            "[]",
            json.dumps({"type": ""}),
            json.dumps({"type": "command", "command_id": True, "command_type": "lock"}),
            json.dumps({"type": "command", "command_id": 0, "command_type": "lock"}),
            json.dumps({"type": "command", "command_id": 1, "command_type": " "}),
            json.dumps({"type": "command", "command_id": 1, "command_type": "lock", "payload": []}),
            json.dumps({"type": "command", "command_id": 1, "command_type": "lock", "created_at": 123}),
            "x" * (MAX_WS_MESSAGE_BYTES + 1),
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    parse_server_message(bad)

    def test_backoff_and_auth_rejection_detection(self):
        self.assertEqual(compute_reconnect_delay(0, base=1.0, cap=10.0, jitter_ratio=0.0), 1.0)
        self.assertEqual(compute_reconnect_delay(3, base=1.0, cap=10.0, jitter_ratio=0.0), 8.0)
        self.assertEqual(compute_reconnect_delay(5, base=1.0, cap=10.0, jitter_ratio=0.0), 10.0)
        self.assertEqual(compute_reconnect_delay(0, base=1.0, cap=10.0, jitter_ratio=0.2, rand=lambda: 0.0), 0.8)
        self.assertEqual(compute_reconnect_delay(0, base=1.0, cap=10.0, jitter_ratio=0.2, rand=lambda: 1.0), 1.2)

        self.assertTrue(is_auth_rejection(InvalidStatus(Response(403, "Forbidden", []))))
        self.assertTrue(is_auth_rejection(InvalidStatusCode(401, [])))
        self.assertFalse(is_auth_rejection(InvalidStatus(Response(503, "Unavailable", []))))
        self.assertTrue(is_auth_rejection(ConnectionClosedError(Close(1008, "policy"), None)))
        self.assertFalse(is_auth_rejection(ConnectionClosedError(Close(1000, "normal"), None)))


class WebSocketClientStateTests(unittest.TestCase):
    def test_rejects_ssl_context_for_plain_ws(self):
        import ssl

        device = FakeDevice(origin="http://127.0.0.1:8000")
        with self.assertRaises(ValueError):
            DeviceWebSocketClient(device, on_command=lambda _: True, ssl_context=ssl.create_default_context())

    def test_command_ack_only_when_handler_accepts(self):
        stop = threading.Event()
        device = FakeDevice()
        handled = []
        ack_oks = []

        def on_command(cmd):
            handled.append(cmd["command_id"])
            if cmd["command_id"] == 1:
                return True
            if cmd["command_id"] == 2:
                return False
            if cmd["command_id"] == 3:
                raise RuntimeError("boom")
            return True

        fake_conn = FakeWebSocket([
            json.dumps({"type": "command", "command_id": 1, "command_type": "lock", "payload": {}}),
            b"binary-ignored",
            "{bad-json",
            json.dumps({"type": "command", "command_id": 2, "command_type": "unlock", "payload": {}}),
            json.dumps({"type": "command", "command_id": 3, "command_type": "add_time", "payload": {"minutes": 15}}),
            json.dumps({"type": "ack_ok", "command_id": 1}),
            json.dumps({"type": "error", "detail": "Invalid JSON"}),
        ], close_on_empty=True)

        def connect_fn(url, **kwargs):
            self.assertEqual(url, "ws://127.0.0.1:8000/ws/device")
            self.assertEqual(kwargs["additional_headers"], {"Authorization": "Bearer tok-1"})
            self.assertEqual(kwargs["max_size"], MAX_WS_MESSAGE_BYTES)
            return fake_conn

        def on_ack_ok(cmd_id):
            ack_oks.append(cmd_id)
            stop.set()

        client = DeviceWebSocketClient(
            device, on_command=on_command, connect_fn=connect_fn,
            on_ack_ok=on_ack_ok, recv_timeout=0.05,
        )
        client.run_forever(stop)

        self.assertEqual(handled, [1, 2, 3])
        self.assertEqual(fake_conn.sent, [{"type": "ack", "command_id": 1}])
        self.assertEqual(ack_oks, [1])
        self.assertEqual(client.state, "stopped")

    def test_ping_pong_and_pong_timeout_triggers_reconnect(self):
        stop = threading.Event()
        device = FakeDevice()
        clock = {"now": 0.0}
        connections = []

        def fake_monotonic():
            return clock["now"]

        class SteppingWS(FakeWebSocket):
            def __init__(self, reply_pong: bool):
                super().__init__([])
                self.reply_pong = reply_pong

            def recv(self, timeout: float | None = None):
                if self.sent and self.sent[-1]["type"] == "ping":
                    if self.reply_pong:
                        return json.dumps({"type": "pong", "server_time": "2026-12-06T00:00:00Z"})
                    clock["now"] += 2.0
                    raise TimeoutError()
                clock["now"] += 3.0
                raise TimeoutError()

        def connect_fn(url, **kwargs):
            if len(connections) == 0:
                ws = SteppingWS(reply_pong=False)
            else:
                ws = FakeWebSocket([json.dumps({"type": "pong", "server_time": "ok"})])
                stop.set()
            connections.append(ws)
            return ws

        client = DeviceWebSocketClient(
            device, on_command=lambda _: True, connect_fn=connect_fn,
            monotonic=fake_monotonic, recv_timeout=0.05, ping_interval=2.0, ping_timeout=1.0,
            backoff_initial=0.01, backoff_max=0.02,
        )
        client.run_forever(stop)

        self.assertEqual(len(connections), 2)
        self.assertEqual(connections[0].sent, [{"type": "ping"}])

    def test_auth_rejection_refreshes_once_and_recovers_after_transient_refresh_error(self):
        stop = threading.Event()
        device = FakeDevice(token="expired-1")
        seen_tokens = []
        attempts = 0

        def refresh_behavior(failed_token):
            if len(device.refresh_calls) == 1:
                raise URLError("temporary network outage")
            device.token = "fresh-2"
            return "fresh-2"

        device.refresh_behavior = refresh_behavior

        def connect_fn(url, **kwargs):
            nonlocal attempts
            attempts += 1
            seen_tokens.append(kwargs["additional_headers"]["Authorization"])
            if attempts <= 2:
                raise InvalidStatus(Response(403, "Forbidden", []))
            stop.set()
            return FakeWebSocket([], close_on_empty=True)

        client = DeviceWebSocketClient(
            device, on_command=lambda _: True, connect_fn=connect_fn,
            recv_timeout=0.05, backoff_initial=0.01, backoff_max=0.02,
        )
        client.run_forever(stop)

        self.assertEqual(seen_tokens, ["Bearer expired-1", "Bearer expired-1", "Bearer fresh-2"])
        self.assertEqual(device.refresh_calls, ["expired-1", "expired-1"])

    def test_auth_rejection_does_not_loop_refresh_when_fresh_token_also_rejected(self):
        stop = threading.Event()
        device = FakeDevice(token="old-1")
        connect_calls = 0

        def connect_fn(url, **kwargs):
            nonlocal connect_calls
            connect_calls += 1
            if connect_calls >= 3:
                stop.set()
            raise ConnectionClosedError(Close(1008, "policy violation"), None)

        client = DeviceWebSocketClient(
            device, on_command=lambda _: True, connect_fn=connect_fn,
            recv_timeout=0.05, backoff_initial=0.01, backoff_max=0.02,
        )
        client.run_forever(stop)

        # Connect 1 (old-1) -> refresh -> Connect 2 (tok-2, rejected) -> backoff -> Connect 3 (tok-2, stops)
        self.assertEqual(connect_calls, 3)
        self.assertEqual(device.refresh_calls, ["old-1"])

    def test_revoked_refresh_backs_off_without_crashing(self):
        stop = threading.Event()
        device = FakeDevice(token="old-1")
        states = []
        attempts = 0

        def revoked(failed_token):
            raise HTTPError("http://127.0.0.1:8000/devices/refresh", 401, "Unauthorized", None, None)

        device.refresh_behavior = revoked

        def connect_fn(url, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts >= 2:
                stop.set()
            raise InvalidStatus(Response(403, "Forbidden", []))

        client = DeviceWebSocketClient(
            device, on_command=lambda _: True, connect_fn=connect_fn,
            on_state_change=states.append, recv_timeout=0.05,
            backoff_initial=0.01, backoff_max=0.02,
        )
        client.run_forever(stop)

        self.assertIn("auth_failed", states)
        self.assertEqual(client.state, "stopped")

    def test_server_time_header_pong_and_resync_ping_on_not_yet_valid(self):
        from types import SimpleNamespace
        from contracts.command_protocol import CommandResult

        stop = threading.Event()
        device = FakeDevice()
        observed: list[str] = []
        clock = {"now": 0.0}

        class HeaderWS(FakeWebSocket):
            def __init__(self, incoming):
                super().__init__(incoming)
                self.response = SimpleNamespace(headers={"x-ogk-server-time": "2026-12-25T06:50:00+00:00"})

        def on_command(cmd):
            return CommandResult(cmd["command_id"], "not_yet_valid")

        fake_conn = HeaderWS([
            json.dumps({"type": "command", "command_id": 9, "command_type": "lock", "payload": {}}),
            json.dumps({"type": "pong", "server_time": "2026-12-25T06:50:05+00:00"}),
        ])
        orig_send = fake_conn.send

        def send_and_stop(data: str) -> None:
            orig_send(data)
            parsed = json.loads(data)
            if parsed["type"] == "ping":
                # Keep loop alive to read pong; stop on next recv timeout.
                pass

        fake_conn.send = send_and_stop
        orig_recv = fake_conn.recv

        def recv_and_stop(timeout=None):
            if not fake_conn._incoming:
                stop.set()
            return orig_recv(timeout=timeout)

        fake_conn.recv = recv_and_stop

        client = DeviceWebSocketClient(
            device,
            on_command=on_command,
            connect_fn=lambda url, **kwargs: fake_conn,
            monotonic=lambda: clock["now"],
            on_server_time=observed.append,
            ping_interval=60.0,
            ping_timeout=5.0,
            recv_timeout=0.05,
            signed_commands=True,
        )
        client.run_forever(stop)

        self.assertEqual(observed, [
            "2026-12-25T06:50:00+00:00",
            "2026-12-25T06:50:05+00:00",
        ])
        self.assertEqual(fake_conn.sent[0]["type"], "nack")
        self.assertEqual(fake_conn.sent[0]["reason"], "not_yet_valid")
        self.assertEqual(fake_conn.sent[1], {"type": "ping"})


class CommandVerificationAndStoreTests(unittest.TestCase):
    def setUp(self):
        from contextlib import closing
        from datetime import datetime, timezone
        import sqlite3
        import secrets

        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[2])
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "agent.db"
        self.key = secrets.token_bytes(32)
        self.now = datetime.now(timezone.utc)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE fixture_effect (n INTEGER NOT NULL)")
            db.execute("INSERT INTO fixture_effect VALUES (0)")

    def _processor(self, handler=None):
        from agent.ogk_agent.network.command_processor import CommandProcessor
        return CommandProcessor(self.path, 42, self.key, handler or self._effect)

    def _effect(self, db, fields):
        db.execute("UPDATE fixture_effect SET n = n + 1")
        return {"test_only": True, "command_id": fields["command_id"]}

    def _count(self):
        from contextlib import closing
        import sqlite3
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT n FROM fixture_effect").fetchone()[0]

    def _command(self, command_id=1, device_id=42, *, created=None, minutes=15):
        from datetime import timedelta
        from contracts.command_protocol import sign_command, utc_text
        created = created or self.now - timedelta(seconds=1)
        message = {
            "type": "command", "command_id": command_id, "device_id": device_id,
            "command_type": "add_time", "payload": {"minutes": minutes, "note": "giờ"},
            "created_at": utc_text(created), "expires_at": utc_text(created + timedelta(minutes=1)),
        }
        return {**message, "signature": sign_command(message, self.key)}

    def test_signature_payload_device_expiration_and_canonicalization(self):
        from datetime import timedelta
        command = self._command()
        modified = {**command, "payload": {**command["payload"], "minutes": 99}}
        for message, reason in (
            ({**command, "signature": "0" * 64}, "invalid_signature"),
            (modified, "invalid_signature"),
            (self._command(device_id=9), "wrong_device"),
            (self._command(3, created=self.now - timedelta(minutes=1)), "expired"),
            (self._command(4, created=self.now + timedelta(seconds=10)), "not_yet_valid"),
        ):
            with self.subTest(reason=reason):
                self.assertEqual(self._processor().process(message, now=self.now).reason, reason)
        self.assertEqual(self._count(), 0)
        reordered = dict(reversed(list(self._command(2).items())))
        reordered["payload"] = dict(reversed(list(reordered["payload"].items())))
        self.assertIsNone(self._processor().process(reordered, now=self.now).reason)
        self.assertEqual(self._count(), 1)

    def test_duplicate_across_threads_restart_and_late_ack(self):
        from concurrent.futures import ThreadPoolExecutor
        from datetime import timedelta

        command = self._command()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self._processor().process(command, now=self.now), range(8)))
        self.assertTrue(all(result.reason is None for result in results))
        self.assertEqual(self._count(), 1)
        after_expiry = self.now + timedelta(minutes=2)
        self.assertIsNone(self._processor().process(command, now=after_expiry).reason)
        self.assertEqual(self._processor().process(self._command(minutes=5), now=self.now).reason, "command_conflict")
        self.assertEqual(self._count(), 1)

    def test_rollback_partial_effect_temporary_failure_and_illegal_commit(self):
        from agent.ogk_agent.network.command_processor import CommandRejected

        def temporary(db, fields):
            self._effect(db, fields)
            raise CommandRejected(retryable=True)

        def early_commit(db, fields):
            self._effect(db, fields)
            db.commit()
            return {}

        command = self._command()
        for handler in (temporary, early_commit):
            self.assertEqual(self._processor(handler).process(command, now=self.now).reason, "temporary_failure")
            self.assertEqual(self._count(), 0)
        self.assertIsNone(self._processor().process(command, now=self.now).reason)
        self.assertEqual(self._count(), 1)

    def test_process_termination_before_commit_leaves_no_effect(self):
        import subprocess
        import sys

        code = """
import json
import os
from pathlib import Path
import sys

from agent.ogk_agent.network.command_processor import CommandProcessor

fixture = json.load(sys.stdin)
def partial(db, fields):
    db.execute("UPDATE fixture_effect SET n = n + 1")
    os._exit(19)

CommandProcessor(Path(fixture["path"]), 42, bytes.fromhex(fixture["key"]), partial).process(fixture["command"])
"""
        command = self._command()
        killed = subprocess.run(
            [sys.executable, "-c", code],
            input=json.dumps({"path": str(self.path), "key": self.key.hex(), "command": command}),
            text=True, timeout=8, capture_output=True,
        )
        self.assertEqual(killed.returncode, 19, killed.stderr)
        self.assertEqual(self._count(), 0)
        self.assertIsNone(self._processor().process(command).reason)
        self.assertEqual(self._count(), 1)

    def test_server_clock_tolerates_host_vm_skew_while_enforcing_window(self):
        from datetime import datetime, timedelta, timezone
        from agent.ogk_agent.network.command_processor import CommandProcessor, ServerClock

        mono = {"t": 100.0}
        clock = ServerClock(monotonic=lambda: mono["t"])
        self.assertFalse(clock.observe(None))
        self.assertFalse(clock.observe("not-a-timestamp"))
        self.assertFalse(clock.observe(12345))

        server_now = datetime(2026, 12, 25, 6, 50, 0, tzinfo=timezone.utc)
        self.assertTrue(clock.observe(server_now.isoformat().replace("+00:00", "Z")))
        mono["t"] = 102.5
        self.assertEqual(clock.now(), server_now + timedelta(seconds=2.5))

        # Local wall clock is skewed 25s behind the server, yet ServerClock keeps validation accurate.
        processor = CommandProcessor(self.path, 42, self.key, self._effect, clock=clock.now)
        skewed_local = server_now - timedelta(seconds=25)
        with patch("agent.ogk_agent.network.command_processor.datetime") as mock_dt:
            mock_dt.now.return_value = skewed_local
            mock_dt.fromisoformat.side_effect = datetime.fromisoformat
            self.assertIsNone(processor.process(self._command(10, created=server_now)).reason)
            self.assertEqual(
                processor.process(self._command(11, created=server_now + timedelta(seconds=10))).reason,
                "not_yet_valid",
            )
            self.assertEqual(
                processor.process(self._command(12, created=server_now - timedelta(seconds=60))).reason,
                "expired",
            )
        self.assertEqual(self._count(), 1)
        clock.reset()
        with patch("agent.ogk_agent.network.command_processor.datetime") as mock_dt:
            mock_dt.now.return_value = skewed_local
            self.assertEqual(clock.now(), skewed_local)


class AgentTLSTests(unittest.TestCase):
    def test_no_downgrade_or_missing_pin(self):
        import os
        from agent.ogk_agent.network.tls import transport_context
        with patch.dict(os.environ, {"OGK_CERT_SHA256": ""}):
            for url in ("http://127.0.0.1", "ws://127.0.0.1", "https://localhost", "wss://localhost"):
                with self.assertRaises(ValueError):
                    transport_context(url)

    def test_real_https_wss_pin_before_headers(self):
        import hashlib
        import os
        import shutil
        import ssl
        import subprocess
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from websockets.sync.server import serve
        from agent.ogk_agent.network.http_client import request_json

        tool = shutil.which("openssl")
        if not tool:
            self.skipTest("OpenSSL CLI required for short-lived lab certificates")
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                received.append("HTTPS")
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

            def log_message(self, *args):
                pass

        def handshake(ws):
            received.append("WSS")
            ws.send("ok")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins = []
            for i in range(2):
                crt = root / f"{i}.pem"
                subprocess.run([tool, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                                "-subj", f"/CN=lab{i}", "-addext", "subjectAltName=IP:127.0.0.1",
                                "-keyout", str(root / f"{i}.key"), "-out", str(crt)],
                               check=True, capture_output=True)
                pins.append(hashlib.sha256(ssl.PEM_cert_to_DER_cert(crt.read_text())).hexdigest())
            ca = root / "ca.pem"
            ca.write_bytes((root / "0.pem").read_bytes() + (root / "1.pem").read_bytes())
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(root / "0.pem", root / "0.key")
            with HTTPServer(("127.0.0.1", 0), Handler) as http, serve(
                handshake, "127.0.0.1", 0, ssl_context=ctx
            ) as server, patch.dict(os.environ, {"OGK_TLS_CA_FILE": str(ca)}):
                http.socket = ctx.wrap_socket(http.socket, server_side=True)
                workers = [threading.Thread(target=s.serve_forever, daemon=True) for s in (http, server)]
                for thread in workers:
                    thread.start()
                try:
                    url = f"https://127.0.0.1:{http.server_port}/"
                    device = FakeDevice(f"https://127.0.0.1:{server.socket.getsockname()[1]}")
                    client = DeviceWebSocketClient(device, on_command=lambda _: True)
                    os.environ["OGK_CERT_SHA256"] = pins[1]
                    with self.assertRaises(URLError) as error:
                        request_json(url, access_token="test")
                    self.assertIsInstance(error.exception.reason, ssl.SSLCertVerificationError)
                    self.assertIn("pin mismatch", str(error.exception.reason))
                    with self.assertRaisesRegex(ssl.SSLCertVerificationError, "pin mismatch"):
                        client._open_connection("test")
                    self.assertEqual(received, [])
                    os.environ["OGK_CERT_SHA256"] = pins[0]
                    self.assertTrue(request_json(url, access_token="test")["ok"])
                    with client._open_connection("test") as ws:
                        self.assertEqual(ws.recv(timeout=2), "ok")
                    self.assertEqual(received, ["HTTPS", "WSS"])
                    print("T13 HTTPS/WSS mismatch rejected before headers; correct pin accepted")
                finally:
                    http.shutdown()
                    server.shutdown()
                    for thread in workers:
                        thread.join(3)


if __name__ == "__main__":
    unittest.main()
