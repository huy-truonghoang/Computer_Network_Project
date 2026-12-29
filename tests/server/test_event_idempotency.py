import os
import sys
from pathlib import Path

from fastapi.testclient import TestClient

SERVER_DIR = Path(__file__).resolve().parents[2] / "server" / "ogk_server"
sys.path.insert(0, str(SERVER_DIR))

os.environ.setdefault("DEVICE_JWT_SECRET", "test-device-jwt-secret-for-t11")

from database import Base, SessionLocal, engine  # noqa: E402
from main import app, create_access_token, hash_token  # noqa: E402
from models import Child, ChildDevice, Device, DeviceCredential, Event, Parent  # noqa: E402


def _setup_device(username: str, fingerprint: str) -> tuple[int, int, str]:
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        parent = Parent(username=username, password_hash="hashed-password")
        db.add(parent)
        db.flush()

        child = Child(parent_id=parent.id, display_name="Child T11")
        db.add(child)
        db.flush()

        device = Device(fingerprint=fingerprint, device_name="PC-T11", status="online")
        db.add(device)
        db.flush()

        db.add(ChildDevice(child_id=child.id, device_id=device.id))
        from datetime import datetime, timedelta, timezone

        db.add(
            DeviceCredential(
                device_id=device.id,
                refresh_token_hash=hash_token(f"refresh-{fingerprint}"),
                device_secret_hash=hash_token(f"secret-{fingerprint}"),
                refresh_expires_at=datetime.now(timezone.utc) + timedelta(days=30),
            )
        )
        db.commit()
        token = create_access_token(device.id)
        return device.id, child.id, token
    finally:
        db.close()


def test_events_batch_idempotency():
    client = TestClient(app)
    device_id, child_id, token = _setup_device("parent_t11_a", "fp-t11-a")
    headers = {"Authorization": f"Bearer {token}"}

    payload = {
        "events": [
            {
                "ts": "2026-12-06T00:00:00Z",
                "device_id": device_id,
                "child_id": child_id,
                "type": "app_start",
                "subject": "notepad.exe",
                "duration_sec": 10,
                "policy_id": "policy_1",
                "client_event_id": "evt-001",
            },
            {
                "ts": "2026-12-06T00:01:00Z",
                "device_id": device_id,
                "child_id": child_id,
                "type": "domain_query",
                "subject": "example.com",
                "duration_sec": 0,
                "policy_id": "policy_1",
                "client_event_id": "evt-002",
            },
        ]
    }

    res1 = client.post("/events/batch", json=payload, headers=headers)
    assert res1.status_code == 201
    body1 = res1.json()
    assert body1["received"] == 2
    assert body1["inserted"] == 2
    assert body1["skipped"] == 0
    assert body1["acked_ids"] == ["evt-001", "evt-002"]

    # Gửi lại cùng batch khi mất mạng -> không lưu trùng
    res2 = client.post("/events/batch", json=payload, headers=headers)
    assert res2.status_code == 201
    body2 = res2.json()
    assert body2["received"] == 2
    assert body2["inserted"] == 0
    assert body2["skipped"] == 2
    assert body2["acked_ids"] == ["evt-001", "evt-002"]
    assert body2["event_ids"] == body1["event_ids"]

    # Gửi event không có client_event_id (nullable) vẫn hoạt động bình thường
    res_null = client.post(
        "/events/batch",
        json={
            "events": [
                {
                    "ts": "2026-12-06T00:02:00Z",
                    "device_id": device_id,
                    "child_id": child_id,
                    "type": "app_stop",
                    "subject": "notepad.exe",
                    "duration_sec": 60,
                    "policy_id": "policy_1",
                }
            ]
        },
        headers=headers,
    )
    assert res_null.status_code == 201
    assert res_null.json()["inserted"] == 1

    # Kiểm tra DB chỉ có đúng 3 bản ghi cho device này
    db = SessionLocal()
    try:
        count = db.query(Event).filter(Event.device_id == device_id).count()
        assert count == 3
    finally:
        db.close()
