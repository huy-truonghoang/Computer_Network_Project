"""2612 functional regression, isolated lab data. No desktop lock or service changes."""
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from uuid import uuid4

from agent.ogk_agent.app_control.controller import AppController
from agent.ogk_agent.service import console as c
from agent.ogk_agent.storage.counter_store import CounterStore
from agent.ogk_agent.storage.event_queue import EventQueue
from agent.ogk_agent.time_tracking.app_budget import AppBudgetTracker
from agent.ogk_agent.time_tracking.counter import TimeCounter
from agent.ogk_agent.tray import tray_ui_custom as ui_mod
from contracts.app_budget import parse_budgets
from contracts.daily_quota import policy_timezone, validate_overrides
from tests.agent.test_fr01_quota_bonus import _make_policy, _tick_once


def _run_ticks(moments, *, locked=False, idle=0.0, idle_seq=None, controller=None, fg_samples=None):
    stop = Mock()
    idx = [0]
    mono = [100.0]

    def wait(_sec):
        i = idx[0]
        idx[0] += 1
        mono[0] += 1.0
        return i >= len(moments)

    dt_mock = Mock()

    def now_fn():
        return moments[min(max(idx[0] - 1, 0), len(moments) - 1)]

    def idle_fn():
        if idle_seq is not None:
            return idle_seq[min(max(idx[0] - 1, 0), len(idle_seq) - 1)]
        return idle

    dt_mock.now.side_effect = now_fn
    stop.wait.side_effect = wait
    stop.is_set.return_value = False
    fg_iter = iter(fg_samples) if fg_samples is not None else None
    fg_fn = (lambda: next(fg_iter, None)) if fg_iter is not None else (lambda: None)
    with patch.object(c, "datetime", dt_mock), patch.object(c, "stop_event", stop), \
         patch.object(c.time, "monotonic", side_effect=lambda: mono[0]), \
         patch.object(c, "USE_TRAY_ACTIVITY", False), \
         patch.object(c, "get_idle_seconds", side_effect=idle_fn), \
         patch.object(c, "is_session_locked", return_value=locked), \
         patch.object(c, "foreground_sample", side_effect=fg_fn), \
         patch.object(c, "app_controller", controller):
        c.run_counter()


