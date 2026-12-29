"""T11 activity deletion and the shared Event-ingest barrier."""

from datetime import datetime, timezone
from contextlib import closing

from fastapi import HTTPException
from sqlalchemy import delete, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateIndex, CreateTable

from contracts.command_protocol import MAX_COMMAND_ID
from models import ActivityPurge, ActivityPurgeDevice, Child, ChildDevice, DeviceCommand, DeviceCredential, Event


def migrate_activity_purge(engine: Engine) -> None:
    """Upgrade existing SQLite databases without losing T07 commands or receipts."""
    with closing(engine.raw_connection()) as connection, closing(connection.cursor()) as cursor:
        foreign_keys = cursor.execute("PRAGMA foreign_keys").fetchone()[0]
        cursor.execute("PRAGMA foreign_keys = OFF")
        try:
            cursor.execute("BEGIN IMMEDIATE")
            ddl = cursor.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'device_commands'"
            ).fetchone()[0]
            if "'purge_events'" not in ddl or "'purge'" not in ddl:
                table = DeviceCommand.__table__
                replacement = str(CreateTable(table).compile(engine)).replace(
                    "CREATE TABLE device_commands", "CREATE TABLE device_commands_purge_upgrade", 1,
                )
                columns = ", ".join(column.name for column in table.columns)
                cursor.execute(replacement)
                cursor.execute(f"INSERT INTO device_commands_purge_upgrade ({columns}) "
                               f"SELECT {columns} FROM device_commands")
                cursor.execute("DROP TABLE device_commands")
                cursor.execute("ALTER TABLE device_commands_purge_upgrade RENAME TO device_commands")
                for index in table.indexes:
                    cursor.execute(str(CreateIndex(index).compile(engine)))
            columns = {row[1] for row in cursor.execute("PRAGMA table_info(event_batch_receipts)")}
            if "purge_epoch" not in columns:
                cursor.execute("ALTER TABLE event_batch_receipts ADD COLUMN purge_epoch INTEGER NOT NULL DEFAULT 0")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            if foreign_keys:
                cursor.execute("PRAGMA foreign_keys = ON")


def latest_purge(db: Session, child_id: int) -> ActivityPurge | None:
    return db.scalar(select(ActivityPurge).where(ActivityPurge.child_id == child_id)
                     .order_by(ActivityPurge.purge_epoch.desc()).limit(1))


def purge_state(db: Session, child_id: int, device_id: int, key_tag: str | None) -> tuple[int, int]:
    job = latest_purge(db, child_id)
    if job is None:
        return 0, 0
    target = db.get(ActivityPurgeDevice, (child_id, device_id))
    acked = target.acked_epoch if target is not None and key_tag is not None and target.acked_key_tag == key_tag else 0
    return job.purge_epoch, acked


def require_event_epoch(db: Session, child_id: int, device_id: int, epoch: int,
                        key_tag: str | None) -> None:
    required, acked = purge_state(db, child_id, device_id, key_tag)
    if epoch != required or acked != required:
        raise HTTPException(409, {"code": "purge_required", "purge_epoch": required})


def require_owned_child(db: Session, child_id: int, parent_id: int) -> None:
    child = db.get(Child, child_id)
    if child is None or child.parent_id != parent_id:
        raise HTTPException(404, "Child profile not found")


def request_activity_purge(db: Session, child_id: int, parent_id: int, request_key: str) -> tuple[ActivityPurge, int | None]:
    db.execute(text("BEGIN IMMEDIATE"))
    require_owned_child(db, child_id, parent_id)
    job = db.scalar(select(ActivityPurge).filter_by(child_id=child_id, request_key=request_key))
    if job is not None:
        return job, None
    previous = latest_purge(db, child_id)
    epoch = previous.purge_epoch + 1 if previous else 1
    if epoch > MAX_COMMAND_ID:
        raise HTTPException(409, "Activity purge epoch exhausted")
    job = ActivityPurge(child_id=child_id, purge_epoch=epoch, request_key=request_key,
                        issued_by=parent_id, created_at=datetime.now(timezone.utc))
    db.execute(text("PRAGMA secure_delete = ON"))
    deleted = db.execute(delete(Event).where(Event.child_id == child_id))
    db.add(job)
    db.flush()
    return job, deleted.rowcount


def paired_device_ids(db: Session, child_id: int) -> list[int]:
    """Return active (non-revoked) devices paired with this child profile."""
    return list(db.scalars(
        select(ChildDevice.device_id)
        .join(DeviceCredential, DeviceCredential.device_id == ChildDevice.device_id)
        .where(ChildDevice.child_id == child_id, DeviceCredential.revoked_at.is_(None))
        .order_by(ChildDevice.device_id)
    ))
