"""Durable T08 command issuance, retry, and acknowledgement."""

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sys

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from models import DeviceCommand, DeviceCommandDelivery, DeviceCredential

# T08 also starts as main:app with only server/ogk_server on sys.path.
ROOT = str(Path(__file__).resolve().parents[2])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from contracts.command_protocol import (  # noqa: E402
    COMMAND_TTL, PERMANENT_REASONS, RETRYABLE_REASONS, sign_command, utc_text, valid_id,
)


RETRY_DELAYS = (5, 10, 20, 40, 60, 60)


def command_master() -> bytes | None:
    configured = os.environ.get("COMMAND_HMAC_MASTER_KEY")
    if configured is None:
        return None
    if not re.fullmatch("[0-9a-fA-F]{64}", configured):
        raise HTTPException(503, "Command signing key is misconfigured")
    return bytes.fromhex(configured)


def derive_command_key(master: bytes, device_id: int, credential_hash: str) -> bytes:
    binding = f"ogk/t07/command/v1:{device_id}:{credential_hash}".encode("ascii")
    return hmac.digest(master, binding, "sha256")


def device_command_key(db: Session, device_id: int) -> bytes | None:
    master = command_master()
    if master is None:
        return None
    credential = db.query(DeviceCredential).filter_by(device_id=device_id, revoked_at=None).first()
    if credential is None:
        return None
    return derive_command_key(master, device_id, credential.device_secret_hash)


def queue_command(
    db: Session, device_id: int, issued_by: int, command_type: str, payload: dict,
) -> DeviceCommand:
    key = device_command_key(db, device_id)
    if key is None:
        raise HTTPException(503, "A paired device and command signing key are required")
    now = datetime.now(timezone.utc)
    command = DeviceCommand(
        device_id=device_id, issued_by=issued_by, command_type=command_type,
        payload=json.dumps(payload, ensure_ascii=False, allow_nan=False), created_at=now,
    )
    db.add(command)
    db.flush()
    db.add(DeviceCommandDelivery(
        command_id=command.id, key_tag=hashlib.sha256(key).hexdigest(),
        expires_at=now + COMMAND_TTL, next_attempt_at=now,
    ))
    return command


def command_envelope(command: DeviceCommand, delivery: DeviceCommandDelivery, key: bytes) -> dict:
    message = {
        "type": "command",
        "command_id": command.id,
        "device_id": command.device_id,
        "command_type": command.command_type,
        "payload": json.loads(command.payload),
        "created_at": utc_text(command.created_at),
        "expires_at": utc_text(delivery.expires_at),
    }
    return {**message, "signature": sign_command(message, key)}


def claim_due_commands(db: Session, device_id: int, now: datetime) -> list[dict]:
    key = device_command_key(db, device_id)
    if key is None:
        return []
    delivery = DeviceCommandDelivery
    scope = (
        delivery.command_id.in_(select(DeviceCommand.id).where(DeviceCommand.device_id == device_id)),
        delivery.outcome.is_(None),
    )
    write_delivery = update(delivery).execution_options(synchronize_session=False)
    db.execute(write_delivery.where(*scope, delivery.expires_at <= now).values(outcome="expired"))
    db.execute(write_delivery.where(
        *scope, delivery.attempts >= len(RETRY_DELAYS), delivery.next_attempt_at <= now,
    ).values(outcome="exhausted"))
    tag = hashlib.sha256(key).hexdigest()
    due = (
        delivery.outcome.is_(None), delivery.key_tag == tag,
        delivery.expires_at > now, delivery.next_attempt_at <= now,
        delivery.attempts < len(RETRY_DELAYS),
    )
    rows = db.execute(
        select(DeviceCommand, delivery).join(delivery)
        .where(DeviceCommand.device_id == device_id, *due)
        .order_by(DeviceCommand.id).limit(16)
    )
    messages = []
    for command, attempt in rows:
        prior = attempt.attempts
        claimed = db.execute(write_delivery.where(
            delivery.command_id == command.id, delivery.attempts == prior, *due,
        ).values(
            attempts=prior + 1,
            next_attempt_at=now + timedelta(seconds=RETRY_DELAYS[prior]),
        ))
        if claimed.rowcount:
            command.status = "delivered"
            if command.delivered_at is None:
                command.delivered_at = now
            messages.append(command_envelope(command, attempt, key))
    return messages


def record_command_result(db: Session, device_id: int, result: dict) -> dict:
    command_id = result.get("command_id")
    kind = result.get("type")
    reason = result.get("reason")
    retryable = result.get("retryable", False)
    if not valid_id(command_id) or kind not in ("ack", "nack") or type(retryable) is not bool:
        raise HTTPException(422, "Invalid command result")
    if kind == "ack" and (reason is not None or retryable):
        raise HTTPException(422, "ACK cannot carry a rejection")
    if kind == "nack" and (
        not isinstance(reason, str) or reason not in (RETRYABLE_REASONS if retryable else PERMANENT_REASONS)
    ):
        raise HTTPException(422, "Invalid NACK reason")

    key = device_command_key(db, device_id)
    if key is None:
        raise HTTPException(503, "Command signing is unavailable")
    delivery = DeviceCommandDelivery
    scope = (
        delivery.command_id == command_id, delivery.attempts > 0,
        delivery.key_tag == hashlib.sha256(key).hexdigest(),
        delivery.command_id.in_(select(DeviceCommand.id).where(DeviceCommand.device_id == device_id)),
    )
    # A late result can record a real execution after delivery stopped. It cannot restart delivery.
    open_outcome = delivery.outcome.is_(None) | delivery.outcome.in_(("expired", "exhausted"))
    outcome = "acked" if kind == "ack" else "nacked"
    changed = db.execute(update(delivery).where(
        *scope, delivery.outcome.is_(None) if retryable else open_outcome,
    ).values(**({"reason": reason} if retryable else {"outcome": outcome, "reason": reason})))
    if changed.rowcount and outcome == "acked":
        db.execute(update(DeviceCommand).where(DeviceCommand.id == command_id).values(
            status="acked", acked_at=datetime.now(timezone.utc),
        ))
    if not changed.rowcount:
        saved = db.execute(select(delivery).where(*scope)).scalar_one_or_none()
        if saved is None:
            raise HTTPException(404, "Command was not delivered to this device")
        if not retryable and (saved.outcome != outcome or saved.reason != reason):
            raise HTTPException(409, "Command already has a different result")

    db.commit()
    return {"type": f"{kind}_ok", "command_id": command_id}