class Functional2612Tests(unittest.TestCase):
    def test_budget_raise_preserves_used_and_clears_only_budget(self):
        b = AppBudgetTracker(date.today(), {"game": 61})
        b.configure({"game": 60})
        self.assertEqual(b.exhausted(), {"game"})
        # Active ticks while already exhausted must not inflate used further.
        b.update(date.today(), 30.0, "game", active=True)
        self.assertEqual(b.used["game"], 61)
        b.configure({"game": 120})
        self.assertEqual(b.exhausted(), set())
        self.assertEqual(b.used["game"], 61)
        self.assertEqual(b.remaining("game"), 59)
        # Unlimited budget continues tracking usage.
        b.configure({"game": None})
        b.update(date.today(), 10.0, "game", active=True)
        self.assertEqual(b.used["game"], 71)
        ctl = AppController()
        ctl._last_event = {"blocked_reason": "app_budget_exhausted", "rule_id": "budget:game:0"}
        ctl.set_budget((), frozenset())
        self.assertIsNone(ctl._last_event)
        # Malformed rule_id must not crash defensive split.
        ctl._last_event = {"blocked_reason": "app_budget_exhausted", "rule_id": "malformed"}
        ctl.set_budget((), frozenset())
        self.assertIsNotNone(ctl._last_event)
        # Independent blacklist event is preserved.
        event = {"blocked_reason": "app_blacklist", "rule_id": "independent"}
        ctl._last_event = event
        ctl.set_budget((), frozenset())
        self.assertEqual(ctl._last_event, event)

    def test_budget_raise_end_to_end_controller_and_policy(self):
        moment = datetime(2026, 12, 21, 10, 0, 0)
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "game_lab.exe"
            exe.write_bytes(b"lab-fixture")
            blocked_exe = Path(tmp) / "bad_lab.exe"
            blocked_exe.write_bytes(b"bad-fixture")

            def fake_proc(pid, name, path):
                p = Mock()
                p.pid = pid
                p.name.return_value = name
                p.exe.return_value = str(path)
                p.create_time.return_value = 100.0 + pid
                p.username.return_value = "LAB\\Child"
                p.is_running.return_value = True
                return p

            game_proc = fake_proc(20001, "game_lab.exe", exe)
            bad_proc = fake_proc(20002, "bad_lab.exe", blocked_exe)
            terminated = []
            ctl = AppController(
                target_user="LAB\\Child",
                terminate=lambda ident: (terminated.append(ident.exe.name), "terminated")[1],
            )
            ctl._protected_roots = (Path(r"C:\Windows").resolve(),)
            ctl._budget_session_matches = lambda _pid: True

            dt = Mock()
            dt.now.return_value = moment
            with patch.object(c, "datetime", dt):
                c.initialize_state(Path(tmp))

            p1 = _make_policy(
                2, 7200, 10800,
                app_rules=[{"rule_id": "bl-1", "process_name": "bad_lab.exe", "set_by": "parent:1"}],
            )
            p1["content"]["app_budgets"] = [
                {"group_id": "game", "limit_minutes": 1, "apps": [{"process_name": "game_lab.exe"}]}
            ]
            c.submit_policy(p1)
            _run_ticks([moment], locked=True, controller=ctl)
            c.budgets.used["game"] = 61.0
            c.budgets.update(moment.date(), 15.0, "game", active=True)
            self.assertEqual(c.budgets.used["game"], 61.0)
            self.assertEqual(c.budgets.exhausted(), frozenset({"game"}))
            _, selectors = parse_budgets(p1["content"]["app_budgets"])
            ctl.set_rules(p1["content"]["app_rules"], policy_id="policy_v2", policy_version=2)
            ctl.set_budget(selectors, c.budgets.exhausted())
            ctl.scan_once([game_proc])
            self.assertEqual(terminated, ["game_lab.exe"])
            self.assertEqual(ctl.status()["last_event"]["blocked_reason"], "app_budget_exhausted")

            # Parent raises game budget 1m -> 2m.
            terminated.clear()
            p2 = _make_policy(
                3, 7200, 10800,
                app_rules=[{"rule_id": "bl-1", "process_name": "bad_lab.exe", "set_by": "parent:1"}],
            )
            p2["content"]["app_budgets"] = [
                {"group_id": "game", "limit_minutes": 2, "apps": [{"process_name": "game_lab.exe"}]}
            ]
            c.submit_policy(p2)
            _run_ticks([moment], locked=True, controller=ctl)
            self.assertEqual(c.budgets.used["game"], 61.0)
            self.assertEqual(c.budgets.remaining("game"), 59.0)
            self.assertEqual(c.budgets.exhausted(), frozenset())
            self.assertIsNone(ctl.status()["last_event"])
            ctl.set_rules(p2["content"]["app_rules"], policy_id="policy_v3", policy_version=3)
            ctl.scan_once([game_proc, bad_proc])
            # game_lab.exe is allowed again; independent blacklist bad_lab.exe is still terminated.
            self.assertEqual(terminated, ["bad_lab.exe"])
            self.assertEqual(ctl.status()["last_event"]["blocked_reason"], "app_blacklist")

    def test_override_expires_and_usage_preserved(self):
        d = date(2026, 12, 27)
        t = TimeCounter(7200, 10800, d)
        t.update(61, True)
        t.configure_overrides({str(d): 120})
        self.assertEqual(t.used_seconds, 61)
        self.assertEqual(t.quota_seconds, 7200)
        t.advance_day(d + timedelta(days=1))
        self.assertEqual(t.quota_seconds, 7200)
        t.configure_overrides({str(t.current_day): 0})
        self.assertTrue(t.exhausted)

    def test_override_validation(self):
        for raw in ({"2026-12-27": True}, {"20261227": 2}, {"2026-12-27": 1.5}, {"2026-12-27": -1}):
            with self.assertRaises(ValueError):
                validate_overrides(raw)
        with self.assertRaises(ValueError):
            policy_timezone("NoSuch/Zone")

    def test_override_policy_resets_bonus_once_keeps_used_and_unrelated_edits(self):
        moment = datetime(2026, 12, 21, 10)
        with tempfile.TemporaryDirectory() as tmp:
            dt = Mock()
            dt.now.return_value = moment
            with patch.object(c, "datetime", dt):
                c.initialize_state(Path(tmp))
            p = _make_policy(2, 7200, 10800)
            c.submit_policy(p)
            _tick_once(moment)
            c.counter.used_seconds = 60
            c.counter.set_bonus_seconds(moment.date(), 900)
            self.assertEqual(c.current_policy_day(), moment.date())

            # Unrelated edit (schedule + app_rules) preserves bonus.
            p_unrelated = _make_policy(
                3, 7200, 10800,
                app_rules=[{"rule_id": "r1", "process_name": "note.exe", "set_by": "parent:1"}],
            )
            p_unrelated["content"]["schedule"][0][0] = False
            c.submit_policy(p_unrelated)
            _tick_once(moment)
            self.assertEqual(c.counter.bonus_seconds, 900)

            # Same-value override (120m == weekday 120m) preserves bonus.
            p_same = _make_policy(4, 7200, 10800)
            p_same["content"]["daily_quota_overrides"] = {str(moment.date()): 120}
            c.submit_policy(p_same)
            _tick_once(moment)
            self.assertEqual(c.counter.bonus_seconds, 900)

            # Changing today's override 120m -> 60m resets bonus to 0, keeps used.
            p_change = _make_policy(5, 7200, 10800)
            p_change["content"]["daily_quota_overrides"] = {str(moment.date()): 60}
            c.submit_policy(p_change)
            _tick_once(moment)
            self.assertEqual(c.counter.used_seconds, 60)
            self.assertEqual(c.counter.bonus_seconds, 0)
            self.assertEqual(c.counter.quota_seconds, 3600)
            self.assertFalse(c.submit_policy(_make_policy(2, 7200, 10800)))

            # Clearing override back to default (60m -> 120m) resets any new bonus.
            c.counter.set_bonus_seconds(moment.date(), 600)
            p_clear = _make_policy(6, 7200, 10800)
            c.submit_policy(p_clear)
            _tick_once(moment)
            self.assertEqual(c.counter.quota_seconds, 7200)
            self.assertEqual(c.counter.bonus_seconds, 0)
            self.assertEqual(c.counter.used_seconds, 60)

            # Midnight rollover reverts to default weekday/weekend quota.
            p_tomorrow = _make_policy(7, 7200, 10800)
            p_tomorrow["content"]["daily_quota_overrides"] = {str(moment.date()): 30}
            c.submit_policy(p_tomorrow)
            _tick_once(moment)
            self.assertEqual(c.counter.quota_seconds, 1800)
            next_day = moment + timedelta(days=1)
            _tick_once(next_day)
            self.assertEqual(c.counter.quota_seconds, 7200)
            self.assertEqual(c.counter.used_seconds, 0)

    def test_foreground_fraction_switch_restart_and_atomic_outbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.db"
            store = CounterStore(path)
            q = EventQueue(path, 1, 1)
            day = date(2026, 12, 27)
            stamp = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)

            def save(name, delta):
                store.save(
                    day, delta,
                    write_events=lambda conn: q.record_foreground(name, delta, day, stamp, None, conn, q.current_epoch(conn)),
                )

            save("a.exe", 0.7)
            # Reopen across restart before flush; accumulator must survive.
            q = EventQueue(path, 1, 1)
            self.assertEqual(q.read_pending(50), [])
            save("b.exe", 2.0)  # Flushes a.exe (0.7 -> carry 0.7, no event yet)
            save("a.exe", 0.7)  # Flushes b.exe (2.0 -> event 2s), accumulates a.exe (0.7)
            with q._transaction() as conn:
                self.assertTrue(q.flush_foreground(conn, q.current_epoch(conn)))
            records = q.read_pending(50)
            self.assertEqual(
                [(r.event["subject"], r.event["duration_sec"]) for r in records],
                [("b.exe", 2), ("a.exe", 1)],
            )
            self.assertTrue(all(len(r.event) == 7 for r in records))
            ids = [r.event_id for r in records]
            self.assertEqual(ids, [r.event_id for r in q.read_pending(50)])

            with self.assertRaises(RuntimeError):
                def fail(conn):
                    q.record_foreground("c.exe", 65, day, stamp, None, conn, q.current_epoch(conn))
                    raise RuntimeError()
                store.save(day, 99, write_events=fail)
            self.assertEqual(len(q.read_pending(50)), 2)

    def test_foreground_60_ticks_batches_single_event_and_midnight_and_purge(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "batch.db"
            store = CounterStore(path)
            q = EventQueue(path, 1, 1)
            day1 = date(2026, 12, 27)
            day2 = date(2026, 12, 28)
            ts1 = datetime(2026, 12, 27, 16, 59, 55, tzinfo=timezone.utc)
            ts2 = datetime(2026, 12, 27, 17, 0, 5, tzinfo=timezone.utc)

            for i in range(60):
                store.save(
                    day1, float(i + 1),
                    write_events=lambda conn, ts=ts1: q.record_foreground("study.exe", 1.0, day1, ts, "p1", conn, 0),
                )
            rows = q.read_pending(100)
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0].event["subject"], rows[0].event["duration_sec"]), ("study.exe", 60))

            # Midnight rollover flushes day1 with day1 ts before accumulating day2.
            store.save(
                day1, 65.0,
                write_events=lambda conn: q.record_foreground("study.exe", 5.0, day1, ts1, "p1", conn, 0),
            )
            store.save(
                day2, 3.0,
                write_events=lambda conn: q.record_foreground("study.exe", 3.0, day2, ts2, "p1", conn, 0),
            )
            with q._transaction() as conn:
                q.flush_foreground(conn, 0)
            rows = q.read_pending(100)
            self.assertEqual(
                [(r.event["duration_sec"], r.event["ts"]) for r in rows],
                [(60, ts1.isoformat()), (5, ts1.isoformat()), (3, ts2.isoformat())],
            )

            # apply_server_purge wipes both foreground:active and foreground:carry:% keys.
            store.save(
                day2, 4.5,
                write_events=lambda conn: q.record_foreground("carry.exe", 1.5, day2, ts2, "p1", conn, 0),
            )
            store.save(
                day2, 5.0,
                write_events=lambda conn: q.flush_foreground(conn, 0),
            )
            store.save(
                day2, 7.0,
                write_events=lambda conn: q.record_foreground("active.exe", 2.0, day2, ts2, "p1", conn, 0),
            )
            with q._transaction() as conn:
                self.assertEqual(q.apply_server_purge(conn, 1), 1)
                remaining = conn.execute(
                    "SELECT COUNT(*) FROM event_collection_state WHERE collection_key LIKE 'foreground:%'"
                ).fetchone()[0]
                self.assertEqual(remaining, 0)

    def test_run_counter_flushes_foreground_on_idle_and_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            dt = Mock()
            base = datetime(2026, 12, 21, 10, 0, 0)
            dt.now.return_value = base
            with patch.object(c, "datetime", dt):
                c.initialize_state(Path(tmp))
            c.event_queue = EventQueue(c.counter_store.db_path, 1, 1)
            ctl = Mock()
            ctl.foreground_identity.return_value = "notepad.exe"
            ctl.foreground_group.return_value = None
            with patch.object(c, "event_queue", c.event_queue):
                # 2 active ticks (1s each) then 1 idle tick (idle >= 300s) flushes 2s.
                _run_ticks(
                    [base, base + timedelta(seconds=1), base + timedelta(seconds=2)],
                    locked=False,
                    idle_seq=[0.0, 0.0, 305.0],
                    controller=ctl,
                )
                rows = c.event_queue.read_pending(10)
                self.assertEqual(
                    [(r.event["subject"], r.event["duration_sec"]) for r in rows],
                    [("notepad.exe", 2)],
                )
                with c.event_queue._transaction() as conn:
                    active_left = conn.execute(
                        "SELECT COUNT(*) FROM event_collection_state WHERE collection_key = 'foreground:active'"
                    ).fetchone()[0]
                self.assertEqual(active_left, 0)

                # Active tick followed by clean stop flushes via finally.
                _run_ticks(
                    [base + timedelta(seconds=3), base + timedelta(seconds=4)],
                    locked=False,
                    idle=0.0,
                    controller=ctl,
                )
                rows = c.event_queue.read_pending(10)
                self.assertEqual(
                    [(r.event["subject"], r.event["duration_sec"]) for r in rows],
                    [("notepad.exe", 2), ("notepad.exe", 2)],
                )

    def test_pending_error_code_and_dialog_message_and_top20_flag(self):
        device = Mock()
        request = {"request_key": str(uuid4()), "minutes": 15, "note": ""}
        for body, code in (
            (b'{"detail":{"code":"pending_time_request_exists"}}', "pending_time_request_exists"),
            (b'{"detail":"idempotency conflict"}', "time_request_not_confirmed"),
        ):
            device.request.side_effect = HTTPError("https://lab", 409, "Conflict", None, BytesIO(body))
            self.assertEqual(c.forward_time_request(device, request)["error"]["code"], code)

        # RequestDialog._submit catches PendingTimeRequestError and displays exact Vietnamese message.
        dlg = ui_mod.RequestDialog.__new__(ui_mod.RequestDialog)
        dlg._submitting = False
        dlg.current_kind = "time_extension"
        dlg.time_request_pending = False
        dlg.selected_minutes = 15
        dlg.subject_entry = Mock(get=Mock(return_value="quota_daily"))
        dlg.note_entry = Mock(get=Mock(return_value=""))
        dlg.on_done = Mock()
        dlg.destroy = Mock()
        with patch.object(ui_mod, "send_request", side_effect=ui_mod.PendingTimeRequestError("dup")), \
             patch.object(ui_mod.messagebox, "showinfo") as showinfo:
            ui_mod.RequestDialog._submit(dlg)
        showinfo.assert_called_once_with(
            "Đang chờ Ba/Mẹ duyệt",
            "Phụ huynh chưa phê duyệt yêu cầu trước đó.",
            parent=dlg,
        )
        self.assertTrue(dlg.time_request_pending)
        dlg.on_done.assert_called_once()
        dlg.destroy.assert_called_once()

        # Server has_pending_extra_time=True disables Tray button even when top-20 list has no pending extra_time.
        tray = ui_mod.OpenGuardTrayUI.__new__(ui_mod.OpenGuardTrayUI)
        tray.has_pending_time_request = False
        tray.recent_req_container = Mock()
        tray.recent_req_container.winfo_children.return_value = []
        tray.ask_time = Mock()
        tray.btn_ext = Mock()
        tray.btn_ext_lbl = Mock()
        tray.btn_ext_arrow = Mock()
        with patch.object(ui_mod, "RoundedCard"), patch.object(ui_mod.tk, "Label"), patch.object(ui_mod.tk, "Frame"):
            ui_mod.OpenGuardTrayUI._render_recent_requests(tray, [], has_pending_extra_time=True)
        self.assertTrue(tray.has_pending_time_request)
        tray.ask_time.configure.assert_called_with(
            text="Đang chờ Ba/Mẹ duyệt",
            state="disabled",
            bg="#64748B",
            fg="#FFFFFF",
            disabledforeground="#FFFFFF",
            cursor="",
        )
