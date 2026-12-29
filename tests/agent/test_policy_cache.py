"""Policy qua restart: dùng DB tạm, không chạm Service hoặc khóa desktop."""

from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import hmac
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from threading import Event
from typing import Literal
from urllib.error import HTTPError, URLError

import dns.message
import dns.query
import dns.rcode

from agent.ogk_agent.policy.demo_policy import get_demo_policy, get_updated_demo_policy
from agent.ogk_agent.service import console
from agent.ogk_agent.storage.counter_store import CounterStore
from agent.ogk_agent.storage.event_queue import EventQueue, QueuedEvent, run_event_purge
from agent.ogk_agent.dns.runtime import DnsRuntime, DnsSettings
from agent.ogk_agent.dns.transport import handle_wire
from agent.ogk_agent.network.device_client import DeviceClient
from agent.ogk_agent.network.event_sync import run_event_sync, send_batch
from contracts.command_protocol import sign_command, utc_text
from contracts.event_batch import batch_key


ROOT = Path(__file__).resolve().parents[2]


class EventQueueTests(unittest.TestCase):
    """M3 uses real SQLite in OS temp, with no network or Windows configuration."""

    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="ogk-events-"))
        self.path = Path(folder) / "agent.db"
        self.store = CounterStore(self.path)
        self.queue = EventQueue(self.path, device_id=11, child_id=5)

    def test_restart_identity_isolation_fifo_and_non_consuming_read(self):
        self.store.save(date.today(), 17)
        self.store.save_policy(get_demo_policy())
        records = [self.queue.prepare("domain_query", "example.com", policy_id="p5") for _ in range(3)]
        for record in records:
            self.queue.enqueue(record)
        restarted = EventQueue(self.path, 11, 5)
        self.assertEqual(restarted.read_pending(2), records[:2])
        self.assertEqual(restarted.read_pending(), records)
        self.assertEqual(EventQueue(self.path, 11, 6).read_pending(), [])
        self.assertEqual(EventQueue(self.path, 12, 5).read_pending(), [])
        self.assertEqual(self.store.load()[1], 17)
        self.assertEqual(self.store.load_policy(), get_demo_policy())
        self.assertEqual(set(records[0].event), {
            "ts", "device_id", "child_id", "type", "subject", "duration_sec", "policy_id",
        })

    def test_concurrent_writers_and_reader_keep_all_committed_records(self):
        def write(worker):
            for number in range(15):
                self.queue.enqueue(self.queue.prepare("blocked_app", f"lab-{worker}-{number}.exe", policy_id=None))
                self.queue.read_pending(5)

        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(write, range(6)))
        records = EventQueue(self.path, 11, 5).read_pending(1000)
        self.assertEqual(len(records), 90)
        self.assertEqual(len({record.event_id for record in records}), 90)

    def test_duplicate_identifier_and_conflicting_payload(self):
        record = self.queue.prepare("blocked_domain", "example.com", policy_id=None)
        self.queue.enqueue(record)
        self.queue.enqueue(record)
        altered = replace(record, event={**record.event, "subject": "other.example"})
        with self.assertRaises(ValueError):
            self.queue.enqueue(altered)
        self.assertEqual(self.queue.read_pending(), [record])

    def test_transaction_rollback_and_atomic_state_commit(self):
        record = self.queue.prepare("override_granted", "add_time", policy_id="p5", duration_sec=900)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO emergency_state VALUES (1, 0, ?, 900, 0)", (date.today().isoformat(),))
            self.queue.enqueue(record, connection=db)
            db.rollback()  # Crash/failure before commit leaves neither effect nor event.
            self.assertEqual(self.queue.read_pending(), [])
            self.assertEqual(self.store.load_emergency_state()["bonus_seconds"], 0)
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO emergency_state VALUES (1, 0, ?, 900, 0)", (date.today().isoformat(),))
            self.queue.enqueue(record, connection=db)
            db.commit()
        self.assertEqual(self.queue.read_pending(), [record])
        self.assertEqual(self.store.load_emergency_state()["bonus_seconds"], 900)

    def test_invalid_contract_rejected_before_storage(self):
        record = self.queue.prepare("domain_query", "example.com", policy_id=None)
        for changes in ({"duration_sec": -1}, {"duration_sec": True}, {"device_id": True},
                        {"type": "invalid"}, {"ts": "2026-12-07T12:00:00"},
                        {"subject": "x" * 256}, {"subject": "bad\nvalue"}, {"secret": "no"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.queue.enqueue(QueuedEvent(record.event_id, {**record.event, **changes}))
        self.assertEqual(self.queue.read_pending(), [])

    def test_abrupt_process_exit_preserves_committed_event_without_shutdown(self):
        script = """
import os, sys
from pathlib import Path
from agent.ogk_agent.storage.event_queue import EventQueue
queue = EventQueue(Path(sys.argv[1]), 11, 5)
queue.enqueue(queue.prepare('quota_warning', 'remaining_minutes:5', policy_id='p5'))
os._exit(0)
"""
        child = subprocess.run([sys.executable, "-B", "-c", script, str(self.path)],
                               cwd=Path(__file__).resolve().parents[2], capture_output=True, timeout=15)
        self.assertEqual(child.returncode, 0, child.stderr.decode(errors="replace"))
        records = EventQueue(self.path, 11, 5).read_pending()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].event["subject"], "remaining_minutes:5")

    def test_database_failure_is_reported_instead_of_silent_event_loss(self):
        record = self.queue.prepare("blocked_app", "lab.exe", policy_id=None)
        with patch("agent.ogk_agent.storage.event_queue.sqlite3.connect",
                   side_effect=sqlite3.OperationalError("disk full")):
            with self.assertRaises(sqlite3.OperationalError):
                self.queue.enqueue(record)
        self.assertEqual(self.queue.read_pending(), [])

    def test_dns_sampling_survives_restart_and_clock_rollback(self):
        with patch("agent.ogk_agent.storage.event_queue.time.time", return_value=1000):
            self.assertTrue(self.queue.record_dns("example.com", blocked=True, policy_id="p5"))
            with ThreadPoolExecutor(max_workers=5) as pool:
                results = list(pool.map(lambda _: self.queue.record_dns("example.com", blocked=True, policy_id="p5"), range(15)))
            self.assertFalse(any(results))
        restarted = EventQueue(self.path, 11, 5)
        for wall in (999, 1059):
            with patch("agent.ogk_agent.storage.event_queue.time.time", return_value=wall):
                self.assertFalse(restarted.record_dns("example.com", blocked=True, policy_id="p5"))
        with patch("agent.ogk_agent.storage.event_queue.time.time", return_value=1060):
            self.assertTrue(restarted.record_dns("example.com", blocked=True, policy_id="p5"))
        self.assertEqual([row.event["type"] for row in restarted.read_pending()],
                         ["domain_query", "blocked_domain"] * 2)

    def test_dns_global_cap_and_atomic_marker_on_storage_failure(self):
        with patch("agent.ogk_agent.storage.event_queue.time.time", return_value=1000):
            with patch("agent.ogk_agent.storage.event_queue.insert_event", side_effect=sqlite3.OperationalError("full")):
                with self.assertRaises(sqlite3.OperationalError):
                    self.queue.record_dns("example.com", blocked=True, policy_id=None)
            self.assertTrue(self.queue.record_dns("example.com", blocked=True, policy_id=None))
            for number in range(59):
                self.assertTrue(self.queue.record_dns(f"rule-{number}.example", blocked=False, policy_id=None))
            self.assertFalse(EventQueue(self.path, 11, 5).record_dns("last.example", blocked=False, policy_id=None))
        self.assertEqual(len(self.queue.read_pending()), 61)

    def test_app_rate_limit_persists_but_allows_stop_after_limit(self):
        start = self.queue.prepare("app_start", "lab.exe", policy_id=None)
        second = self.queue.prepare("app_start", "lab.exe", policy_id=None)
        stop = self.queue.prepare("app_stop", "lab.exe", policy_id=None)
        with patch("agent.ogk_agent.storage.event_queue.APP_MAX_STARTS_PER_MINUTE", 1), \
             patch("agent.ogk_agent.storage.event_queue.time.time", return_value=123):
            self.assertTrue(self.queue.record_app_lifecycle(start, "lab-1"))
            restarted = EventQueue(self.path, 11, 5)
            self.assertFalse(restarted.record_app_lifecycle(second, "lab-2"))
            self.assertTrue(restarted.record_app_lifecycle(stop, "lab-1"))
            self.assertFalse(restarted.record_app_lifecycle(stop, "lab-1"))
        self.assertEqual(restarted.read_pending(), [start, stop])

    def test_m3_database_upgrade_preserves_pending_uuid_and_retains_acked_row(self):
        record = self.queue.prepare("blocked_app", "lab.exe", policy_id=None)
        self.queue.enqueue(record)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP INDEX event_queue_pending")
            db.execute("DROP INDEX event_queue_acked")
            db.execute("DROP TABLE event_purge_receipts")
            db.execute("ALTER TABLE event_queue DROP COLUMN synced_at")
        restarted = EventQueue(self.path, 11, 5)
        self.assertEqual(restarted.read_pending(), [record])
        ids = [record.event_id]
        restarted.acknowledge(ids, {"idempotency_key": batch_key(ids), "acked_event_ids": ids})
        self.assertEqual(EventQueue(self.path, 11, 5).read_pending(), [])

        with closing(sqlite3.connect(self.path)) as db:
            self.assertIsNotNone(db.execute("SELECT synced_at FROM event_queue").fetchone()[0])

    def test_bad_ack_preserves_entire_batch_and_wrong_scope_rolls_back(self):
        records = [self.queue.prepare("blocked_app", "lab.exe", policy_id=None) for _ in range(2)]
        for record in records:
            self.queue.enqueue(record)
        ids = [record.event_id for record in records]
        other_queue = EventQueue(self.path, 11, 6)
        other_record = other_queue.prepare("blocked_app", "lab.exe", policy_id=None)
        other_queue.enqueue(other_record)
        for key, received in (
            ("wrong-key", ids), (batch_key(ids), ids[:1]), (batch_key(ids), [ids[0]] * 2),
            (batch_key(ids), [ids[0], other_record.event_id]), (batch_key(ids), [ids[0], {}]),
        ):
            with self.subTest(key=key, received=received), self.assertRaises(ValueError):
                self.queue.acknowledge(ids, {"idempotency_key": key, "acked_event_ids": received})
        mixed = [ids[0], other_record.event_id]
        with self.assertRaises(ValueError):
            self.queue.acknowledge(mixed, {"idempotency_key": batch_key(mixed), "acked_event_ids": mixed})
        self.assertEqual(self.queue.read_pending(), records)
        self.assertEqual(other_queue.read_pending(), [other_record])

    def test_sync_retries_offline_and_bad_ack_with_same_batch_then_recovers(self):
        record = self.queue.prepare("blocked_app", "lab.exe", policy_id=None)
        self.queue.enqueue(record)
        device = Mock(spec=DeviceClient)
        stop = Event()
        ids = [record.event_id]
        valid = {"received": 1, "inserted": 1, "skipped": 0, "acked_ids": ids, "purge_epoch": 0}
        responses = iter([
            URLError("offline"),
            HTTPError("/events/batch", 429, "busy", {"Retry-After": "30"}, None),
            {**valid, "acked_ids": []},
            valid,
        ])

        def request(*args, **kwargs):
            if args[0] == "/devices/heartbeat":
                return {"purge_child_id": 5, "purge_epoch": 0, "purge_acked_epoch": 0}
            self.assertEqual(self.queue.read_pending(), [record])
            response = next(responses)
            if isinstance(response, Exception):
                raise response
            return response

        device.request.side_effect = request
        waits = []

        def wait(delay):
            waits.append(delay)
            if len(waits) == 4:  # Three retries followed by the idle poll.
                stop.set()
            return stop.is_set()

        with patch.object(stop, "wait", side_effect=wait), \
             patch("agent.ogk_agent.network.event_sync.uniform", side_effect=lambda low, high: low):
            run_event_sync(device, self.queue, stop, dict, None)
        self.assertEqual(waits, [2.0, 30.0, 8.0, 5.0])
        batch_calls = device.request.call_args_list[1::2]
        self.assertEqual(device.request.call_count, 8)
        self.assertTrue(all(call == batch_calls[0] for call in batch_calls))
        self.assertEqual(EventQueue(self.path, 11, 5).read_pending(), [])


