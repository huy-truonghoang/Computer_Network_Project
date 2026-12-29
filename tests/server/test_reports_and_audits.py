from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import secrets
import sys

from fastapi.testclient import TestClient

SERVER_DIR = Path(__file__).resolve().parents[2] / "server" / "ogk_server"
sys.path.insert(0, str(SERVER_DIR))

os.environ.setdefault("DEVICE_JWT_SECRET", "test-device-jwt-secret-for-reports")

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


def _seed_report_data():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        parent = Parent(username="parent_rep_1", password_hash="hashed")
        db.add(parent)
        db.flush()

        session_token = secrets.token_urlsafe(16)
        db.add(
            AuthSession(
                parent_id=parent.id,
                session_token_hash=hash_token(session_token),
                csrf_token_hash=hash_token("csrf"),
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
        )

        child = Child(parent_id=parent.id, display_name="Child Rep")
        db.add(child)
        db.flush()

        device = Device(fingerprint="fp-rep-1", device_name="PC-Rep", status="online")
        db.add(device)
        db.flush()

        db.add(ChildDevice(child_id=child.id, device_id=device.id))
        db.add(
            DeviceCredential(
                device_id=device.id,
                refresh_token_hash=hash_token("refresh-rep-1"),
                device_secret_hash=hash_token("secret-rep-1"),
                refresh_expires_at=datetime.now(timezone.utc) + timedelta(days=30),
            )
        )

        # 2026-12-05T18:00:00Z == 2026-12-06T01:00:00+07:00 (thuộc ngày 2026-12-06 ở Asia/Ho_Chi_Minh)
        ts_vn_dec06 = datetime(2026, 12, 5, 18, 0, 0, tzinfo=timezone.utc)
        db.add_all(
            [
                Event(
                    ts=ts_vn_dec06,
                    device_id=device.id,
                    child_id=child.id,
                    type="app_stop",
                    subject="code.exe",
                    duration_sec=1200,
                    policy_id="pol_1",
                ),
                Event(
                    ts=ts_vn_dec06,
                    device_id=device.id,
                    child_id=child.id,
                    type="domain_query",
                    subject="wikipedia.org",
                    duration_sec=0,
                    policy_id="pol_1",
                ),
                Event(
                    ts=ts_vn_dec06,
                    device_id=device.id,
                    child_id=child.id,
                    type="blocked_domain",
                    subject="badsite.example",
                    duration_sec=0,
                    policy_id="pol_1",
                ),
            ]
        )

        db.add(
            ChildRequest(
                child_id=child.id,
                device_id=device.id,
                request_type="extra_time",
                requested_minutes=15,
                status="pending",
                created_at=ts_vn_dec06,
            )
        )

        db.add(
            Audit(
                actor_id=parent.id,
                action="UPDATE_POLICY",
                target_type="child_policy",
                target_id=str(child.id),
                before_value="{}",
                after_value='{"grace_period_sec": 60}',
            )
        )

        db.commit()
        device_token = create_access_token(device.id)
        return child.id, session_token, device_token
    finally:
        db.close()


def test_parent_and_child_receive_identical_reports_and_audits():
    client = TestClient(app)
    child_id, session_token, device_token = _seed_report_data()

    parent_res = client.get(
        f"/children/{child_id}/reports?period=day&date=2026-12-06&timezone=Asia/Ho_Chi_Minh",
        cookies={"session_id": session_token},
    )
    assert parent_res.status_code == 200

    child_res = client.get(
        "/devices/reports?period=day&date=2026-12-06&timezone=Asia/Ho_Chi_Minh",
        headers={"Authorization": f"Bearer {device_token}"},
    )
    assert child_res.status_code == 200

    assert parent_res.json() == child_res.json()
    report = parent_res.json()
    assert report["total_duration_sec"] == 1200
    assert report["top_apps"][0]["subject"] == "code.exe"
    assert report["top_domains"][0]["subject"] == "wikipedia.org"
    assert report["blocks"]["blocked_domain"] == 1
    assert report["requests"]["pending"] == 1

    parent_audits = client.get(
        f"/children/{child_id}/audits",
        cookies={"session_id": session_token},
    )
    child_audits = client.get(
        "/devices/audits",
        headers={"Authorization": f"Bearer {device_token}"},
    )
    assert parent_audits.status_code == 200
    assert child_audits.status_code == 200
    assert parent_audits.json() == child_audits.json()
    assert len(child_audits.json()["items"]) == 1
    assert child_audits.json()["total"] == 1
