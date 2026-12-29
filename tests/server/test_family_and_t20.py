"""Targeted tests for /family frontend integration, T20 hardening, and TOTP lifecycle."""

from contextlib import contextmanager, ExitStack
from datetime import datetime, timedelta, timezone
import importlib
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "https://testserver"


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


class _DummyWebSocket:
    def __init__(self):
        self.closed_code = None
        self.closed_reason = None

    async def close(self, code: int = 1000, reason: str | None = None):
        self.closed_code = code
        self.closed_reason = reason


class FamilyAndT20Tests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="ogk-family-")))
        self.key = secrets.token_hex(32)
        aes_key = secrets.token_hex(32)
        cmd_key = secrets.token_hex(32)
        stack.enter_context(patch.dict(os.environ, {
            "SERVER_AES_GCM_KEY": aes_key,
            "COMMAND_HMAC_MASTER_KEY": cmd_key,
            "OGK_REQUIRE_HTTPS": "0",
        }))
        self.server, self.api = stack.enter_context(server_app(folder, self.key))
        self.server.rate_limiter.configure(max_requests=200, window_seconds=60)
        self.server.auth_rate_limiter.configure(max_requests=50, window_seconds=60)

    def _register_and_login(self, username: str, password: str = "StrongPassword123!"):
        res = self.api.post("/parents", json={"username": username, "password": password})
        self.assertEqual(res.status_code, 201, res.text)
        login = self.api.post("/auth/login", json={"username": username, "password": password})
        self.assertEqual(login.status_code, 200, login.text)
        return login.json(), login.headers.get("set-cookie", "")

    def test_family_html_and_assets_headers(self):
        page = self.api.get("/family")
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.headers.get("cache-control"), "no-store")
        self.assertEqual(page.headers.get("x-frame-options"), "DENY")
        self.assertIn("default-src 'self'", page.headers.get("content-security-policy", ""))
        self.assertIn("/family/assets/family.js", page.text)
        self.assertIn("/family/assets/family.css", page.text)
        self.assertIn('id="policyForm" novalidate', page.text)
        self.assertIn("Thời gian sử dụng hôm nay", page.text)
        self.assertIn('id="policySync"', page.text)
        self.assertIn('id="bonusLine"', page.text)

        js = self.api.get("/family/assets/family.js")
        self.assertEqual(js.status_code, 200)
        self.assertIn(js.headers.get("cache-control"), ("no-cache", "no-store"))
        css = self.api.get("/family/assets/family.css")
        self.assertEqual(css.status_code, 200)
        missing = self.api.get("/family/assets/secret.env")
        self.assertEqual(missing.status_code, 404)

    def test_cookie_secure_env_override_on_http(self):
        username = f"cookie_{secrets.token_hex(3)}"
        self.api.post("/parents", json={"username": username, "password": "StrongPassword123!"})
        with patch.dict(os.environ, {"COOKIE_SECURE": "true"}):
            with TestClient(self.server.app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50001)) as http_cli:
                res = http_cli.post("/auth/login", json={"username": username, "password": "StrongPassword123!"})
                self.assertEqual(res.status_code, 200)
                self.assertIn("secure", res.headers.get("set-cookie", "").lower())

    def test_auth_ip_rate_limit_blocks_across_accounts(self):
        self.server.auth_rate_limiter.configure(max_requests=3, window_seconds=60)
        try:
            for idx in range(3):
                res = self.api.post("/auth/login", json={"username": f"nobody_{idx}", "password": "WrongPassword123!"})
                self.assertEqual(res.status_code, 401)
            blocked = self.api.post("/devices/refresh", json={"refresh_token": "fake-token"})
            self.assertEqual(blocked.status_code, 429)
            self.assertIn("Retry-After", blocked.headers)
        finally:
            self.server.auth_rate_limiter.configure(max_requests=50, window_seconds=60)

    def test_revoke_closes_active_websocket(self):
        username = f"rev_{secrets.token_hex(3)}"
        session, _ = self._register_and_login(username)
        headers = {"X-CSRF-Token": session["csrf_token"]}
        child = self.api.post(
            f"/parents/{session['parent_id']}/children",
            json={"display_name": "Minh-Lab", "age": 10},
            headers=headers,
        )
        self.assertEqual(child.status_code, 201, child.text)
        code = self.api.post("/enrollment-codes", json={"child_id": child.json()["id"]}, headers=headers)
        self.assertEqual(code.status_code, 201, code.text)
        enroll = self.api.post("/devices/enroll", json={
            "enrollment_code": code.json()["enrollment_code"],
            "device_name": "OGK-Child",
            "fingerprint": secrets.token_hex(16),
        })
        self.assertEqual(enroll.status_code, 201, enroll.text)
        device_id = enroll.json()["device_id"]

        dummy_ws = _DummyWebSocket()
        self.server.ws_manager.active_devices[device_id] = dummy_ws
        res = self.api.post(f"/devices/{device_id}/revoke", json={}, headers=headers)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertTrue(res.json()["ws_closed"])
        self.assertEqual(dummy_ws.closed_code, 1008)
        self.assertNotIn(device_id, self.server.ws_manager.active_devices)

    def test_child_age_roundtrip_and_owner_scoped_command(self):
        p1, _ = self._register_and_login(f"p1_{secrets.token_hex(3)}")
        h1 = {"X-CSRF-Token": p1["csrf_token"]}
        child = self.api.post(
            f"/parents/{p1['parent_id']}/children",
            json={"display_name": "An-Lab", "age": 9},
            headers=h1,
        )
        self.assertEqual(child.status_code, 201, child.text)
        code = self.api.post("/enrollment-codes", json={"child_id": child.json()["id"]}, headers=h1)
        enroll = self.api.post("/devices/enroll", json={
            "enrollment_code": code.json()["enrollment_code"],
            "device_name": "PC-An",
            "fingerprint": secrets.token_hex(16),
        })
        self.assertEqual(enroll.status_code, 201, enroll.text)
        device_id = enroll.json()["device_id"]

        listing = self.api.get("/family/devices")
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.json()["children"][0]["age"], "9")
        self.assertEqual(listing.json()["items"][0]["age"], "9")

        cmd = self.api.post(f"/devices/{device_id}/commands", json={"command_type": "lock"}, headers=h1)
        self.assertEqual(cmd.status_code, 200, cmd.text)
        cmd_id = cmd.json()["id"]
        owner_view = self.api.get(f"/family/commands/{cmd_id}")
        self.assertEqual(owner_view.status_code, 200)
        self.assertEqual(owner_view.json()["id"], cmd_id)

        # Second parent must receive 404 (owner-scoped).
        self.api.post("/auth/logout", json={}, headers=h1)
        p2, _ = self._register_and_login(f"p2_{secrets.token_hex(3)}")
        outsider = self.api.get(f"/family/commands/{cmd_id}")
        self.assertEqual(outsider.status_code, 404)

    def test_totp_setup_confirm_disable_and_replay_protection(self):
        from services import totp_service as otp
        username = f"totp_{secrets.token_hex(3)}"
        password = "StrongPassword123!"
        session, _ = self._register_and_login(username, password)
        headers = {"X-CSRF-Token": session["csrf_token"]}

        self.assertEqual(self.api.get("/auth/totp/status").json(), {"totp_enabled": False})

        # Username mismatch rejected
        bad_user = self.api.post(
            "/auth/totp/setup",
            json={"username": "other_user", "password": password},
            headers=headers,
        )
        self.assertEqual(bad_user.status_code, 403)

        # Setup QR
        setup = self.api.post("/auth/totp/setup", json={"username": username, "password": password}, headers=headers)
        self.assertEqual(setup.status_code, 200, setup.text)
        self.assertTrue(setup.json()["qr"].startswith("data:image/png;base64,"))

        # Read secret from encrypted AccountSecurity to generate deterministic TOTP codes.
        with self.server.SessionLocal() as db:
            account = db.get(self.server.AccountSecurity, session["parent_id"])
            secret = otp.unprotect_totp_secret(account.pending, session["parent_id"])

        now_step = int(time.time()) // 30
        confirm_code = otp.generate_totp_code(secret, now_step * 30) if hasattr(otp, "generate_totp_code") else None
        if confirm_code is None:
            import hashlib, hmac, base64, struct
            key = base64.b32decode(secret, casefold=True)
            def totp_at(step_num):
                digest = hmac.new(key, struct.pack(">Q", step_num), hashlib.sha1).digest()
                offset = digest[-1] & 0x0F
                code_int = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
                return f"{code_int:06d}"
        else:
            def totp_at(step_num):
                return otp.generate_totp_code(secret, step_num * 30)

        confirm = self.api.post("/auth/totp/confirm", json={"otp": totp_at(now_step)}, headers=headers)
        self.assertEqual(confirm.status_code, 200, confirm.text)
        self.assertEqual(self.api.get("/auth/totp/status").json(), {"totp_enabled": True})

        # Add a second session to verify disable revokes other sessions.
        with self.server.SessionLocal() as db:
            other_tok = secrets.token_urlsafe(16)
            db.add(self.server.AuthSession(
                parent_id=session["parent_id"],
                session_token_hash=self.server.hash_token(other_tok),
                csrf_token_hash=self.server.hash_token(secrets.token_urlsafe(16)),
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            ))
            db.commit()
            other_hash = self.server.hash_token(other_tok)

        # Replay of the same step must be rejected with 409.
        replay = self.api.post(
            "/auth/totp/disable",
            json={"username": username, "password": password, "otp": totp_at(now_step)},
            headers=headers,
        )
        self.assertEqual(replay.status_code, 409, replay.text)

        # Advance last_step back by 1 in DB to simulate next 30s window cleanly without sleeping.
        with self.server.SessionLocal() as db:
            acc = db.get(self.server.AccountSecurity, session["parent_id"])
            acc.last_step = now_step - 1
            db.commit()

        # Wrong username rejected
        bad_disable_user = self.api.post(
            "/auth/totp/disable",
            json={"username": "wrong", "password": password, "otp": totp_at(now_step)},
            headers=headers,
        )
        self.assertEqual(bad_disable_user.status_code, 403)

        # Proper disable succeeds, sets last_step, and revokes the other session.
        disabled = self.api.post(
            "/auth/totp/disable",
            json={"username": username, "password": password, "otp": totp_at(now_step)},
            headers=headers,
        )
        self.assertEqual(disabled.status_code, 200, disabled.text)
        self.assertEqual(disabled.json(), {"totp_enabled": False})
        self.assertEqual(self.api.get("/auth/totp/status").json(), {"totp_enabled": False})

        with self.server.SessionLocal() as db:
            acc = db.get(self.server.AccountSecurity, session["parent_id"])
            self.assertEqual(acc.last_step, now_step)
            other_session = db.query(self.server.AuthSession).filter_by(session_token_hash=other_hash).first()
            self.assertIsNotNone(other_session.revoked_at)

    def test_bug01_02_03_realtime_telemetry_and_ws_liveness(self):
        username = f"rt_{secrets.token_hex(3)}"
        session, _ = self._register_and_login(username)
        headers = {"X-CSRF-Token": session["csrf_token"]}
        child = self.api.post(
            f"/parents/{session['parent_id']}/children",
            json={"display_name": "Minh-RT", "age": 10},
            headers=headers,
        ).json()
        code = self.api.post("/enrollment-codes", json={"child_id": child["id"]}, headers=headers).json()
        enroll = self.api.post("/devices/enroll", json={
            "enrollment_code": code["enrollment_code"],
            "device_name": "OGK-RT",
            "fingerprint": secrets.token_hex(16),
        }).json()
        device_id = enroll["device_id"]
        dev_headers = {"Authorization": f"Bearer {enroll['access_token']}"}

        # Heartbeat updates live telemetry and marks agent_active even without WS.
        hb = self.api.post("/devices/heartbeat", json={
            "status": "online",
            "quota_used_sec": 321,
            "bonus_sec": 900,
            "policy_version": 1,
        }, headers=dev_headers)
        self.assertEqual(hb.status_code, 200, hb.text)
        self.server.measure_apply(device_id, 1)

        item = self.api.get("/family/devices").json()["items"][0]
        self.assertFalse(item["ws_connected"])
        self.assertTrue(item["agent_active"])
        self.assertEqual(item["applied_policy_version"], 1)
        self.assertEqual(item["quota_used_sec"], 321)
        self.assertEqual(item["bonus_sec"], 900)

        # Simulated stale WS socket is reported as NOT live.
        dummy_ws = _DummyWebSocket()
        self.server.ws_manager.active_devices[device_id] = dummy_ws
        self.server.ws_manager.last_activity[device_id] = time.monotonic() - 60
        self.assertFalse(self.server.ws_manager.is_live(device_id))
        item_stale = self.api.get("/family/devices").json()["items"][0]
        self.assertFalse(item_stale["connected"])
        self.assertFalse(item_stale["ws_connected"])

        # Fresh activity marks WS live again.
        self.server.ws_manager.touch(device_id, dummy_ws)
        self.assertTrue(self.server.ws_manager.is_live(device_id))
        self.server.ws_manager.disconnect(device_id, dummy_ws)

    def test_bug04_immediate_reconnect_flush_and_command_timing_breakdown(self):
        username = f"cmd_{secrets.token_hex(3)}"
        session, _ = self._register_and_login(username)
        headers = {"X-CSRF-Token": session["csrf_token"]}
        child = self.api.post(
            f"/parents/{session['parent_id']}/children",
            json={"display_name": "Minh-Cmd", "age": 10},
            headers=headers,
        ).json()
        code = self.api.post("/enrollment-codes", json={"child_id": child["id"]}, headers=headers).json()
        enroll = self.api.post("/devices/enroll", json={
            "enrollment_code": code["enrollment_code"],
            "device_name": "OGK-Cmd",
            "fingerprint": secrets.token_hex(16),
        }).json()
        device_id = enroll["device_id"]

        cmd = self.api.post(f"/devices/{device_id}/commands", json={"command_type": "add_time", "minutes": 15}, headers=headers).json()
        cmd_id = cmd["id"]
        now = datetime.now(timezone.utc)
        with self.server.SessionLocal() as db:
            first = self.server.claim_due_commands(db, device_id, now)
            db.commit()
            self.assertEqual(len(first), 1)
            # Without immediate=True, retry backoff blocks redelivery right away.
            retry_blocked = self.server.claim_due_commands(db, device_id, now)
            db.commit()
            self.assertEqual(retry_blocked, [])
            # With immediate=True (fresh WS reconnect after reboot), flushes immediately.
            flushed = self.server.claim_due_commands(db, device_id, now, immediate=True)
            db.commit()
            self.assertEqual(len(flushed), 1)
            self.assertEqual(flushed[0]["command_id"], cmd_id)
            self.server.record_command_result(db, device_id, {"type": "ack", "command_id": cmd_id})

        status = self.api.get(f"/family/commands/{cmd_id}").json()
        self.assertEqual(status["status"], "acked")
        self.assertIsNotNone(status["ack_ms"])
        self.assertIsNotNone(status["delivery_ms"])
        self.assertIsNotNone(status["exec_ms"])
        self.assertEqual(status["attempts"], 2)

    def test_bug06_vietnamese_font_stack_offline_only(self):
        css = self.api.get("/family/assets/family.css").text
        self.assertNotIn("Georgia", css)
        self.assertNotIn("Brush Script MT", css)
        self.assertNotIn("Pacifico", css)
        self.assertNotIn("fonts.googleapis.com", css)
        self.assertNotIn("@import", css)
        self.assertIn("Segoe UI", css)


if __name__ == "__main__":
    unittest.main()