class EventRetentionTests(unittest.TestCase):
    now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
    cutoff = now - timedelta(days=90)
    earlier = cutoff - timedelta(microseconds=1)

    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="ogk-retention-"))
        self.path = Path(folder) / "agent.db"
        self.queue = EventQueue(self.path, 11, 5)

    def event(self, queue, timestamp):
        record = queue.prepare("blocked_app", "lab.exe", policy_id=None)
        return replace(record, event={**record.event, "ts": timestamp.isoformat()})

    def ack(self, queue, records):
        ids = [record.event_id for record in records]
        queue.acknowledge(ids, {"idempotency_key": batch_key(ids), "acked_event_ids": ids})

    def rows(self):
        with closing(sqlite3.connect(self.path)) as db:
            queue = db.execute("SELECT event_id FROM event_queue ORDER BY sequence").fetchall()
            receipts = db.execute("SELECT event_id FROM event_purge_receipts ORDER BY event_id").fetchall()
        return [item[0] for item in queue], {item[0] for item in receipts}

    def test_cutoff_scope_and_idempotency_survive_restart(self):
        # UTC comparison must handle both fractions and explicit offsets.
        old = self.event(self.queue, self.earlier.astimezone(timezone(timedelta(hours=7))))
        boundary = self.event(self.queue, self.cutoff)
        recent = self.event(self.queue, self.cutoff + timedelta(microseconds=1))
        pending = self.event(self.queue, self.earlier)
        self.assertTrue(self.queue.record_once(old, "app:test"))
        for record in (boundary, recent, pending):
            self.queue.enqueue(record)
        self.ack(self.queue, [old, boundary, recent])
        with self.assertRaises(ValueError):
            self.queue.acknowledge([pending.event_id], {"idempotency_key": "bad", "acked_event_ids": [pending.event_id]})

        other = EventQueue(self.path, 11, 6)
        other_record = self.event(other, self.earlier)
        other.enqueue(other_record)
        self.ack(other, [other_record])
        store = CounterStore(self.path)
        policy = get_demo_policy()
        store.save_policy(policy)
        store.save(date.today(), 17)

        self.assertEqual(self.queue.purge_expired(now=self.now), 1)
        restarted = EventQueue(self.path, 11, 5)
        self.assertEqual(restarted.purge_expired(now=self.now), 0)
        restarted.enqueue(old)
        self.ack(restarted, [old])
        self.assertFalse(restarted.record_once(self.event(restarted, self.earlier), "app:test"))
        with self.assertRaises(ValueError):
            restarted.enqueue(replace(old, event={**old.event, "subject": "different.exe"}))
        with self.assertRaises(ValueError):
            self.ack(other, [old])
        self.assertEqual(restarted.read_pending(), [pending])
        self.assertEqual(self.rows(), (
            [record.event_id for record in (boundary, recent, pending, other_record)], {old.event_id},
        ))
        self.assertEqual(store.load_policy(), policy)
        self.assertEqual(store.load()[1], 17)

    def test_at_most_500_per_transaction_and_restart_continues(self):
        records = [self.event(self.queue, self.earlier) for _ in range(502)]
        with self.queue._transaction() as db:
            for record in records:
                self.queue.enqueue(record, connection=db)
        for start in range(0, len(records), 100):
            self.ack(self.queue, records[start:start + 100])
        stop = Event()
        original = self.queue._purge_page

        def stop_after_first_batch(*args):
            result = original(*args)
            stop.set()
            return result

        with patch.object(self.queue, "_purge_page", side_effect=stop_after_first_batch):
            self.assertEqual(self.queue.purge_expired(now=self.now, stop=stop), 500)
        self.assertEqual(self.rows()[0], [record.event_id for record in records[500:]])
        restarted = EventQueue(self.path, 11, 5)
        self.assertEqual(restarted.purge_expired(now=self.now), 2)
        self.assertEqual(self.rows(), ([], {record.event_id for record in records}))

    def test_failed_delete_rolls_back_payloads_and_receipts(self):
        records = [self.event(self.queue, self.earlier) for _ in range(2)]
        for record in records:
            self.queue.enqueue(record)
        self.ack(self.queue, records)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""
                CREATE TRIGGER fail_purge BEFORE DELETE ON event_queue WHEN OLD.sequence = 2
                BEGIN SELECT RAISE(ABORT, 'fixture'); END
            """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.queue.purge_expired(now=self.now)
        self.assertEqual(self.rows(), ([record.event_id for record in records], set()))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TRIGGER fail_purge")
        self.assertEqual(EventQueue(self.path, 11, 5).purge_expired(now=self.now), 2)

    def test_purge_interleaves_with_enqueue_and_batch_ack(self):
        to_sync = self.event(self.queue, self.earlier)
        previously_acked = self.event(self.queue, self.earlier)
        for record in (to_sync, previously_acked):
            self.queue.enqueue(record)
        self.ack(self.queue, [previously_acked])
        entered = Event()
        proceed = Event()
        device = Mock(spec=DeviceClient)
        device.request.return_value = {
            "received": 1, "inserted": 1, "skipped": 0, "acked_ids": [to_sync.event_id], "purge_epoch": 0,
        }
        new_pending = self.event(self.queue, self.earlier)
        original = self.queue._purge_page

        def await_ack(*args):
            entered.set()
            if not proceed.wait(5):
                raise AssertionError("Batch sync did not run during purge")
            return original(*args)

        with patch.object(self.queue, "_purge_page", side_effect=await_ack), ThreadPoolExecutor(1) as pool:
            purge = pool.submit(self.queue.purge_expired, now=self.now)
            try:
                self.assertTrue(entered.wait(5))
                self.queue.enqueue(new_pending)
                send_batch(device, self.queue, [to_sync])
            finally:
                proceed.set()
            self.assertEqual(purge.result(timeout=5), 2)
        self.ack(self.queue, [to_sync, previously_acked])
        self.assertEqual(self.queue.read_pending(), [new_pending])
        self.assertEqual(self.rows(), ([new_pending.event_id], {to_sync.event_id, previously_acked.event_id}))

    def test_scheduler_runs_immediately_then_daily_even_after_sqlite_error(self):
        queue = Mock(spec=EventQueue)
        stop = Mock(spec=Event)
        stop.is_set.return_value = False
        stop.wait.side_effect = [False, True]
        queue.purge_expired.side_effect = [sqlite3.OperationalError("busy"), 1]
        run_event_purge(queue, stop)
        self.assertEqual(queue.purge_expired.call_count, 2)
        for call in queue.purge_expired.call_args_list:
            self.assertEqual(call.kwargs, {"stop": stop})
        self.assertEqual([call.args for call in stop.wait.call_args_list], [(86400,), (86400,)])

class EventSourceIntegrationTests(unittest.TestCase):
    """Real Agent/Policy/DNS/command code and SQLite; desktop/network are simulated."""

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="ogk-event-sources-")))
        for name, value in (("stop_event", Event()), ("USE_TRAY_ACTIVITY", False),
                            ("app_controller", None), ("dns_runtime", None), ("event_queue", None)):
            self.enterContext(patch.object(console, name, value))
        self.key = bytes(range(32))  # Disposable fixture, never an enrollment secret.
        self.device = DeviceClient(self.folder / "pairing", {
            "origin": "https://parent.example", "device_id": 11, "child_id": 5,
            "access_token": "test", "refresh_token": "test", "command_key": self.key.hex(),
        }, self.key)
        console.initialize_state(self.folder, self.device)
        content = {"daily_quota_minutes": {"weekday": 10, "weekend": 10},
                   "grace_period_sec": 0, "schedule": [[1] * 48 for _ in range(7)]}
        canonical = json.dumps(content, sort_keys=True, separators=(",", ":"))
        wire = {"policy_id": "p5", "child_id": 5, "version": 1, "content": content,
                "signature": hmac.digest(self.key, f"1:{canonical}".encode(), "sha256").hex()}
        self.assertTrue(console.submit_policy(wire, server_confirmed=True))
        self.tick()
        self.queue = console.event_queue
        assert self.queue is not None

    def tick(self, locked=False):
        clock = iter((100.0, 102.0))
        with patch.object(console.stop_event, "wait", side_effect=[False, True]), \
             patch.object(console.time, "monotonic", side_effect=lambda: next(clock, 102.0)), \
             patch.object(console, "get_idle_seconds", return_value=0), \
             patch.object(console, "is_session_locked", return_value=locked), \
             patch.object(console, "lock_workstation", side_effect=AssertionError("No physical lock")):
            console.run_counter()

    def command(self, number, command_type="add_time", payload=None):
        created = datetime.now(timezone.utc) - timedelta(seconds=1)
        fields = {"type": "command", "command_id": number, "device_id": 11,
                  "command_type": command_type, "payload": {"minutes": 15} if payload is None else payload,
                  "created_at": utc_text(created), "expires_at": utc_text(created + timedelta(minutes=2))}
        return {**fields, "signature": sign_command(fields, self.key)}

    def test_counter_warning_lock_restart_and_atomic_failure(self):
        console.counter.used_seconds = 299  # 301 -> 299 seconds remaining crosses the 5-minute threshold.
        before = console.counter_store.load()[1]
        with patch("agent.ogk_agent.storage.event_queue.insert_event", side_effect=sqlite3.OperationalError("full")):
            with self.assertRaises(sqlite3.OperationalError):
                self.tick()
        self.assertEqual(console.counter_store.load()[1], before)
        self.assertEqual(self.queue.read_pending(), [])
        console.counter.used_seconds = 299
        self.tick()
        self.tick(locked=True)
        console.initialize_state(self.folder, self.device)
        self.tick(locked=True)
        self.assertEqual([r.event["type"] for r in self.queue.read_pending()], ["quota_warning", "locked"])
        self.tick(locked=False)
        self.tick(locked=True)
        records = self.queue.read_pending()
        self.assertEqual(sum(r.event["type"] == "locked" for r in records), 2)
        self.assertTrue(all(r.event["device_id"] == 11 and r.event["child_id"] == 5 and r.event["policy_id"] == "p5"
                            for r in records))

    def test_signed_commands_duplicate_restart_rejection_and_atomic_failure(self):
        command = self.command(1)
        controller = console.build_emergency_controller(self.device)
        with patch("agent.ogk_agent.storage.event_queue.insert_event", side_effect=sqlite3.OperationalError("full")):
            self.assertEqual(controller.process(command).reason, "temporary_failure")
        self.assertEqual(console.counter_store.load_emergency_state()["bonus_seconds"], 0)
        self.assertEqual(self.queue.read_pending(), [])
        self.assertIsNone(controller.process(command).reason)
        console.initialize_state(self.folder, self.device)
        controller = console.build_emergency_controller(self.device)
        self.assertIsNone(controller.process(command).reason)  # Lost ACK/restart must not add another Event.
        invalid = {**self.command(2), "signature": "0" * 64}
        self.assertIsNotNone(controller.process(invalid).reason)
        self.assertIsNone(controller.process(self.command(3, "unlock", {})).reason)
        records = self.queue.read_pending()
        self.assertEqual([r.event["subject"] for r in records], ["add_time", "unlock"])
        self.assertEqual(records[0].event["duration_sec"], 900)
        self.assertEqual(console.counter_store.load_emergency_state()["bonus_seconds"], 900)

    def test_dns_wire_pipeline_privacy_sampling_and_storage_failure(self):
        runtime = DnsRuntime(DnsSettings(enabled=True, upstream="1.1.1.1", port=0), on_decision=console.record_dns_event)
        runtime.set_policy({"blacklist": [
            {"domain": "games.example.co.uk", "rule_id": "b1", "set_by": "parent:1"},
            {"domain": "video.example.co.uk", "rule_id": "b2", "set_by": "parent:1"},
            {"domain": "example.org", "rule_id": "b3", "set_by": "parent:1"},
        ], "whitelist": []}, 1, policy_id="p5")
        for host in ("private-token.games.example.co.uk", "another-token.video.example.co.uk"):
            query = dns.message.make_query(host, "A")
            wire = handle_wire(query.to_wire(), runtime._handle, udp=True)
            # BUG-02: Blocked domains return fast NXDOMAIN (avoiding Windows Dnscache retries / BAD_CONFIG on REFUSED).
            self.assertEqual(dns.message.from_wire(wire).rcode(), dns.rcode.NXDOMAIN)
        self.assertEqual(runtime._decide("private-token.unknown.invalid")[0], "allow")
        self.assertEqual(runtime._decide("private-token.school.edu.vn")[0], "allow")
        records = self.queue.read_pending()
        self.assertEqual([r.event["subject"] for r in records], ["example.co.uk", "example.co.uk"])
        self.assertEqual(runtime.status()["last_event"]["rule_id"], "b2")
        encoded = json.dumps([r.event for r in records])
        self.assertNotIn("private-token", encoded)
        self.assertNotIn("parent:1", encoded)
        with patch("agent.ogk_agent.storage.event_queue.sqlite3.connect", side_effect=sqlite3.OperationalError("full")):
            response = runtime._handle(dns.message.make_query("new.example.org", "A"))
        self.assertEqual(response.rcode(), dns.rcode.SERVFAIL)
        self.assertFalse(runtime.healthy())
        runtime.close()  # No listener was started, no Windows DNS was changed.

    def test_real_udp_block_to_sqlite_and_rate_limit_after_listener_restart(self):
        rules = {"whitelist": [], "blacklist": [
            {"domain": "example.com", "rule_id": "lab", "set_by": "parent:1"}]}
        for _ in range(2):
            runtime = DnsRuntime(DnsSettings(enabled=True, upstream="1.1.1.1", port=0, ipv6=False),
                                 on_decision=console.record_dns_event)
            runtime.set_policy(rules, 1, policy_id="p5")
            self.addCleanup(runtime.close)
            runtime.start()  # Actual loopback UDP/TCP lab sockets, never port 53/Windows DNS.
            response = dns.query.udp(dns.message.make_query("private-token.example.com", "A"),
                                     "127.0.0.1", port=runtime._group.port, timeout=2)
            # BUG-02: Blocked domains return fast NXDOMAIN.
            self.assertEqual(response.rcode(), dns.rcode.NXDOMAIN)
            runtime.close()
            console.event_queue = EventQueue(self.queue.path, 11, 5)
        self.assertEqual([r.event["type"] for r in self.queue.read_pending()], ["domain_query", "blocked_domain"])

    def test_events_validate_against_current_server_event_create(self):
        try:
            from pydantic import BaseModel, Field, field_validator
        except ImportError:
            self.skipTest("Server dependencies are required for EventCreate schema validation")
        # Load the actual EventCreate definition without importing unrelated
        # Server conflict markers. This is schema validation, not a live Server.
        source = (Path(__file__).resolve().parents[2] / "server/ogk_server/schemas.py").read_text(encoding="utf-8")
        start = source.index("class EventCreate(")
        end = source.index("\nclass ", start + 1)
        namespace = {"BaseModel": BaseModel, "Field": Field, "Literal": Literal, "datetime": datetime,
                     "timezone": timezone, "field_validator": field_validator}
        exec(compile(source[start:end], "current_server_EventCreate", "exec"), namespace)
        model = namespace["EventCreate"]
        self.assertEqual(set(model.model_fields) - {"client_event_id"}, {
            "ts", "device_id", "child_id", "type", "subject", "duration_sec", "policy_id",
        })
        for count in range(7):
            console.record_dns_event("block", f"private-prefix.lab-{count}.co.uk", "p5")
        self.assertTrue(console.record_app_lifecycle("app_start", (999, 10), r"C:\Private\lab.exe", 0, "p5"))
        self.assertTrue(console.record_app_lifecycle("app_stop", (999, 10), "lab.exe", 60, "p5"))
        console.record_app_event({
            "outcome": "terminated", "process_name": "lab.exe", "pid": 999, "rule_id": "lab",
            "blocked_reason": "app_blacklist", "set_by": "parent", "observed_at": 100.0,
            "matched_by": "process_name",
        }, 10, "p5", 1)
        console.counter.used_seconds = 299
        self.tick()
        self.tick(locked=True)
        self.assertIsNone(console.build_emergency_controller(self.device).process(self.command(1)).reason)
        records = self.queue.read_pending()
        self.assertEqual(len(records), 20)
        self.assertEqual({r.event["type"] for r in records}, {
            "domain_query", "blocked_domain", "blocked_app", "app_start", "app_stop",
            "quota_warning", "locked", "override_granted",
        })
        self.assertNotIn("Private", json.dumps([r.event for r in records]))
        self.assertNotIn("private-prefix", json.dumps([r.event for r in records]))
        for record in records:
            validated = model.model_validate(record.event)
            self.assertEqual(validated.device_id, 11)
            self.assertEqual(validated.child_id, 5)


class PolicyCacheTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix=".ogk-policy-", dir=ROOT)
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name)
        self.assertTrue(self.path.resolve().is_relative_to(ROOT.resolve()))

    def test_budget_signed_adapter_covers_limits_and_legacy(self):
        from agent.ogk_agent.policy.server_policy import adapt_server_policy
        key = b"lab"
        content = {"daily_quota_minutes": {"weekday": 10, "weekend": 20},
                   "grace_period_sec": 10, "schedule": [[1] * 48 for _ in range(7)]}
        wire = {"policy_id": "p", "version": 3, "child_id": 1, "content": content}

        def sign():
            canonical = json.dumps(content, sort_keys=True, separators=(",", ":"))
            wire["signature"] = hmac.digest(key, ("3:" + canonical).encode(), "sha256").hex()

        sign()
        self.assertNotIn("app_budgets", adapt_server_policy(wire, child_id=1, hmac_key=key)["content"])
        content["app_budgets"] = [{"group_id": "game", "limit_minutes": 5,
                                   "apps": [{"process_name": "g.exe"}]}]
        sign()
        adapted = adapt_server_policy(wire, child_id=1, hmac_key=key)
        self.assertEqual(adapted["content"]["app_budgets"], content["app_budgets"])
        content["app_budgets"][0]["limit_minutes"] = 6
        self.assertEqual(adapted["content"]["app_budgets"][0]["limit_minutes"], 5)
        with self.assertRaisesRegex(ValueError, "signature"):
            adapt_server_policy(wire, child_id=1, hmac_key=key)

    def test_budget_limits_day_and_policy_validation(self):
        from contracts.app_budget import parse_budgets
        from agent.ogk_agent.time_tracking.app_budget import AppBudgetTracker
        row = {"group_id": "game", "limit_minutes": 1, "apps": [{"process_name": "Game.exe"}]}
        study = {"group_id": "study", "limit_minutes": None, "apps": [{"process_name": "learn.exe"}]}
        for invalid in ([row, row], [row, dict(study, apps=row["apps"])], [dict(row, limit_minutes=True)],
                        [dict(row, apps=[])], [dict(row, apps=[{"sha256": "x"}])]):
            with self.assertRaises(ValueError):
                parse_budgets(invalid)
        day = date.today()
        tracker = AppBudgetTracker(day, {})
        tracker.configure(parse_budgets([row, study])[0])
        tracker.update(day, 60, "game", active=True)
        tracker.update(day, 10, "study", active=True)
        tracker.update(day, 5, None, active=True)
        tracker.update(day, 7, "study", active=False)
        self.assertEqual(tracker.exhausted(), {"game"})
        self.assertIsNone(tracker.remaining("study"))
        tracker.configure({})
        tracker.configure({"game": 60, "study": None})
        tracker.update(day - timedelta(days=1), 0, None, active=False)
        self.assertEqual(tracker.used, {"game": 60, "study": 10})
        tracker.update(day + timedelta(days=1), 1, "study", active=True)
        self.assertEqual(tracker.used, {"game": 0, "study": 1})
        tracker.configure({"game": 2700})
        for _ in range(26999):
            tracker.update(tracker.day, 0.1, "game", active=True)
        self.assertFalse(tracker.exhausted())
        tracker.update(tracker.day, 0.1, "game", active=True)
        self.assertEqual(tracker.exhausted(), {"game"})

    def test_budget_offline_tray_tick_restart_and_atomic_failure(self):
        console.initialize_state(self.path)
        self.assertNotIn("app_budgets", console.build_status_data())
        policy = get_updated_demo_policy()
        policy["content"]["app_budgets"] = [
            {"group_id": "game", "limit_minutes": 1, "apps": [{"process_name": "game.exe"}]}]
        console.submit_policy(policy)
        self.run_one_tick()
        controller = Mock()
        controller.foreground_group.return_value = "game"
        sample = {"pid": 1000, "created_at": 100.0}
        with patch.object(console, "app_controller", controller), patch.object(console, "USE_TRAY_ACTIVITY", True):
            for idle, locked in [(0, False), (300, False), (0, True)]:
                with patch.object(console.stop_event, "wait", side_effect=[False, True]), patch.object(
                        console.time, "monotonic", side_effect=[100., 100., 101., 101.]):
                    self.assertTrue(console.update_tray_activity(dict(
                        icon_ready=True, idle_seconds=idle, is_locked=locked, foreground=sample)))
                    console.run_counter()
            controller.foreground_group.assert_called_with(sample, console.budget_selectors)
            for report in (None, dict(console.tray_activity, is_locked=False, received_at=100.)):
                with patch.object(console, "tray_activity", report), patch.object(console, "request_stop") as stop, \
                        patch.object(console.stop_event, "wait", side_effect=[False, True]), \
                        patch.object(console.time, "monotonic", side_effect=[100., 107.]):
                    console.run_counter()
                    stop.assert_called_once()
                    self.assertEqual(console.budgets.used["game"], 1)
        console.initialize_state(self.path)
        self.assertEqual(console.counter.used_seconds, 2)
        self.assertEqual(console.build_status_data()["app_budgets"]["game"],
                         {"limit_seconds": 60, "remaining_seconds": 59, "used_seconds": 1})
        with self.assertRaises(RuntimeError):
            console.counter_store.save(date.today(), 22, budgets={"game": 21},
                                       write_events=Mock(side_effect=RuntimeError("abort")))
        self.assertEqual(console.counter_store.load_budgets(date.today())["game"], 1)
        self.assertEqual(console.counter_store.load()[1], 2)

    def test_budget_switch_live_limit_and_global_quota(self):
        from copy import deepcopy
        from unittest.mock import MagicMock
        from test_app_control import sleeping_lab
        from agent.ogk_agent.app_control.controller import AppController
        from agent.ogk_agent.tray import activity

        console.initialize_state(self.path)
        policy = get_updated_demo_policy()
        policy["content"].update(weekday_seconds=2711, weekend_seconds=2711, grace_seconds=0,
                                 app_budgets=[
            {"group_id": "game", "limit_minutes": 46, "apps": [{"process_name": "play.exe"}]},
            {"group_id": "study", "limit_minutes": None, "apps": [{"process_name": "learn.exe"}]},
        ])
        console.submit_policy(policy)
        self.run_one_tick()
        controller = AppController()

        def tick(proc, seconds):
            # Only the focus source and Pipe transport are simulated.
            pipe = MagicMock()
            pipe.recv_bytes.return_value = b'{"ok":true}'
            with patch("win32gui.GetForegroundWindow", return_value=123), \
                    patch("win32process.GetWindowThreadProcessId", return_value=(1, proc.pid)), \
                    patch.object(activity, "get_idle_seconds", return_value=0), \
                    patch.object(activity, "is_session_locked", return_value=False), \
                    patch.object(activity, "connect_pipe", return_value=pipe):
                activity.send_command("get_status", icon_ready=True, include_foreground=True)
            request = json.loads(pipe.send_bytes.call_args.args[0])
            with patch.object(console.stop_event, "wait", side_effect=[False, True]), \
                    patch.object(console, "time") as clock:
                clock.time.return_value = 1700000000.
                clock.monotonic.side_effect = [3000., 3000. - seconds, 3000., 3000.]
                self.assertTrue(console.update_tray_activity(request["activity"]))
                console.run_counter()

        with sleeping_lab("play.exe") as (_, game, child), sleeping_lab("learn.exe") as (_, study, book), \
                patch.object(console, "app_controller", controller), patch.object(console, "USE_TRAY_ACTIVITY", True):
            tick(game, 2699)
            tick(study, 5)
            changed = deepcopy(policy)
            changed["version"] = 3
            changed["content"]["app_budgets"][0]["limit_minutes"] = 45
            console.submit_policy(changed)
            tick(game, 1)
            self.assertEqual(console.budgets.exhausted(), {"game"})
            controller.scan_once([game, study])
            self.assertEqual(child.wait(timeout=3), 1)
            self.assertIsNone(book.poll())
            self.assertFalse(console.counter.exhausted)
            tick(study, 5)
            self.assertEqual(console.counter_store.load_budgets(date.today()), {"game": 2700, "study": 10})
            self.assertEqual(console.time_status["blocked_reason"], "quota_exhausted")

    def test_old_database_migrates_without_losing_usage(self):
        with closing(sqlite3.connect(self.path / "agent.db")) as db:
            db.execute("CREATE TABLE counter_state (id INTEGER PRIMARY KEY, quota_day TEXT, used_seconds REAL)")
            db.execute("INSERT INTO counter_state VALUES (1, ?, 17)", (date.today().isoformat(),))
            db.commit()
        console.initialize_state(self.path)
        self.assertEqual(console.counter.used_seconds, 17)
        self.assertEqual(console.counter_store.load_policy(), get_demo_policy())
        self.assertEqual(console.counter_store.load()[2]["remaining_seconds"], 0)

    def test_restart_restores_policy_and_usage_together(self):
        console.initialize_state(self.path)
        console.counter_store.save_policy(get_updated_demo_policy())
        console.counter_store.save(date.today(), 17)
        console.initialize_state(self.path)
        self.assertEqual(console.active_policy["version"], 2)
        self.assertEqual(console.counter.used_seconds, 17)
        self.assertEqual(console.counter.remaining_seconds, 583)
        # Mạng không tham gia initialize_state: cache vẫn dùng được khi offline.

    def test_invalid_or_wrong_child_cache_does_not_fall_back_to_demo(self):
        store = CounterStore(self.path / "agent.db")
        wrong_child = get_updated_demo_policy()
        wrong_child["child_id"] = 2
        invalid_rule = get_updated_demo_policy()
        invalid_rule["content"]["weekday_seconds"] = -1
        for payload in ("invalid json", "[]", json.dumps(wrong_child), json.dumps(invalid_rule)):
            with self.subTest(payload=payload[:30]):
                with closing(sqlite3.connect(store.db_path)) as db:
                    db.execute("INSERT OR REPLACE INTO policy_state VALUES (1, ?)", (payload,))
                    db.commit()
                with self.assertRaises(ValueError):
                    console.initialize_state(self.path)

    def run_one_tick(self):
        # Chạy chính vòng Counter; chỉ thay đồng hồ và API desktop để thử nhanh.
        with patch.object(console.stop_event, "wait", side_effect=[False, True]), \
             patch.object(console.time, "monotonic", side_effect=[100.0, 101.0, 101.0]), \
             patch.object(console, "USE_TRAY_ACTIVITY", False), \
             patch.object(console, "get_idle_seconds", return_value=0), \
             patch.object(console, "is_session_locked", return_value=False), \
             patch.object(console, "lock_workstation", side_effect=AssertionError("No desktop lock")):
            console.run_counter()

    def test_pending_policy_is_persisted_when_counter_applies_it(self):
        console.initialize_state(self.path)
        self.assertTrue(console.submit_policy(get_updated_demo_policy()))
        self.run_one_tick()
        self.assertIsNone(console.pending_policy)
        self.assertEqual(console.active_policy["version"], 2)
        console.initialize_state(self.path)
        self.assertEqual(console.active_policy["version"], 2)
        self.assertEqual(console.counter.used_seconds, 1)
        self.assertEqual(console.counter.remaining_seconds, 599)

    def test_failed_policy_write_does_not_publish_new_version(self):
        console.initialize_state(self.path)
        original_quota = console.counter.quota_seconds
        self.assertTrue(console.submit_policy(get_updated_demo_policy()))
        with patch.object(console.counter_store, "save_policy", side_effect=sqlite3.OperationalError("disk full")):
            with self.assertRaises(sqlite3.OperationalError):
                self.run_one_tick()
        self.assertEqual(console.active_policy["version"], 1)
        self.assertEqual(console.counter.quota_seconds, original_quota)
        self.assertEqual(console.counter_store.load_policy()["version"], 1)
        self.assertEqual(console.pending_policy["version"], 2)


if __name__ == "__main__":
    unittest.main()
