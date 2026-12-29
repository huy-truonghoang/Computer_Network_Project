from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import secrets
import sys

from fastapi.testclient import TestClient

SERVER_DIR = Path(__file__).resolve().parents[2] / "server" / "ogk_server"
sys.path.insert(0, str(SERVER_DIR))

os.environ.setdefault("DEVICE_JWT_SECRET", "test-device-jwt-secret-for-s04")

from database import Base, SessionLocal, engine  # noqa: E402
from main import app, create_access_token, hash_token, rate_limiter  # noqa: E402
from models import (  # noqa: E402
    AuthSession,
    Child,
    ChildDevice,
    ChildRequest,
    Device,
    DeviceCredential,
    Event,
    Parent,
)


def _seed_pagination_data():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        parent = Parent(username="parent_s04", password_hash="hashed")
        db.add(parent)
        db.flush()

        session_token = secrets.token_urlsafe(16)
        db.add(
            AuthSession(
                parent_id=parent.id,
                session_token_hash=hash_token(session_token),
                csrf_token_hash=hash_token("csrf-s04"),
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
        )

        child = Child(parent_id=parent.id, display_name="Child S04")
        db.add(child)
        db.flush()

        device = Device(fingerprint="fp-s04", device_name="PC-S04", status="online")
        db.add(device)
        db.flush()

        db.add(ChildDevice(child_id=child.id, device_id=device.id))
        db.add(
            DeviceCredential(
                device_id=device.id,
                refresh_token_hash=hash_token("refresh-s04"),
                device_secret_hash=hash_token("secret-s04"),
                refresh_expires_at=datetime.now(timezone.utc) + timedelta(days=30),
            )
        )

        base_ts = datetime(2026, 12, 6, 1, 0, 0, tzinfo=timezone.utc)
        for i in range(5):
            # 2 event cùng ts để kiểm tra ORDER BY ts DESC, id DESC không trùng/sót
            ts = base_ts + timedelta(minutes=i // 2)
            db.add(
                Event(
                    ts=ts,
                    device_id=device.id,
                    child_id=child.id,
                    type="app_start",
                    subject=f"app_{i}.exe",
                    duration_sec=10,
                )
            )
            db.add(
                ChildRequest(
                    child_id=child.id,
                    device_id=device.id,
                    request_type="extra_time",
                    requested_minutes=15,
                    status="pending",
                    created_at=ts,
                )
            )

        db.commit()
        return child.id, session_token, create_access_token(device.id)
    finally:
        db.close()


def test_pagination_no_duplicates_or_gaps():
    rate_limiter.configure(max_requests=100, window_seconds=60)
    client = TestClient(app)
    child_id, session_token, device_token = _seed_pagination_data()

    p1 = client.get(
        f"/children/{child_id}/events?page=1&limit=2",
        cookies={"session_id": session_token},
    )
    p2 = client.get(
        f"/children/{child_id}/events?page=2&limit=2",
        cookies={"session_id": session_token},
    )
    p3 = client.get(
        f"/children/{child_id}/events?page=3&limit=2",
        cookies={"session_id": session_token},
    )
    assert p1.status_code == 200
    assert p2.status_code == 200
    assert p3.status_code == 200

    b1, b2, b3 = p1.json(), p2.json(), p3.json()
    assert b1["total"] == 5
    assert b1["total_pages"] == 3
    assert len(b1["items"]) == 2
    assert len(b2["items"]) == 2
    assert len(b3["items"]) == 1

    all_ids = [item["id"] for item in (b1["items"] + b2["items"] + b3["items"])]
    assert len(all_ids) == len(set(all_ids)) == 5
    assert all_ids == sorted(all_ids, reverse=True)

    # Child-view requests pagination
    req_p1 = client.get(
        "/devices/requests?page=1&limit=3",
        headers={"Authorization": f"Bearer {device_token}"},
    )
    assert req_p1.status_code == 200
    assert req_p1.json()["total"] == 5
    assert req_p1.json()["total_pages"] == 2
    assert len(req_p1.json()["items"]) == 3


def test_rate_limiter_returns_429():
    rate_limiter.configure(max_requests=3, window_seconds=60)
    client = TestClient(app)

    for _ in range(3):
        res = client.get("/devices/requests")
        assert res.status_code == 401  # Chưa qua ngưỡng vẫn vào route bình thường

    blocked = client.get("/devices/requests")
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers

    # Khôi phục cấu hình mặc định
    rate_limiter.configure(max_requests=120, window_seconds=60)
