"""Durable event receipts used by the T11 ingestion routes."""

from hashlib import sha256
import json

from fastapi import HTTPException
from sqlalchemy import Column, ForeignKey, Integer, String, Table, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from database import Base
from models import Event
from schemas import EventTransport

# Keep receipts separate so purge and retention can preserve dedup.
receipts = Table(
    "event_batch_receipts", Base.metadata,
    Column("device_id", Integer, ForeignKey("devices.id", ondelete="CASCADE"), primary_key=True),
    Column("event_id", String(36), primary_key=True),
    Column("payload_hash", String(64), nullable=False),
    Column("purge_epoch", Integer, nullable=False, server_default="0"),
)


def remember_event(db: Session, event: EventTransport, epoch: int) -> bool:
    """Claim the UUID, or validate a retry in the caller's transaction."""
    client_id = event.client_event_id
    if client_id is None:
        return False
    fingerprint = event_fingerprint(event)
    legacy = db.scalar(select(Event).where(
        Event.device_id == event.device_id, Event.client_event_id == client_id,
    ))
    if legacy is not None:
        legacy_event = EventTransport.model_validate({
            field: getattr(legacy, field) for field in EventTransport.model_fields
        })
        if event_fingerprint(legacy_event) != fingerprint:
            raise HTTPException(409, "Event UUID already belongs to a different payload")
    claim = insert(receipts).values(device_id=event.device_id, event_id=client_id,
                                    payload_hash=fingerprint, purge_epoch=epoch)
    if db.execute(claim.on_conflict_do_nothing().returning(receipts.c.event_id)).scalar_one_or_none() is not None:
        return False
    previous = db.execute(select(receipts.c.payload_hash, receipts.c.purge_epoch).where(
        receipts.c.device_id == event.device_id, receipts.c.event_id == client_id,
    )).one()
    if previous != (fingerprint, epoch):
        raise HTTPException(409, "Event UUID already belongs to a different payload or epoch")
    return True


def event_fingerprint(event: EventTransport) -> str:
    payload = event.model_dump(mode="json", exclude={"client_event_id"})
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode("utf-8")).hexdigest()
