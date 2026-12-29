"""Shared T07 command encoding, signing, and verification."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hmac
import json
import re
from typing import TypeGuard


COMMAND_TTL = timedelta(minutes=5)
SIGNED_FIELDS = ("command_id", "device_id", "command_type", "payload", "created_at", "expires_at")
PURGE_COMMAND = "purge_events"
COMMAND_TYPES = {"lock", "unlock", "add_time", PURGE_COMMAND}
RETRYABLE_REASONS = {"invalid_signature", "wrong_device", "invalid_command", "not_yet_valid", "temporary_failure"}
PERMANENT_REASONS = {"expired", "rejected", "command_conflict"}
MAX_COMMAND_ID = (1 << 63) - 1


class InvalidCommand(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class CommandResult:
    command_id: int
    reason: str | None = None

    def message(self) -> dict:
        if self.reason is None:
            return {"type": "ack", "command_id": self.command_id}
        return {
            "type": "nack",
            "command_id": self.command_id,
            "reason": self.reason,
            "retryable": self.reason in RETRYABLE_REASONS,
        }


def valid_id(value: object) -> TypeGuard[int]:
    return type(value) is int and 1 <= value <= MAX_COMMAND_ID


def utc_text(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)  # SQLite stores server timestamps as UTC.
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def sign_command(message: dict, key: bytes) -> str:
    if len(key) != 32:
        raise ValueError("Command HMAC key must contain 32 bytes")
    signed = {field: message[field] for field in SIGNED_FIELDS}
    return hmac.digest(key, canonical_json(signed).encode("utf-8"), "sha256").hex()


def verify_command(message: dict, key: bytes, device_id: int) -> tuple[dict, datetime, datetime]:
    if any(field not in message for field in SIGNED_FIELDS):
        raise InvalidCommand("invalid_command")
    fields = {field: message[field] for field in SIGNED_FIELDS}
    if (not valid_id(fields["command_id"]) or not valid_id(fields["device_id"])
            or not isinstance(fields["command_type"], str) or not isinstance(fields["payload"], dict)):
        raise InvalidCommand("invalid_command")
    signature = message.get("signature")
    if not isinstance(signature, str) or not re.fullmatch("[0-9a-f]{64}", signature):
        raise InvalidCommand("invalid_signature")
    try:
        expected = sign_command(fields, key)
    except (ValueError, TypeError, RecursionError):
        raise InvalidCommand("invalid_command") from None
    if not hmac.compare_digest(expected, signature):
        raise InvalidCommand("invalid_signature")
    if fields["device_id"] != device_id:
        raise InvalidCommand("wrong_device")

    try:
        created, expires = (datetime.fromisoformat(fields[name]) for name in ("created_at", "expires_at"))
        if any(value.tzinfo is None or utc_text(value) != fields[name]
               for name, value in (("created_at", created), ("expires_at", expires))):
            raise ValueError("noncanonical timestamp")
        if not timedelta(0) < expires - created <= COMMAND_TTL:
            raise ValueError("invalid validity window")
    except (ValueError, TypeError, OverflowError):
        raise InvalidCommand("invalid_command") from None
    return fields, created, expires
