"""Emergency command execution (lock/unlock/add_time) integrated with Module 3 & T04."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
import sqlite3
import threading

from agent.ogk_agent.network.command_processor import (
    CommandProcessor, CommandRejected, report_command_results,
)
from agent.ogk_agent.network.device_client import DeviceClient
from agent.ogk_agent.storage.counter_store import CounterStore, EmergencyState
from agent.ogk_agent.storage.event_queue import EventQueue
from contracts.command_protocol import CommandResult, PURGE_COMMAND, valid_id

MIN_ADD_TIME_MINUTES = 1
MAX_ADD_TIME_MINUTES = 240


def evaluate_time_status(
    allowed_now: bool,
    grace_state: str,
    emergency_locked: bool,
) -> tuple[str, str | None]:
    """Compute effective enforcement state and reason with emergency lock precedence."""
    if emergency_locked:
        return "blocked", "emergency_lock"
    if not allowed_now:
        return "blocked", "outside_schedule"
    if grace_state == "blocked":
        return "blocked", "quota_exhausted"
    return grace_state, None


def _read_emergency_state_tx(db: sqlite3.Connection) -> EmergencyState:
    row = db.execute("""
        SELECT emergency_locked, bonus_day, bonus_seconds, pending_os_lock
        FROM emergency_state
        WHERE id = 1
    """).fetchone()
    if row is None:
        return {
            "emergency_locked": False,
            "bonus_day": None,
            "bonus_seconds": 0.0,
            "pending_os_lock": False,
        }
    return {
        "emergency_locked": bool(row[0]),
        "bonus_day": row[1],
        "bonus_seconds": float(row[2] or 0.0),
        "pending_os_lock": bool(row[3]),
    }


def _write_emergency_state_tx(
    db: sqlite3.Connection,
    *,
    emergency_locked: bool,
    bonus_day: str | None,
    bonus_seconds: float,
    pending_os_lock: bool,
) -> None:
    db.execute("""
        INSERT INTO emergency_state (
            id, emergency_locked, bonus_day, bonus_seconds, pending_os_lock
        )
        VALUES (1, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            emergency_locked = excluded.emergency_locked,
            bonus_day = excluded.bonus_day,
            bonus_seconds = excluded.bonus_seconds,
            pending_os_lock = excluded.pending_os_lock
    """, (
        int(emergency_locked),
        bonus_day,
        bonus_seconds,
        int(pending_os_lock),
    ))


class EmergencyCommandController:
    """Coordinate verified Module 3 SQLite command effects with Agent runtime enforcement."""

    def __init__(
        self,
        store: CounterStore,
        device_id: int,
        command_key: bytes,
        *,
        on_state_synced: Callable[[EmergencyState], None] | None = None,
        snapshot_ram_usage: Callable[[], tuple[date, float, float | None]] | None = None,
        enforce_os_lock: Callable[[], bool] | None = None,
        today_fn: Callable[[], date] | None = None,
        event_queue: EventQueue | None = None,
        snapshot_policy_id: Callable[[], str | None] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._store = store
        self._on_state_synced = on_state_synced
        self._snapshot_ram_usage = snapshot_ram_usage
        self._enforce_os_lock = enforce_os_lock
        self._today_fn = today_fn or (lambda: datetime.now().date())
        self._exec_lock = threading.Lock()
        self._pending_snapshot: tuple[date, float, float | None] | None = None
        if event_queue is not None and (event_queue.path.resolve() != store.db_path.resolve()
                                        or event_queue.device_id != device_id):
            raise ValueError("Command events must share the device's state transaction")
        self._events = event_queue
        self._snapshot_policy_id = snapshot_policy_id
        self._pending_policy_id: str | None = None
        self._processor = CommandProcessor(
            store.db_path,
            device_id,
            command_key,
            self._apply_in_tx,
            clock=clock,
        )

    def _record_override(self, db: sqlite3.Connection, command_type: str, seconds: int = 0) -> None:
        if self._events is not None:
            event = self._events.prepare("override_granted", command_type,
                                         policy_id=self._pending_policy_id, duration_sec=seconds,
                                         purge_epoch=self._events.current_epoch(db))
            self._events.enqueue(event, connection=db)

    def _apply_in_tx(self, db: sqlite3.Connection, fields: dict) -> dict:
        command_type = fields["command_type"]
        payload = fields["payload"]
        if command_type == PURGE_COMMAND:
            queue = self._events
            epoch = payload.get("purge_epoch")
            if (queue is None or set(payload) != {"child_id", "purge_epoch"}
                    or not valid_id(payload["child_id"]) or payload["child_id"] != queue.child_id
                    or not valid_id(epoch)):
                raise CommandRejected()
            return {"purge_epoch": queue.apply_server_purge(db, epoch)}
        current = _read_emergency_state_tx(db)
        # Persist the latest usage with the effect and command result. A restart
        # between this commit and the next counter tick must not refund usage.
        if self._pending_snapshot is not None:
            day, used, base = self._pending_snapshot
            db.execute("""
                INSERT INTO counter_state (id, quota_day, used_seconds, base_quota_seconds)
                VALUES (1, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    used_seconds = CASE WHEN counter_state.quota_day = excluded.quota_day
                        THEN MAX(counter_state.used_seconds, excluded.used_seconds)
                        ELSE excluded.used_seconds END,
                    quota_day = excluded.quota_day,
                    base_quota_seconds = excluded.base_quota_seconds
            """, (day.isoformat(), used, base))

        if command_type == "lock":
            _write_emergency_state_tx(
                db,
                emergency_locked=True,
                bonus_day=current["bonus_day"],
                bonus_seconds=float(current["bonus_seconds"]),
                pending_os_lock=True,
            )
            self._record_override(db, "lock")
            return {"emergency_locked": True, "pending_os_lock": True}

        if command_type == "unlock":
            _write_emergency_state_tx(
                db,
                emergency_locked=False,
                bonus_day=current["bonus_day"],
                bonus_seconds=float(current["bonus_seconds"]),
                pending_os_lock=False,
            )
            self._record_override(db, "unlock")
            return {"emergency_locked": False, "pending_os_lock": False}

        if command_type == "add_time":
            minutes = payload.get("minutes")
            if type(minutes) is not int or not MIN_ADD_TIME_MINUTES <= minutes <= MAX_ADD_TIME_MINUTES:
                raise CommandRejected(retryable=False)

            today = self._today_fn()
            today_iso = today.isoformat()
            # Optional Agent extension. The DB belongs to one enrollment.
            if "reward_id" in payload:
                reward = payload["reward_id"]
                if (not isinstance(reward, str) or not 1 <= len(reward) <= 128
                        or not reward.isprintable() or reward != reward.strip()):
                    raise CommandRejected(retryable=False)
                receipt = db.execute("SELECT minutes FROM applied_rewards WHERE reward_id=?",
                                     (reward,)).fetchone()
                if receipt is not None:
                    if receipt[0] != minutes:
                        raise CommandRejected(retryable=False)
                    return {"already_granted": True, "added_seconds": 0}
                # CommandProcessor holds BEGIN IMMEDIATE and rolls back this
                # savepoint on any later failure, including the override event.
                db.execute("INSERT INTO applied_rewards(reward_id, minutes, granted_day) VALUES (?, ?, ?)",
                           (reward, minutes, today_iso))
            existing_bonus = (
                float(current["bonus_seconds"]) if current["bonus_day"] == today_iso else 0.0
            )
            row = db.execute(
                "SELECT quota_day, used_seconds, base_quota_seconds FROM counter_state WHERE id = 1"
            ).fetchone()
            db_used = float(row[1]) if (row is not None and row[0] == today_iso) else 0.0
            db_base = (
                float(row[2])
                if (row is not None and row[0] == today_iso and row[2] is not None)
                else None
            )

            ram_day, ram_used, ram_base = (
                self._pending_snapshot if self._pending_snapshot is not None else (None, 0.0, None)
            )
            if ram_day == today:
                used_today = max(db_used, float(ram_used))
                known_base = db_base if db_base is not None else ram_base
            else:
                used_today = db_used
                known_base = db_base

            overage = 0.0
            if known_base is not None:
                overage = max(0.0, used_today - (float(known_base) + existing_bonus))

            added_seconds = float(minutes * 60)
            new_bonus = existing_bonus + overage + added_seconds
            _write_emergency_state_tx(
                db,
                emergency_locked=bool(current["emergency_locked"]),
                bonus_day=today_iso,
                bonus_seconds=new_bonus,
                pending_os_lock=bool(current["pending_os_lock"]),
            )
            self._record_override(db, "add_time", minutes * 60)
            return {
                "minutes": minutes,
                "added_seconds": added_seconds,
                "bonus_day": today_iso,
                "bonus_seconds": new_bonus,
            }

        raise CommandRejected(retryable=False)

    def process(self, message: dict, *, now: datetime | None = None) -> CommandResult | None:
        """Verify, commit atomically, sync RAM state, and enforce OS lock before ACKing."""
        with self._exec_lock:
            if message.get("command_type") == PURGE_COMMAND:
                return self._processor.process(message, now=now)
            self._pending_snapshot = (
                self._snapshot_ram_usage() if self._snapshot_ram_usage is not None else None
            )
            # Snapshot before acquiring SQLite's write lock to preserve lock ordering.
            self._pending_policy_id = self._snapshot_policy_id() if self._snapshot_policy_id is not None else None
            try:
                result = self._processor.process(message, now=now)
            finally:
                self._pending_snapshot = None
                self._pending_policy_id = None

            if result is None or result.reason is not None:
                return result

            state = self._store.load_emergency_state(self._today_fn())
            if self._on_state_synced is not None:
                self._on_state_synced(state)

            if message.get("command_type") == "lock" and state["pending_os_lock"] and self._enforce_os_lock is not None:
                if not self._enforce_os_lock():
                    return CommandResult(result.command_id, "temporary_failure")
            return result

    def report_heartbeat(self, device: DeviceClient, commands: list[dict]) -> None:
        report_command_results(self, device, commands)
