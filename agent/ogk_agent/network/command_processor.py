"""Verify command envelopes and commit a local effect and outcome together."""

from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import logging
from pathlib import Path
import sqlite3
import threading
import time
from urllib.error import HTTPError
from typing import Protocol
from agent.ogk_agent.network.device_client import DeviceClient

from contracts.command_protocol import (
    COMMAND_TYPES, CommandResult, InvalidCommand, canonical_json, valid_id, verify_command,
)


CommandHandler = Callable[[sqlite3.Connection, dict], dict]
logger = logging.getLogger(__name__)
CLOCK_SKEW = timedelta(seconds=5)


class CommandConsumer(Protocol):
    def process(self, message: dict, *, now: datetime | None = None) -> CommandResult | None: ...

    def report_heartbeat(self, device: DeviceClient, commands: list[dict]) -> None: ...


def report_command_results(consumer: CommandConsumer, device: DeviceClient, commands: list[dict]) -> None:
    for message in commands:
        if isinstance(message, dict) and (result := consumer.process(message)) is not None:
            try:
                device.request("/devices/commands/result", method="POST", payload=result.message())
                logger.info("Heartbeat command id=%s result=%s delivered", result.command_id, result.reason or "ack")
            except HTTPError as error:
                error.close()
                logger.warning("Command result not confirmed (HTTP %s)", error.code)
            except OSError as error:
                logger.warning("Command result not confirmed (%s)", type(error).__name__)


class CommandRejected(Exception):
    def __init__(self, *, retryable: bool = False) -> None:
        self.retryable = retryable


def _keep_transaction(action, *_):
    if action in (sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_SAVEPOINT):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


class ServerClock:
    """Thread-safe UTC clock anchored to authenticated server timestamps and monotonic time."""

    def __init__(self, *, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._server_utc: datetime | None = None
        self._observed_at: float = 0.0

    def observe(self, server_time: str | datetime | None) -> bool:
        if server_time is None:
            return False
        try:
            if isinstance(server_time, datetime):
                parsed = server_time
            elif isinstance(server_time, str) and server_time.strip():
                text = server_time.strip()
                if text.endswith("Z"):
                    text = text[:-1] + "+00:00"
                parsed = datetime.fromisoformat(text)
            else:
                return False
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            else:
                parsed = parsed.astimezone(timezone.utc)
        except (ValueError, TypeError, OverflowError):
            return False
        with self._lock:
            self._server_utc = parsed
            self._observed_at = self._monotonic()
        return True

    def now(self) -> datetime:
        with self._lock:
            if self._server_utc is None:
                return datetime.now(timezone.utc)
            elapsed = max(0.0, self._monotonic() - self._observed_at)
            return self._server_utc + timedelta(seconds=elapsed)

    def reset(self) -> None:
        with self._lock:
            self._server_utc = None
            self._observed_at = 0.0


class CommandProcessor:
    def __init__(
        self,
        path: Path,
        device_id: int,
        key: bytes,
        handler: CommandHandler,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not valid_id(device_id) or len(key) != 32:
            raise ValueError("Invalid device identity or command key")
        self._path = path
        self._device_id = device_id
        self._key = key
        self._handler = handler
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS command_results (
                    device_id INTEGER NOT NULL,
                    command_id INTEGER NOT NULL,
                    fingerprint TEXT NOT NULL,
                    reason TEXT,
                    result_json TEXT NOT NULL,
                    PRIMARY KEY (device_id, command_id)
                )
            """)

    def process(self, message: dict, *, now: datetime | None = None) -> CommandResult | None:
        command_id = message.get("command_id")
        if not valid_id(command_id):
            return None
        try:
            fields, created, expires = verify_command(message, self._key, self._device_id)
        except InvalidCommand as error:
            return CommandResult(command_id, error.reason)

        fingerprint = hashlib.sha256(canonical_json(fields).encode("utf-8")).hexdigest()
        reason: str | None
        try:
            with closing(sqlite3.connect(self._path, timeout=2.0)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                existing = db.execute(
                    "SELECT fingerprint, reason FROM command_results WHERE device_id = ? AND command_id = ?",
                    (self._device_id, command_id),
                ).fetchone()
                if existing is not None:
                    reason = existing[1] if hmac.compare_digest(existing[0], fingerprint) else "command_conflict"
                    return CommandResult(command_id, reason)

                moment = now if now is not None else self._clock()
                if moment + CLOCK_SKEW < created:
                    logger.warning("Command id=%s not_yet_valid skew_sec=%.2f", command_id, (created - moment).total_seconds())
                    return CommandResult(command_id, "not_yet_valid")
                if moment >= expires:
                    logger.warning("Command id=%s expired overdue_sec=%.2f", command_id, (moment - expires).total_seconds())
                    reason, serialized = "expired", "{}"
                elif fields["command_type"] not in COMMAND_TYPES:
                    reason, serialized = "rejected", "{}"
                else:
                    reason, serialized = self._execute(db, fields)
                if reason != "temporary_failure":
                    db.execute(
                        "INSERT INTO command_results VALUES (?, ?, ?, ?, ?)",
                        (self._device_id, command_id, fingerprint, reason, serialized),
                    )
                return CommandResult(command_id, reason)
        except sqlite3.Error:
            logger.warning("Command transaction failed for id=%s", command_id)
            return CommandResult(command_id, "temporary_failure")

    def _execute(self, db: sqlite3.Connection, fields: dict) -> tuple[str | None, str]:
        # The callback writes effects to this connection. External effects are outside this contract.
        db.execute("SAVEPOINT command_effect")
        db.set_authorizer(_keep_transaction)
        reason: str | None = None
        serialized = "{}"
        try:
            result = self._handler(db, fields)
            if not isinstance(result, dict):
                raise TypeError("Command handler must return a JSON object")
            serialized = canonical_json(result)
        except CommandRejected as error:
            reason = "temporary_failure" if error.retryable else "rejected"
        except Exception as error:
            logger.warning("Command handler failed (%s)", type(error).__name__)
            reason = "temporary_failure"
        finally:
            db.set_authorizer(None)
        if reason is not None:
            db.execute("ROLLBACK TO command_effect")
        db.execute("RELEASE command_effect")
        return reason, serialized

    def report_heartbeat(self, device: DeviceClient, commands: list[dict]) -> None:
        report_command_results(self, device, commands)
