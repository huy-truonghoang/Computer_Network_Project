"""Send M3's durable outbox and persist only complete Server acknowledgments."""

from collections.abc import Callable
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
import logging
from random import uniform
import sqlite3
from threading import Event, TIMEOUT_MAX
from urllib.error import HTTPError

from agent.ogk_agent.network.command_processor import CommandConsumer
from agent.ogk_agent.network.device_client import DeviceClient
from agent.ogk_agent.storage.event_queue import EventQueue, QueuedEvent
from contracts.event_batch import BATCH_ENDPOINT, BATCH_LIMIT, batch_key
from contracts.command_protocol import MAX_COMMAND_ID

LOG = logging.getLogger(__name__)
MAX_BACKOFF = 300.0
IDLE_POLL = 5.0


def send_batch(device: DeviceClient, queue: EventQueue, records: list[QueuedEvent]) -> None:
    event_ids = [record.event_id for record in records]
    key = batch_key(event_ids)
    epoch = records[0].purge_epoch
    if any(record.purge_epoch != epoch for record in records):
        raise ValueError("A batch cannot mix purge epochs")
    ack = device.request(
        BATCH_ENDPOINT, method="POST", expected_status=201,
        payload={
            "purge_epoch": epoch,
            "event_ids": event_ids,
            "events": [record.event for record in records],
        },
    )
    counts = [ack.get(field) for field in ("received", "inserted", "skipped")]
    if (any(type(count) is not int or count < 0 for count in counts)
            or counts[0] != len(event_ids) or counts[1] + counts[2] != counts[0]
            or type(ack.get("purge_epoch")) is not int or ack["purge_epoch"] != epoch):
        raise ValueError("Invalid T11 batch acknowledgement")
    queue.acknowledge(event_ids, {
        "idempotency_key": key, "acked_event_ids": ack.get("acked_ids"), "purge_epoch": epoch,
    }, purge_epoch=epoch)


def event_sync_epoch(device: DeviceClient, queue: EventQueue, heartbeat_payload: Callable[[], dict],
                     commands: CommandConsumer | None, *, stop: Event | None = None,
                     on_server_time: Callable[[str], None] | None = None) -> int | None:
    response = device.request("/devices/heartbeat", method="POST", payload={
        **heartbeat_payload(), "purge_child_id": queue.child_id, "purge_epoch": queue.current_epoch(),
    })
    if on_server_time is not None and isinstance(response.get("server_time"), str):
        on_server_time(response["server_time"])
    epoch, acked = response.get("purge_epoch"), response.get("purge_acked_epoch")
    child_id = response.get("purge_child_id")
    if (type(child_id) is not int or child_id != queue.child_id or type(epoch) is not int
            or type(acked) is not int or not 0 <= acked <= epoch <= MAX_COMMAND_ID):
        raise ValueError("Invalid activity purge state in Heartbeat")
    pending = response.get("pending_commands")
    if commands is not None and isinstance(pending, list) and (stop is None or not stop.is_set()):
        commands.report_heartbeat(device, pending)
    # The response can precede a command committed by this call or the WS thread.
    # Only a subsequent Server confirmation can release a changed epoch.
    if epoch == acked == queue.current_epoch():
        return epoch
    return None


def retry_after_delay(value: str | None) -> float:
    if not value:
        return 0.0
    value = value.strip()
    try:
        if value.isascii() and value.isdecimal():
            return float(min(int(value), TIMEOUT_MAX))
        deadline = parsedate_to_datetime(value)
        if deadline.tzinfo is None:
            return 0.0
        return max(0.0, (deadline - datetime.now(timezone.utc)).total_seconds())
    except (ValueError, TypeError, OverflowError):
        return 0.0


def run_event_sync(device: DeviceClient, queue: EventQueue, stop: Event,
                   heartbeat_payload: Callable[[], dict], commands: CommandConsumer | None,
                   on_server_time: Callable[[str], None] | None = None) -> None:
    records: list[QueuedEvent] = []
    backoff = 4.0
    while not stop.is_set():
        delay = uniform(backoff / 2, backoff)
        try:
            if not records:
                records = queue.read_pending(BATCH_LIMIT)
            if not records:
                stop.wait(IDLE_POLL)
                continue
            epoch = event_sync_epoch(device, queue, heartbeat_payload, commands, stop=stop, on_server_time=on_server_time)
            if queue.current_epoch() != records[0].purge_epoch:
                records = []
                backoff = 4.0
                continue
            if epoch is None:
                stop.wait(IDLE_POLL)
                continue
            if stop.is_set():
                break
            send_batch(device, queue, records)
        except HTTPError as exc:
            if exc.code not in (408, 409, 429) and not 500 <= exc.code <= 599:
                delay = MAX_BACKOFF
            retry_after = exc.headers.get("Retry-After") if exc.headers is not None else None
            delay = max(delay, retry_after_delay(retry_after))
            exc.close()
            LOG.warning("Event batch remains pending (HTTP %d)", exc.code)
        except (OSError, HTTPException, sqlite3.Error, ValueError) as exc:
            LOG.warning("Event batch remains pending (%s)", type(exc).__name__)
        else:
            records = []
            backoff = 4.0
            continue

        # Keep the same batch while retrying. After restart its event UUIDs
        # remain stable even if newly queued events fill out the next batch.
        backoff = min(MAX_BACKOFF, backoff * 2)
        stop.wait(min(delay, TIMEOUT_MAX))
