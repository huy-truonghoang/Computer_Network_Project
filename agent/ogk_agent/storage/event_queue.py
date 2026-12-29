"""Durable local outbox. Event payloads retain the Server's seven-field schema.

Each operation owns its SQLite connection; no connection is shared across threads.
Local retention removes expired acknowledged payloads and keeps UUID receipts.
"""

from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
import hashlib
import logging
import math
from pathlib import Path
import sqlite3
import time
from collections.abc import Sequence
from threading import Event, Lock
from typing import Literal, TypedDict, get_args
from uuid import UUID, uuid4

from contracts.command_protocol import MAX_COMMAND_ID
from contracts.event_batch import batch_key


EventType = Literal[
    "app_start", "app_stop", "domain_query", "blocked_app", "blocked_domain",
    "quota_warning", "locked", "unlock_request", "override_granted",
]
EVENT_TYPES = frozenset(get_args(EventType))
SQLITE_TIMEOUT_SEC = 5.0
DNS_DEDUP_SECONDS = 60.0
DNS_MAX_DECISIONS_PER_MINUTE = 60  # A blocked decision produces two Event rows.
APP_MAX_STARTS_PER_MINUTE = 60
EVENT_RETENTION = timedelta(days=90)
PURGE_INTERVAL_SECONDS = 24 * 60 * 60
PURGE_BATCH_SIZE = 500
FOREGROUND_FLUSH_SECONDS = 60.0
FOREGROUND_ACTIVE_KEY = "foreground:active"
LOG = logging.getLogger(__name__)


class EventPayload(TypedDict):
    ts: str
    device_id: int
    child_id: int
    type: EventType
    subject: str
    duration_sec: int
    policy_id: str | None


@dataclass(frozen=True)
class QueuedEvent:
    # This identifier is queue metadata, never an eighth Event field.
    event_id: str
    event: EventPayload
    purge_epoch: int = 0


def _serialize(record: QueuedEvent) -> str:
    if not isinstance(record.event_id, str) or str(UUID(record.event_id)) != record.event_id:
        raise ValueError("Invalid local event identifier")
    if type(record.purge_epoch) is not int or not 0 <= record.purge_epoch <= MAX_COMMAND_ID:
        raise ValueError("Invalid local purge epoch")
    event = record.event
    if set(event) != set(EventPayload.__annotations__):
        raise ValueError("An Event must contain exactly seven contract fields")
    if any(type(value) is not int or value <= 0 for value in (event["device_id"], event["child_id"])):
        raise ValueError("Event identity must come from enrollment")
    if not isinstance(event["type"], str) or event["type"] not in EVENT_TYPES:
        raise ValueError("Unsupported Event type")
    if type(event["duration_sec"]) is not int or event["duration_sec"] < 0:
        raise ValueError("Event duration must be a non-negative integer in seconds")
    from contracts.event_privacy import subject_for
    subject = event["subject"]
    if not isinstance(subject, str) or subject_for(event["type"], subject) != subject:
        raise ValueError("Activity subject must already be minimized")
    if (not isinstance(subject, str) or len(subject) > 255
            or any(ord(char) < 32 or ord(char) == 127 for char in subject)):
        raise ValueError("Invalid Event subject")
    policy_id = event["policy_id"]
    if policy_id is not None and (not isinstance(policy_id, str) or not policy_id):
        raise ValueError("Invalid Event policy identifier")
    if not isinstance(event["ts"], str):
        raise ValueError("Event timestamp must be an ISO-8601 string")
    moment = datetime.fromisoformat(event["ts"])
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("Event timestamp must include its timezone")
    return json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def insert_event(connection: sqlite3.Connection, record: QueuedEvent) -> bool:
    """Join the caller's transaction without committing its quota/command state."""
    payload = _serialize(record)
    device_id, child_id = record.event["device_id"], record.event["child_id"]
    epoch = _read_epoch(connection, device_id, child_id)
    if record.purge_epoch < epoch:
        return False
    if record.purge_epoch != epoch:
        raise ValueError("Event was collected in an unknown purge epoch")
    receipt = connection.execute(
        "SELECT device_id, child_id, payload_hash FROM event_purge_receipts WHERE event_id = ?",
        (record.event_id,),
    ).fetchone()
    if receipt is not None:
        if receipt != (device_id, child_id, hashlib.sha256(payload.encode("utf-8")).hexdigest()):
            raise ValueError("Local event identifier already belongs to a different Event")
        return True  # The payload was already acknowledged and purged.
    connection.execute(
        "INSERT INTO event_queue (event_id, device_id, child_id, event_json, purge_epoch) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(event_id) DO NOTHING",
        (record.event_id, device_id, child_id, payload, epoch),
    )
    row = connection.execute(
        "SELECT event_json FROM event_queue WHERE event_id = ?", (record.event_id,),
    ).fetchone()
    if row is None or row[0] != payload:
        raise ValueError("Local event identifier already belongs to a different Event")
    return True


