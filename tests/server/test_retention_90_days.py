from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys

SERVER_DIR = Path(__file__).resolve().parents[2] / "server" / "ogk_server"
sys.path.insert(0, str(SERVER_DIR))

os.environ.setdefault("DEVICE_JWT_SECRET", "test-device-jwt-secret-for-retention")

from database import Base, SessionLocal, engine  # noqa: E402
from models import Child, Device, Event, Parent  # noqa: E402
from services.retention_service import purge_expired_activity_data  # noqa: E402


def test_purge_expired_activity_data_90_days():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        parent = Parent(username="parent_ret_1", password_hash="hashed")
        db.add(parent)
        db.flush()

        child = Child(parent_id=parent.id, display_name="Child Ret")
        db.add(child)
        db.flush()

        device = Device(fingerprint="fp-ret-1", device_name="PC-Ret", status="online")
        db.add(device)
        db.flush()

        now = datetime(2026, 12, 6, 0, 0, 0, tzinfo=timezone.utc)
        old_ts = now - timedelta(days=91)
        recent_ts = now - timedelta(days=89)

        db.add_all(
            [
                Event(
                    ts=old_ts,
                    device_id=device.id,
                    child_id=child.id,
                    type="app_start",
                    subject="old_app.exe",
                    duration_sec=100,
                ),
                Event(
                    ts=recent_ts,
                    device_id=device.id,
                    child_id=child.id,
                    type="app_start",
                    subject="recent_app.exe",
                    duration_sec=200,
                ),
            ]
        )
        db.commit()

        result = purge_expired_activity_data(db, retention_days=90, now=now)
        assert result["deleted_events"] >= 1

        remaining_subjects = {
            row.subject
            for row in db.query(Event).filter(Event.device_id == device.id).all()
        }
        assert "old_app.exe" not in remaining_subjects
        assert "recent_app.exe" in remaining_subjects
    finally:
        db.close()
