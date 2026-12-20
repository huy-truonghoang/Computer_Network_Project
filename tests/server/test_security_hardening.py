from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import secrets
import sys

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parents[2]
SERVER_DIR = ROOT_DIR / "server" / "ogk_server"
for _p in (str(ROOT_DIR), str(SERVER_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

os.environ.setdefault("DEVICE_JWT_SECRET", "test-device-jwt-secret-for-hardening")
os.environ.setdefault("POLICY_HMAC_SECRET", "test-policy-hmac-secret-for-hardening")

from database import Base, SessionLocal, engine  # noqa: E402
from main import (  # noqa: E402
    app,
    auth_rate_limiter,
    hash_token,
    password_hasher,
    rate_limiter,
    ws_manager,
)
from models import (  # noqa: E402
    AuthSession,
    Child,
    ChildDevice,
    Device,
    DeviceCredential,
    Parent,
)


class _DummyWebSocket:
    def __init__(self):
        self.closed_code = None
        self.closed_reason = None

    async def close(self, code: int = 1000, reason: str | None = None):
        self.closed_code = code
        self.closed_reason = reason


def test_cookie_secure_configurable(monkeypatch):
    Base.metadata.create_all(bind=engine)
    rate_limiter.configure(max_requests=100, window_seconds=60)
    auth_rate_limiter.configure(max_requests=50, window_seconds=60)

    db = SessionLocal()
    try:
        username = f"parent_cookie_{secrets.token_hex(4)}"
        db.add(Parent(username=username, password_hash=password_hasher.hash("StrongPassword123!")))
        db.commit()
    finally:
        db.close()

    monkeypatch.setenv("COOKIE_SECURE", "true")
    client = TestClient(app)
    res = client.post("/auth/login", json={"username": username, "password": "StrongPassword123!"})
    assert res.status_code == 200
    set_cookie = res.headers.get("set-cookie", "").lower()
    assert "secure" in set_cookie


def test_auth_ip_rate_limit_blocks_multi_account_bruteforce():
    rate_limiter.configure(max_requests=100, window_seconds=60)
    auth_rate_limiter.configure(max_requests=3, window_seconds=60)
    try:
        client = TestClient(app)

        # Thử sai với 3 tài khoản khác nhau từ cùng IP -> vẫn bị đếm chung trên IP
        for idx in range(3):
            res = client.post(
                "/auth/login",
                json={"username": f"nonexistent_{idx}", "password": "WrongPassword123!"},
            )
            assert res.status_code == 401

        blocked = client.post(
            "/devices/refresh",
            json={"refresh_token": "fake-token"},
        )
        assert blocked.status_code == 429
        assert "Retry-After" in blocked.headers
    finally:
        auth_rate_limiter.configure(max_requests=20, window_seconds=60)


def test_revoke_device_closes_active_websocket():
    Base.metadata.create_all(bind=engine)
    rate_limiter.configure(max_requests=100, window_seconds=60)
    auth_rate_limiter.configure(max_requests=50, window_seconds=60)

    db = SessionLocal()
    try:
        parent = Parent(username=f"parent_rev_{secrets.token_hex(4)}", password_hash="hashed")
        db.add(parent)
        db.flush()

        session_token = secrets.token_urlsafe(16)
        csrf_token = secrets.token_urlsafe(16)
        db.add(
            AuthSession(
                parent_id=parent.id,
                session_token_hash=hash_token(session_token),
                csrf_token_hash=hash_token(csrf_token),
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
        )

        child = Child(parent_id=parent.id, display_name="Child Revoke")
        db.add(child)
        db.flush()

        device = Device(fingerprint=f"fp-rev-{secrets.token_hex(4)}", device_name="PC-Rev", status="online")
        db.add(device)
        db.flush()

        db.add(ChildDevice(child_id=child.id, device_id=device.id))
        db.add(
            DeviceCredential(
                device_id=device.id,
                refresh_token_hash=hash_token(f"ref-rev-{device.id}"),
                device_secret_hash=hash_token(f"sec-rev-{device.id}"),
                refresh_expires_at=datetime.now(timezone.utc) + timedelta(days=30),
            )
        )
        db.commit()
        device_id = device.id
    finally:
        db.close()

    dummy_ws = _DummyWebSocket()
    ws_manager.active_devices[device_id] = dummy_ws

    client = TestClient(app)
    res = client.post(
        f"/devices/{device_id}/revoke",
        cookies={"session_id": session_token},
        headers={"X-CSRF-Token": csrf_token},
    )
    assert res.status_code == 200
    assert res.json()["ws_closed"] is True
    assert device_id not in ws_manager.active_devices
    assert dummy_ws.closed_code == 1008