def _read_epoch(db: sqlite3.Connection, device_id: int, child_id: int) -> int:
    row = db.execute(
        "SELECT purge_epoch FROM event_queue_epoch WHERE device_id = ? AND child_id = ?",
        (device_id, child_id),
    ).fetchone()
    return int(row[0]) if row is not None else 0


class EventQueue:
    def __init__(self, path: Path, device_id: int, child_id: int, *, expire_pending: bool = False) -> None:
        # Production expiry covers offline records too. Manual ACK cleanup can
        # still be used by callers without discarding the pending queue.
        self.expire_pending = expire_pending
        self._dns_dedup_lock = Lock()
        self._dns_dedup_cache: dict[tuple[bool, str], float] = {}
        self._dns_dedup_epoch: int | None = None
        if any(type(value) is not int or value <= 0 for value in (device_id, child_id)):
            raise ValueError("Event queue requires an enrolled device and child")
        self.path = path
        self.device_id, self.child_id = device_id, child_id
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=SQLITE_TIMEOUT_SEC)) as wal_conn:
            try:
                wal_conn.execute("PRAGMA journal_mode=WAL")
                wal_conn.execute("PRAGMA synchronous=NORMAL")
                wal_conn.execute("PRAGMA busy_timeout=3000")
            except sqlite3.Error:
                pass
        with self._transaction() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS event_queue (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL UNIQUE,
                    device_id INTEGER NOT NULL,
                    child_id INTEGER NOT NULL,
                    event_json TEXT NOT NULL,
                    synced_at TEXT,
                    purge_epoch INTEGER NOT NULL DEFAULT 0
                )
            """)
            columns = {row[1] for row in connection.execute("PRAGMA table_info(event_queue)")}
            if "synced_at" not in columns:
                connection.execute("ALTER TABLE event_queue ADD COLUMN synced_at TEXT")
            if "purge_epoch" not in columns:
                connection.execute("ALTER TABLE event_queue ADD COLUMN purge_epoch INTEGER NOT NULL DEFAULT 0")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS event_queue_epoch (
                    device_id INTEGER NOT NULL,
                    child_id INTEGER NOT NULL,
                    purge_epoch INTEGER NOT NULL,
                    PRIMARY KEY (device_id, child_id)
                )
            """)
            connection.execute("""
                CREATE INDEX IF NOT EXISTS event_queue_identity
                ON event_queue (device_id, child_id, sequence)
            """)
            connection.execute("""
                CREATE INDEX IF NOT EXISTS event_queue_pending
                ON event_queue (device_id, child_id, sequence) WHERE synced_at IS NULL
            """)
            connection.execute("""
                CREATE INDEX IF NOT EXISTS event_queue_acked
                ON event_queue (device_id, child_id, sequence) WHERE synced_at IS NOT NULL
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS event_purge_receipts (
                    event_id TEXT PRIMARY KEY NOT NULL,
                    device_id INTEGER NOT NULL,
                    child_id INTEGER NOT NULL,
                    payload_hash TEXT NOT NULL
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS event_collection_state (
                    device_id INTEGER NOT NULL,
                    child_id INTEGER NOT NULL,
                    collection_key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    PRIMARY KEY (device_id, child_id, collection_key)
                )
            """)

    @contextmanager
    def _transaction(self, connection: sqlite3.Connection | None = None):
        if connection is not None:
            if not connection.in_transaction:
                raise ValueError("An explicit transaction is required for atomic event effects")
            yield connection
        else:
            with closing(sqlite3.connect(self.path, timeout=SQLITE_TIMEOUT_SEC)) as db, db:
                db.execute("PRAGMA synchronous = FULL")
                db.execute("BEGIN IMMEDIATE")
                yield db

    def _read_mark(self, db: sqlite3.Connection, key: str) -> str | None:
        row = db.execute(
            "SELECT value FROM event_collection_state WHERE device_id = ? AND child_id = ? AND collection_key = ?",
            (self.device_id, self.child_id, key),
        ).fetchone()
        return row[0] if row is not None else None

    def _write_mark(self, db: sqlite3.Connection, key: str, value: str) -> None:
        db.execute(
            "INSERT INTO event_collection_state VALUES (?, ?, ?, ?) "
            "ON CONFLICT(device_id, child_id, collection_key) DO UPDATE SET value = excluded.value",
            (self.device_id, self.child_id, key, value),
        )

    def prepare(self, event_type: EventType, subject: str, *, policy_id: str | None,
                duration_sec: int = 0, purge_epoch: int | None = None) -> QueuedEvent:
        epoch = self.current_epoch() if purge_epoch is None else purge_epoch
        record = QueuedEvent(str(uuid4()), {
            "ts": datetime.now(timezone.utc).isoformat(),
            "device_id": self.device_id, "child_id": self.child_id,
            "type": event_type, "subject": subject,
            "duration_sec": duration_sec, "policy_id": policy_id,
        }, epoch)
        _serialize(record)
        return record

    def enqueue(self, record: QueuedEvent, *, connection: sqlite3.Connection | None = None) -> bool:
        if (record.event["device_id"], record.event["child_id"]) != (self.device_id, self.child_id):
            raise ValueError("Event does not belong to this queue's enrollment")
        with self._transaction(connection) as db:
            return insert_event(db, record)

    def current_epoch(self, connection: sqlite3.Connection | None = None) -> int:
        if connection is not None:
            return _read_epoch(connection, self.device_id, self.child_id)
        with closing(sqlite3.connect(self.path, timeout=SQLITE_TIMEOUT_SEC)) as db:
            return _read_epoch(db, self.device_id, self.child_id)

    def apply_server_purge(self, connection: sqlite3.Connection, epoch: int) -> int:
        with self._transaction(connection) as db:
            current = self.current_epoch(db)
            if epoch <= current:
                return current
            db.execute("PRAGMA secure_delete = ON")
            db.execute(
                "DELETE FROM event_queue WHERE device_id = ? AND child_id = ? AND purge_epoch < ?",
                (self.device_id, self.child_id, epoch),
            )
            db.execute(
                "INSERT INTO event_queue_epoch VALUES (?, ?, ?) "
                "ON CONFLICT(device_id, child_id) DO UPDATE SET purge_epoch = excluded.purge_epoch",
                (self.device_id, self.child_id, epoch),
            )
            db.execute("DELETE FROM event_collection_state WHERE device_id=? AND child_id=? "
                       "AND collection_key LIKE 'foreground:%'", (self.device_id, self.child_id))
            with self._dns_dedup_lock:
                self._dns_dedup_cache.clear()
                self._dns_dedup_epoch = epoch
            return epoch

    def record_once(self, record: QueuedEvent, key: str, *,
                    connection: sqlite3.Connection | None = None) -> bool:
        # Process IDs/start times and rule IDs are not stored as plain metadata.
        marker = "once:" + hashlib.sha256(key.encode("utf-8")).hexdigest()
        with self._transaction(connection) as db:
            if self._read_mark(db, marker) is not None:
                return False
            if not self.enqueue(record, connection=db):
                return False
            self._write_mark(db, marker, "1")
        return True

    def _flush_foreground_state(self, connection: sqlite3.Connection, state: dict, current_epoch: int) -> bool:
        connection.execute(
            "DELETE FROM event_collection_state WHERE device_id=? AND child_id=? AND collection_key=?",
            (self.device_id, self.child_id, FOREGROUND_ACTIVE_KEY),
        )
        if state.get("epoch") != current_epoch:
            return False
        subject = state["subject"]
        day_iso = state["day"]
        day_obj = date.fromisoformat(day_iso)
        cutoff = "foreground:carry:" + (day_obj - timedelta(days=90)).isoformat()
        connection.execute(
            "DELETE FROM event_collection_state WHERE device_id=? AND child_id=? "
            "AND collection_key LIKE 'foreground:carry:%' AND collection_key < ?",
            (self.device_id, self.child_id, cutoff),
        )
        carry_key = f"foreground:carry:{day_iso}:{current_epoch}:" + hashlib.sha256(subject.encode("utf-8")).hexdigest()
        carry = float(self._read_mark(connection, carry_key) or 0.0)
        total = carry + float(state["elapsed"])
        seconds = int(total)
        self._write_mark(connection, carry_key, str(total - seconds))
        if seconds >= 1:
            record = self.prepare(
                "app_stop", subject, duration_sec=seconds,
                policy_id=state.get("policy_id"), purge_epoch=current_epoch,
            )
            record.event["ts"] = state["ts"]
            self.enqueue(record, connection=connection)
            return True
        return False

    def flush_foreground(self, connection: sqlite3.Connection, epoch: int | None = None) -> bool:
        raw = self._read_mark(connection, FOREGROUND_ACTIVE_KEY)
        if raw is None:
            return False
        current_epoch = self.current_epoch(connection)
        if epoch is not None and epoch != current_epoch:
            connection.execute(
                "DELETE FROM event_collection_state WHERE device_id=? AND child_id=? AND collection_key=?",
                (self.device_id, self.child_id, FOREGROUND_ACTIVE_KEY),
            )
            return False
        return self._flush_foreground_state(connection, json.loads(raw), current_epoch)

    def record_foreground(self, subject, elapsed, day, timestamp, policy_id, connection, epoch,
                          *, flush_seconds: float = FOREGROUND_FLUSH_SECONDS):
        # Counter and outbox commit together. Active duration accumulates in SQLite
        # and flushes periodically or on switch/idle/lock/midnight/shutdown.
        if not math.isfinite(elapsed) or elapsed < 0:
            raise ValueError("Invalid usage interval")
        current_epoch = self.current_epoch(connection)
        if epoch != current_epoch:
            return
        raw = self._read_mark(connection, FOREGROUND_ACTIVE_KEY)
        existing = json.loads(raw) if raw is not None else None
        day_iso = day.isoformat()
        ts_iso = timestamp.isoformat()
        if existing is not None and (
            existing.get("subject") != subject
            or existing.get("day") != day_iso
            or existing.get("epoch") != epoch
        ):
            self._flush_foreground_state(connection, existing, current_epoch)
            existing = None
        new_elapsed = (float(existing["elapsed"]) if existing is not None else 0.0) + float(elapsed)
        state = {
            "subject": subject,
            "day": day_iso,
            "epoch": epoch,
            "elapsed": new_elapsed,
            "policy_id": policy_id,
            "ts": ts_iso,
        }
        if new_elapsed >= flush_seconds:
            self._flush_foreground_state(connection, state, current_epoch)
        else:
            self._write_mark(connection, FOREGROUND_ACTIVE_KEY, json.dumps(state, separators=(",", ":")))

    def record_app_lifecycle(self, record: QueuedEvent, process_key: str) -> bool:
        kind = record.event["type"]
        if kind == "app_stop":
            return self.record_once(record, f"lifecycle:{kind}:{process_key}")
        if kind != "app_start":
            raise ValueError("Expected app lifecycle Event")
        now = time.time()
        with self._transaction() as db:
            window = self._read_mark(db, "app_start_window")
            start, count = json.loads(window) if window is not None else (now, 0)
            if now < start:
                return False
            if now - start >= 60:
                start, count = now, 0
            if count >= APP_MAX_STARTS_PER_MINUTE:
                return False
            if not self.record_once(record, f"lifecycle:{kind}:{process_key}", connection=db):
                return False
            self._write_mark(db, "app_start_window", json.dumps((start, count + 1)))
            return True

    def observe_lock(self, locked: bool, *, policy_id: str | None, subject: str,
                     connection: sqlite3.Connection, purge_epoch: int | None = None) -> None:
        # Record observed Windows/Tray lock transitions, never a simulated lock request.
        current = self.current_epoch(connection)
        if purge_epoch is not None and purge_epoch != current:
            return
        value = "1" if locked else "0"
        if self._read_mark(connection, "session_locked") == value:
            return
        if locked:
            self.enqueue(self.prepare("locked", subject, policy_id=policy_id, purge_epoch=current),
                         connection=connection)
        self._write_mark(connection, "session_locked", value)

    def record_dns(self, subject: str, *, blocked: bool, policy_id: str | None) -> bool:
        """Persist sampled decisions, with durable per-rule and global rate limits.

        Callers supply only a matched rule domain or a fixed classification code.
        Unknown DNS names/subdomains, URLs and client addresses are never retained.
        Suppressed queries remain subject to normal DNS enforcement.
        """
        now = time.time()
        cache_key = (blocked, subject)
        with self._dns_dedup_lock:
            cached = self._dns_dedup_cache.get(cache_key)
            if cached is not None and 0 <= now - cached < DNS_DEDUP_SECONDS:
                return False
        epoch = self.current_epoch()
        key = "dns:" + hashlib.sha256(f"{blocked}:{subject}".encode("utf-8")).hexdigest()
        with self._transaction() as db:
            if epoch != self.current_epoch(db):
                return False
            window = self._read_mark(db, "dns_window")
            start, count = json.loads(window) if window is not None else (now, 0)
            if now < start:
                return False  # Clock rollback must not bypass the persistent limiter.
            if now - start >= 60:
                start, count = now, 0
            previous = self._read_mark(db, key)
            if count >= DNS_MAX_DECISIONS_PER_MINUTE or (previous is not None and now - float(previous) < DNS_DEDUP_SECONDS):
                if previous is not None and now - float(previous) < DNS_DEDUP_SECONDS:
                    with self._dns_dedup_lock:
                        if self._dns_dedup_epoch != epoch:
                            self._dns_dedup_cache.clear()
                            self._dns_dedup_epoch = epoch
                        if len(self._dns_dedup_cache) >= 1024:
                            self._dns_dedup_cache.clear()
                        self._dns_dedup_cache[cache_key] = float(previous)
                return False
            query = self.prepare("domain_query", subject, policy_id=policy_id, purge_epoch=epoch)
            self.enqueue(query, connection=db)
            if blocked:
                denied = self.prepare("blocked_domain", subject, policy_id=policy_id, purge_epoch=epoch)
                denied.event["ts"] = query.event["ts"]
                self.enqueue(denied, connection=db)
            self._write_mark(db, key, str(now))
            self._write_mark(db, "dns_window", json.dumps((start, count + 1)))
        with self._dns_dedup_lock:
            if self._dns_dedup_epoch != epoch:
                self._dns_dedup_cache.clear()
                self._dns_dedup_epoch = epoch
            if len(self._dns_dedup_cache) >= 1024:
                self._dns_dedup_cache.clear()
            self._dns_dedup_cache[cache_key] = now
        return True

    def read_pending(self, limit: int = 100) -> list[QueuedEvent]:
        """Read unacknowledged events in FIFO order."""
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("Queue read limit must be between 1 and 1000")
        with closing(sqlite3.connect(self.path, timeout=SQLITE_TIMEOUT_SEC)) as db:
            rows = db.execute(
                "SELECT event_id, event_json, purge_epoch FROM event_queue "
                "WHERE device_id = ? AND child_id = ? AND synced_at IS NULL ORDER BY sequence LIMIT ?",
                (self.device_id, self.child_id, limit),
            ).fetchall()
        records = [QueuedEvent(event_id, json.loads(payload), epoch) for event_id, payload, epoch in rows]
        for record in records:
            _serialize(record)
        return records

    def acknowledge(self, sent_ids: Sequence[str], ack: dict, *, purge_epoch: int = 0) -> None:
        """Verify the entire ACK before marking any row, within this pairing only."""
        received = ack.get("acked_event_ids")
        ack_epoch = ack.get("purge_epoch", 0)
        if (type(ack_epoch) is not int or ack_epoch != purge_epoch
                or ack.get("idempotency_key") != batch_key(sent_ids)
                or not isinstance(received, list)
                or len(received) != len(sent_ids)
                or any(not isinstance(item, str) for item in received)
                or set(received) != set(sent_ids)):
            raise ValueError("Invalid Event batch ACK")

        synced_at = datetime.now(timezone.utc).isoformat()
        with self._transaction() as db:
            if purge_epoch != self.current_epoch(db):
                return  # An in-flight ACK from before purge cannot affect the new queue.
            for event_id in sent_ids:
                result = db.execute(
                    "UPDATE event_queue SET synced_at = COALESCE(synced_at, ?) "
                    "WHERE device_id = ? AND child_id = ? AND event_id = ? AND purge_epoch = ?",
                    (synced_at, self.device_id, self.child_id, event_id, purge_epoch),
                )
                if result.rowcount == 1:
                    continue
                receipt = db.execute(
                    "SELECT 1 FROM event_purge_receipts WHERE event_id = ? AND device_id = ? AND child_id = ?",
                    (event_id, self.device_id, self.child_id),
                ).fetchone()
                if receipt is None:
                    raise ValueError("Batch ACK refers to an event outside this queue")

    def purge_expired(self, *, now: datetime | None = None, stop: Event | None = None) -> int:
        """Remove eligible payloads older than 90 days for this enrollment."""
        now = datetime.now(timezone.utc) if now is None else now
        if now.utcoffset() is None:
            raise ValueError("Retention clock must include a timezone")
        cutoff = now.astimezone(timezone.utc) - EVENT_RETENTION
        with closing(sqlite3.connect(self.path, timeout=SQLITE_TIMEOUT_SEC)) as db:
            upper_sequence = db.execute(
                "SELECT COALESCE(MAX(sequence), 0) FROM event_queue "
                "WHERE device_id = ? AND child_id = ? AND (? OR synced_at IS NOT NULL)",
                (self.device_id, self.child_id, self.expire_pending),
            ).fetchone()[0]

        cursor = removed = 0
        while cursor < upper_sequence and (stop is None or not stop.is_set()):
            next_cursor, deleted = self._purge_page(cutoff, cursor, upper_sequence)
            if next_cursor == cursor:
                break
            cursor = next_cursor
            removed += deleted
        return removed

    def _purge_page(self, cutoff: datetime, cursor: int, upper_sequence: int) -> tuple[int, int]:
        with self._transaction() as db:
            rows = db.execute(
                "SELECT sequence, event_id, event_json FROM event_queue "
                "WHERE device_id = ? AND child_id = ? AND (? OR synced_at IS NOT NULL) "
                "AND sequence > ? AND sequence <= ? ORDER BY sequence LIMIT ?",
                (self.device_id, self.child_id, self.expire_pending, cursor, upper_sequence, PURGE_BATCH_SIZE),
            ).fetchall()
            if not rows:
                return cursor, 0

            expired = []
            for _, event_id, payload in rows:
                try:
                    event_time = datetime.fromisoformat(json.loads(payload)["ts"])
                    if event_time.utcoffset() is None or event_time >= cutoff:
                        continue
                except (KeyError, TypeError, ValueError):
                    LOG.warning("Event payload retained because its timestamp is invalid")
                    continue
                expired.append((event_id, self.device_id, self.child_id, hashlib.sha256(payload.encode("utf-8")).hexdigest()))

            if expired:
                db.executemany(
                    "INSERT INTO event_purge_receipts (event_id, device_id, child_id, payload_hash) VALUES (?, ?, ?, ?)",
                    expired,
                )
                db.execute("PRAGMA secure_delete = ON")
                db.executemany(
                    "DELETE FROM event_queue WHERE event_id = ? AND device_id = ? AND child_id = ? "
                    "AND (? OR synced_at IS NOT NULL)",
                    [(*receipt[:3], self.expire_pending) for receipt in expired],
                )
            return rows[-1][0], len(expired)


def run_event_purge(queue: EventQueue, stop: Event) -> None:
    """Run local maintenance at startup and every day, independent of network sync."""
    while not stop.is_set():
        try:
            removed = queue.purge_expired(stop=stop)
            if removed:
                LOG.info("Purged %d expired activity events", removed)
        except sqlite3.Error:
            LOG.warning("Event retention transaction failed; retrying at the next maintenance run")
        if stop.wait(PURGE_INTERVAL_SECONDS):
            break
