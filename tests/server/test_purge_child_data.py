from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import sys

from fastapi.testclient import TestClient

SERVER_DIR = Path(__file__).resolve().parents[2] / "server" / "ogk_server"
sys.path.insert(0, str(SERVER_DIR))

os.environ.setdefault("DEVICE_JWT_SECRET", "test-device-jwt-secret-for-purge")
# Lệnh thiết bị được ký HMAC theo contracts/command_protocol (T07) -> cần master key 32 byte hex
os.environ.setdefault("COMMAND_HMAC_MASTER_KEY", "11" * 32)

from database import Base, SessionLocal, engine  # noqa: E402
from main import app, create_access_token, hash_token  # noqa: E402
from models import (  # noqa: E402
    Audit,
    AuthSession,
    Child,
    ChildDevice,
    ChildRequest,
    Device,
    DeviceCredential,
    Event,
    Parent,
)


def _seed_purge_data():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        parent = Parent(username="parent_purge_1", password_hash="hashed")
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

        child = Child(parent_id=parent.id, display_name="Child Purge")
        db.add(child)
        db.flush()

        device = Device(fingerprint="fp-purge-1", device_name="PC-Purge", status="offline")
        db.add(device)
        db.flush()

        db.add(ChildDevice(child_id=child.id, device_id=device.id))
        db.add(
            DeviceCredential(
                device_id=device.id,
                refresh_token_hash=hash_token("refresh-purge-1"),
                device_secret_hash=hash_token("secret-purge-1"),
                refresh_expires_at=datetime.now(timezone.utc) + timedelta(days=30),
            )
        )

        db.add(
            Event(
                ts=datetime.now(timezone.utc),
                device_id=device.id,
                child_id=child.id,
                type="app_start",
                subject="notepad.exe",
                duration_sec=30,
            )
        )
        db.add(
            ChildRequest(
                child_id=child.id,
                device_id=device.id,
                request_type="extra_time",
                requested_minutes=15,
                status="pending",
            )
        )

        db.commit()
        return child.id, device.id, session_token, csrf_token, create_access_token(device.id)
    finally:
        db.close()


def test_purge_child_data_and_offline_heartbeat():
    client = TestClient(app)
    child_id, device_id, session_token, csrf_token, device_token = _seed_purge_data()

    res = client.delete(
        f"/children/{child_id}/data",
        cookies={"session_id": session_token},
        headers={"X-CSRF-Token": csrf_token},
    )
    assert res.status_code == 202
    body = res.json()
    assert body["child_id"] == child_id
    assert body["deleted_events"] == 1
    assert body["deleted_requests"] == 0
    assert body["pending_device_ids"] == [device_id]
    assert body["purge_epoch"] == 1

    db = SessionLocal()
    try:
        assert db.query(Event).filter(Event.child_id == child_id).count() == 0
        assert db.query(ChildRequest).filter(ChildRequest.child_id == child_id).count() == 1
        audit = (
            db.query(Audit)
            .filter(Audit.action == "PURGE_CHILD_DATA", Audit.target_id == str(child_id))
            .first()
        )
        assert audit is not None
        assert json.loads(audit.before_value) == {"events": 1}
        assert json.loads(audit.after_value)["deleted_events"] == 1
    finally:
        db.close()

    # Thiết bị offline -> nhận lệnh purge qua pending_commands của /devices/heartbeat
    hb = client.post(
        "/devices/heartbeat",
        json={"status": "online", "quota_used_sec": 0, "policy_version": 1},
        headers={"Authorization": f"Bearer {device_token}"},
    )
    assert hb.status_code == 200
    pending = hb.json()["pending_commands"]
    assert len(pending) == 1
    assert pending[0]["command_type"] == "purge_events"
    assert pending[0]["payload"] == {"child_id": child_id, "purge_epoch": 1}
