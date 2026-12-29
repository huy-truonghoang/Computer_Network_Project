"""Durable T08 command issuance, retry, and acknowledgement."""

from datetime import datetime, timedelta, timezone
import hashlib
import logging
import hmac
import json
import os
from pathlib import Path
import re
import sys

from fastapi import HTTPException
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from models import ActivityPurgeDevice, ChildDevice, DeviceCommand, DeviceCommandDelivery, DeviceCredential

# T08 also starts as main:app with only server/ogk_server on sys.path.
ROOT = str(Path(__file__).resolve().parents[2])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from contracts.command_protocol import (  # noqa: E402
    COMMAND_TTL, PERMANENT_REASONS, PURGE_COMMAND, RETRYABLE_REASONS, sign_command, utc_text, valid_id,
)
from api.activity_purge import latest_purge  # noqa: E402


RETRY_DELAYS = (2, 4, 8, 15, 30, 60)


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
    db: Session, device_id: int, issued_by: int, command_type: str, payload: dict, *,
    now: datetime | None = None,
) -> DeviceCommand:
    key = device_command_key(db, device_id)
    if key is None:
        raise HTTPException(503, "A paired device and command signing key are required")
    now = datetime.now(timezone.utc) if now is None else now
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


def device_purge_key_tag(db: Session, device_id: int) -> str | None:
    key = device_command_key(db, device_id)
    return hashlib.sha256(key).hexdigest() if key is not None else None


def _ensure_purge_delivery(db: Session, device_id: int, key_tag: str, now: datetime,
                           local_purge: tuple[int, int] | None) -> None:
    for child_id in db.scalars(select(ChildDevice.child_id).filter_by(device_id=device_id)):
        job = latest_purge(db, child_id)
        if job is None:
            continue
        epoch = job.purge_epoch
        target = db.get(ActivityPurgeDevice, (child_id, device_id))
        needs_recovery = local_purge is not None and local_purge[0] == child_id and local_purge[1] < epoch
        if (target is not None and target.acked_epoch == epoch and target.acked_key_tag == key_tag
                and not needs_recovery):
            continue
        attempt = db.get(DeviceCommandDelivery, target.command_id) if target and target.command_id else None
        if attempt is not None and attempt.key_tag == key_tag:
            command = db.get(DeviceCommand, attempt.command_id)
            if (command is not None and json.loads(command.payload)["purge_epoch"] == epoch
                    and attempt.outcome in (None, "nacked") and utc_text(attempt.expires_at) > utc_text(now)):
                continue
        command = queue_command(db, device_id, job.issued_by, PURGE_COMMAND,
                                {"child_id": child_id, "purge_epoch": epoch}, now=now)
        if target is None:
            target = ActivityPurgeDevice(child_id=child_id, device_id=device_id)
            db.add(target)
        target.command_id = command.id
        db.flush()


def claim_due_commands(db: Session, device_id: int, now: datetime, *,
                       local_purge: tuple[int, int] | None = None,
                       immediate: bool = False) -> list[dict]:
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
    _ensure_purge_delivery(db, device_id, tag, now, local_purge)
    if immediate:
        # On a fresh WebSocket connect/reconnect, flush pending unacked commands immediately
        # rather than waiting out an old retry backoff from a dead half-open socket.
        db.execute(write_delivery.where(
            *scope, delivery.key_tag == tag,
            delivery.expires_at > now, delivery.attempts < len(RETRY_DELAYS),
        ).values(next_attempt_at=now))
    due = (
        delivery.outcome.is_(None), delivery.key_tag == tag,
        delivery.expires_at > now, delivery.next_attempt_at <= now,
        delivery.attempts < len(RETRY_DELAYS),
    )
    rows = db.execute(
        select(DeviceCommand, delivery).join(delivery)
        .where(DeviceCommand.device_id == device_id, *due)
        .order_by((DeviceCommand.command_type == PURGE_COMMAND).desc(), DeviceCommand.id).limit(16)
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

    db.execute(text("BEGIN IMMEDIATE"))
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

    timing = None
    if kind == "ack":
        command = db.get(DeviceCommand, command_id)
        if changed.rowcount and command is not None:
            created = command.created_at
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            delivered = command.delivered_at
            if delivered is not None and delivered.tzinfo is None:
                delivered = delivered.replace(tzinfo=timezone.utc)
            timing = command.command_type, created, delivered
        if command is not None and command.command_type == PURGE_COMMAND:
            payload = json.loads(command.payload)
            target = db.get(ActivityPurgeDevice, (payload["child_id"], device_id))
            if target is not None and payload["purge_epoch"] >= target.acked_epoch:
                target.acked_epoch = payload["purge_epoch"]
                target.acked_key_tag = hashlib.sha256(key).hexdigest()
    db.commit()
    if kind == "nack":
        logging.getLogger("uvicorn.error").warning(
            "Command id=%s nack reason=%s retryable=%s",
            command_id, reason, retryable,
        )
    if timing:
        action, created, delivered = timing
        finished = datetime.now(timezone.utc)
        total_ms = (finished - created).total_seconds() * 1000
        if delivered is not None:
            delivery_ms = (delivered - created).total_seconds() * 1000
            exec_ms = (finished - delivered).total_seconds() * 1000
            logging.getLogger("uvicorn.error").info(
                "Command id=%s action=%s issue_to_ack_ms=%.1f delivery_ms=%.1f exec_ms=%.1f",
                command_id, action, total_ms, delivery_ms, exec_ms,
            )
        else:
            logging.getLogger("uvicorn.error").info(
                "Command id=%s action=%s issue_to_ack_ms=%.1f",
                command_id, action, total_ms,
            )
    return {"type": f"{kind}_ok", "command_id": command_id}
