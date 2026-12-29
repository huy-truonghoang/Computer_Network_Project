"""Erase a profile and track remote cleanup without retaining the profile ID."""
from hashlib import sha256
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Column, ForeignKey, Integer, String, Table, cast, delete, func, select, text

from api.activity_purge import require_owned_child
from api.event_batch import receipts
from command_delivery import command_master, derive_command_key
from contracts.profile_erasure import cleanup_token
from database import Base
from pathlib import Path
from models import (
    ActivityPurge, ActivityPurgeDevice, Audit, BudgetSnapshot, Child, ChildDevice,
    ChildRequest, ChildRequestReceipt, DetectedApp, Device, DeviceCommand, DeviceCommandDelivery,
    DeviceCredential, EnrollmentCode, Event, ParentConsent, Policy, RewardEvidence, RewardTask,
)

jobs = Table(
    "profile_erasure_jobs", Base.metadata,
    Column("id", String(36), primary_key=True),
    Column("parent_id", Integer, ForeignKey("parents.id"), nullable=False, index=True),
)
tickets = Table(
    "profile_erasure_tickets", Base.metadata,
    Column("digest", String(64), primary_key=True),
    Column("job_id", String(36), ForeignKey(jobs.c.id), nullable=False, index=True),
)
identity_floor = Table(
    "profile_erasure_identity_floor", Base.metadata,
    Column("kind", String(20), primary_key=True),
    Column("last_id", Integer, nullable=False),
)


def reserve_identity(db, model):
    """Serialize with erasure so a deleted device's ID cannot authenticate again."""
    table = model.__table__
    floor = db.scalar(select(identity_floor.c.last_id).where(identity_floor.c.kind == table.name))
    latest = db.scalar(select(func.max(table.c.id)))
    next_id = max(floor or 0, latest or 0) + 1
    db.execute(text("""
        INSERT INTO profile_erasure_identity_floor(kind, last_id) VALUES (:kind, :last_id)
        ON CONFLICT(kind) DO UPDATE SET last_id=excluded.last_id
    """), {"kind": table.name, "last_id": next_id})
    return next_id


def token_digest(token):
    return sha256(bytes.fromhex(token)).hexdigest()


def describe_jobs(db, parent_id, job_id=None):
    query = (
        select(jobs.c.id, func.count(tickets.c.digest).label("pending_devices"))
        .outerjoin(tickets, tickets.c.job_id == jobs.c.id)
        .where(jobs.c.parent_id == parent_id).group_by(jobs.c.id)
    )
    if job_id is not None:
        query = query.where(jobs.c.id == job_id)
    return [
        {"id": row.id, "pending_devices": row.pending_devices,
         "status": "pending" if row.pending_devices else "complete"}
        for row in db.execute(query)
    ]


def erase_profile(db, child_id, parent_id, request_id):
    request_id = str(UUID(request_id))
    db.execute(text("BEGIN IMMEDIATE"))
    prior = describe_jobs(db, parent_id, request_id)
    if prior:
        return prior[0]
    require_owned_child(db, child_id, parent_id)
    if db.scalar(select(jobs.c.id).where(jobs.c.id == request_id)):
        raise HTTPException(409, "Erasure request ID already in use")
    device_ids = list(db.scalars(select(ChildDevice.device_id).where(ChildDevice.child_id == child_id)))
    if db.scalar(select(ChildDevice.id).where(
        ChildDevice.device_id.in_(device_ids), ChildDevice.child_id != child_id,
    ).limit(1)) is not None:
        raise HTTPException(409, "Cannot erase a historically shared installation automatically")
    credentials = list(db.scalars(select(DeviceCredential).where(DeviceCredential.device_id.in_(device_ids))))
    master = command_master()
    if device_ids and (master is None or len(credentials) != len(device_ids)):
        raise HTTPException(409, "Missing enrollment material required for remote cleanup")
    db.execute(jobs.insert().values(id=request_id, parent_id=parent_id))
    for credential in credentials:
        key = derive_command_key(master, credential.device_id, credential.device_secret_hash)
        db.execute(tickets.insert().values(digest=token_digest(cleanup_token(key)), job_id=request_id))

    db.execute(text("PRAGMA secure_delete = ON"))
    # Record the maximum before touching any primary keys, including older DBs.
    reserve_identity(db, Child)
    if device_ids:
        reserve_identity(db, Device)
    request_scope = select(ChildRequest.id).where(ChildRequest.child_id == child_id)
    reward_scope = select(RewardTask.id).where(RewardTask.child_id == child_id)
    command_scope = select(DeviceCommand.id).where(DeviceCommand.device_id.in_(device_ids))
    for kind, ids in (("child", [child_id]), ("child_policy", [child_id]), ("device", device_ids)):
        db.execute(delete(Audit).where(Audit.target_type == kind, Audit.target_id.in_(map(str, ids))))
    db.execute(delete(Audit).where(Audit.target_type == "child_request",
                                  Audit.target_id.in_(select(cast(ChildRequest.id, String))
                                                      .where(ChildRequest.child_id == child_id))))
    db.execute(delete(Audit).where(Audit.target_type == "reward_task", Audit.target_id.in_(reward_scope)))
    db.execute(delete(ChildRequestReceipt).where(
        ChildRequestReceipt.device_id.in_(device_ids) | ChildRequestReceipt.request_id.in_(request_scope)
    ))
    evidence_files = list(db.scalars(select(RewardEvidence.stored_name).where(RewardEvidence.child_id == child_id)))
    for table in (RewardEvidence, RewardTask, DetectedApp, ActivityPurgeDevice, ActivityPurge, ChildRequest, BudgetSnapshot,
                  Event, Policy, EnrollmentCode, ParentConsent, ChildDevice):
        db.execute(delete(table).where(table.child_id == child_id))
    db.execute(delete(DeviceCommandDelivery).where(DeviceCommandDelivery.command_id.in_(command_scope)))
    db.execute(delete(DeviceCommand).where(DeviceCommand.device_id.in_(device_ids)))
    db.execute(delete(receipts).where(receipts.c.device_id.in_(device_ids)))
    db.execute(delete(DeviceCredential).where(DeviceCredential.device_id.in_(device_ids)))
    db.execute(delete(Device).where(Device.id.in_(device_ids)))
    db.execute(delete(Child).where(Child.id == child_id))
    result = describe_jobs(db, parent_id, request_id)[0]
    db.commit()
    upload_dir = Path("ogk_uploads/rewards").resolve()
    for stored_name in evidence_files:
        try:
            candidate = (upload_dir / stored_name).resolve()
            if candidate.parent == upload_dir:
                candidate.unlink(missing_ok=True)
        except OSError:
            pass
    return result
