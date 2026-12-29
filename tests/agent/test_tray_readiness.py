"""Kiểm tra handshake icon, không mở UI, Pipe thật hoặc khóa màn hình.

Chỉ nạp các hàm/lớp cần kiểm tra bằng AST để cô lập UI và các API Windows.
"""

import ast
import json
import logging
import math
import os
import sqlite3
import threading
import unittest
from agent.ogk_agent.time_tracking.app_budget import AppBudgetTracker
from agent.ogk_agent.ipc.app_budget import budget_status
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, Mock, MagicMock, patch
from uuid import uuid4

from agent.ogk_agent.time_tracking.counter import TimeCounter
from agent.ogk_agent.time_tracking.grace import GracePeriod
from agent.ogk_agent.time_tracking.schedule import WeeklySchedule
from agent.ogk_agent.time_tracking.tray_readiness import can_use_tray_report, TrayWatchdog
from agent.ogk_agent.time_tracking.warnings import WarningTracker


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def load_parts(relative_path, names, namespace):
    namespace.setdefault("Path", Path)
    if relative_path.endswith("activity.py"):
        from agent.ogk_agent.tray.activity import bounded_foreground
        namespace["bounded_foreground"] = bounded_foreground
    if relative_path.endswith("console.py"):
        namespace.setdefault("datetime", datetime)
        names = set(names) | {"_policy_moment_locked"}
        namespace.setdefault("policy_content", {})
        namespace.setdefault("foreground_budget", None)
    path = PROJECT_ROOT / relative_path
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    selected = [
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names
    ]
    if {node.name for node in selected} != set(names):
        raise AssertionError("Missing test target")
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), "exec"), namespace)
    return namespace


class TrayReadinessTests(unittest.TestCase):
    def setUp(self):
        self.env = load_parts(
            "agent/ogk_agent/tray/activity.py",
            {"send_command", "AgentPoller"},
            {
                "json": json, "logging": logging, "threading": threading,
                "connect_pipe": Mock(), "PIPE_NAME": "test-only",
                "TIMEOUT_SEC": 3, "POLL_SEC": 2,
                "get_idle_seconds": Mock(return_value=12.5),
                "is_session_locked": Mock(return_value=False),
                "handle_lock_request": Mock(),
            },
        )
        load_parts("agent/ogk_agent/tray/tray_demo.py", {"TrayApp"}, self.env)

    def make_app(self):
        app = self.env["TrayApp"].__new__(self.env["TrayApp"])
        app._icon_ready = threading.Event()
        app._icon_failed = threading.Event()
        app.poller = Mock()
        app.root = Mock()
        return app

    def test_no_ipc_or_activity_read_before_ready(self):
        self.assertEqual(
            self.env["send_command"]("get_status"), (None, "tray_not_ready")
        )
        self.env["connect_pipe"].assert_not_called()
        self.env["get_idle_seconds"].assert_not_called()

    def test_ready_report_contains_confirmation(self):
        conn = MagicMock()
        conn.__enter__.return_value = conn
        conn.poll.return_value = True
        conn.recv_bytes.return_value = b'{"ok": true, "data": {}}'
        self.env["connect_pipe"].return_value = conn
        response, error = self.env["send_command"]("get_status", icon_ready=True)
        request = json.loads(conn.send_bytes.call_args.args[0])
        self.assertIsNone(error)
        self.assertTrue(response["ok"])
        self.assertEqual(request["activity"], {
            "idle_seconds": 12.5, "is_locked": False, "icon_ready": True,
        })

    def test_budget_opt_in_foreground_and_locked_payload(self):
        conn = MagicMock()
        conn.poll.return_value = True
        conn.recv_bytes.return_value = b'{"ok": true}'
        self.env["connect_pipe"].return_value = conn
        sample = {"pid": 17, "created_at": 123.0}
        with patch("agent.ogk_agent.ipc.app_budget.foreground_sample", return_value=sample) as read:
            for locked in (False, True):
                self.env["is_session_locked"].return_value = locked
                self.env["send_command"]("get_status", icon_ready=True, include_foreground=True)
                activity = json.loads(conn.send_bytes.call_args.args[0])["activity"]
                self.assertEqual(activity.get("foreground"), None if locked else sample)
            read.assert_called_once()

    def test_setup_signals_only_after_showing_icon(self):
        app = self.make_app()
        observed = []

        class Icon:
            _visible = False
            notify = Mock()

            @property
            def visible(self):
                return self._visible

            @visible.setter
            def visible(self, value):
                observed.append(app._icon_ready.is_set())
                self._visible = value

        app._setup(Icon())
        self.assertEqual(observed, [False])
        self.assertTrue(app._icon_ready.is_set())
        self.assertFalse(app._icon_failed.is_set())

    def test_icon_failure_stops_poller_and_closes_ui_on_refresh(self):
        app = self.make_app()

        class BrokenIcon:
            @property
            def visible(self):
                return False

            @visible.setter
            def visible(self, value):
                raise OSError("simulated icon failure")

        with self.assertLogs(level="ERROR"):
            app._setup(BrokenIcon())
        self.assertFalse(app._icon_ready.is_set())
        self.assertTrue(app._icon_failed.is_set())
        app.poller.stop.assert_called_once()
        app.on_quit = Mock()
        app.refresh()
        app.on_quit.assert_called_once()
        app.poller.latest.assert_not_called()

    def test_notification_failure_keeps_visible_icon_ready(self):
        app = self.make_app()
        icon = Mock()
        icon.notify.side_effect = OSError("notification disabled")
        with self.assertLogs(level="WARNING"):
            app._setup(icon)
        self.assertTrue(app._icon_ready.is_set())
        self.assertFalse(app._icon_failed.is_set())
        app.poller.stop.assert_not_called()

    def test_poller_waits_for_icon_and_stops_while_waiting(self):
        ready = threading.Event()
        sent = threading.Event()
        self.env["send_command"] = Mock(
            side_effect=lambda *a, **kw: (sent.set() or {"ok": True}, None)
        )
        poller = self.env["AgentPoller"](ready)
        poller.start()
        try:
            self.assertFalse(sent.wait(0.05))
            ready.set()
            self.assertTrue(sent.wait(1))
            self.env["send_command"].assert_called_with("get_status", icon_ready=True, deadline=ANY, trace=ANY)
        finally:
            poller.stop()
            poller.join(1)
        self.assertFalse(poller.is_alive())

        self.env["send_command"].reset_mock()
        poller = self.env["AgentPoller"](threading.Event())
        poller.start()
        poller.stop()
        poller.join(1)
        self.assertFalse(poller.is_alive())
        self.env["send_command"].assert_not_called()

    def test_shell_probe_matches_installed_pystray_notification_id(self):
        from unittest.mock import patch
        from pystray import _win32
        from agent.ogk_agent.tray.activity import icon_registered
        import ctypes
        icon = Mock(visible=True, _hwnd=1234)
        with patch.object(_win32.win32, "Shell_NotifyIcon") as notify:
            _win32.Icon._message(icon, 0, 0)
            sent = notify.call_args.args[1]
        with patch.object(ctypes.windll.shell32, "Shell_NotifyIconGetRect", return_value=0) as lookup:
            self.assertTrue(icon_registered(icon))
            probe = lookup.call_args.args[0]._obj
            self.assertEqual((probe.hwnd, probe.uid), (sent.hWnd, sent.uID))
            lookup.return_value = -1
            self.assertFalse(icon_registered(icon))

    def test_missing_icon_suppresses_activity_even_after_startup(self):
        ready = threading.Event()
        ready.set()
        poller = self.env["AgentPoller"](ready)
        checked = threading.Event()
        poller.icon_present = lambda: checked.set() or False
        self.env["send_command"] = Mock()
        poller.start()
        try:
            self.assertTrue(checked.wait(2))
        finally:
            poller.stop()
        self.env["send_command"].assert_not_called()
        self.assertEqual(poller.latest(), (None, "tray_not_ready"))

    def test_quit_during_request_does_not_execute_late_lock(self):
        ready = threading.Event()
        ready.set()
        poller = self.env["AgentPoller"](ready)

        def finish_after_quit(*args, **kwargs):
            ready.clear()
            poller.stop()
            return {"ok": True, "data": {"lock_requested": True}}, None

        self.env["send_command"] = finish_after_quit
        poller.run()
        self.env["handle_lock_request"].assert_not_called()

    def test_detached_startup_failure_still_cleans_up(self):
        app = self.make_app()
        app._icon_ready.set()
        app.icon = Mock()
        app.icon.run_detached.side_effect = RuntimeError("startup failed")
        with self.assertRaises(RuntimeError):
            app.run()
        self.assertFalse(app._icon_ready.is_set())
        app.poller.stop.assert_called_once()
        app.icon.stop.assert_called_once()
        app.root.mainloop.assert_not_called()


class ReportRuleTests(unittest.TestCase):
    def test_requires_ready_icon_and_fresh_report_including_boundary(self):
        for ready, age, expected in (
            (True, 0, True), (True, 6, True), (True, 6.01, False),
            (False, 0, False), (False, 10, False),
        ):
            with self.subTest(ready=ready, age=age):
                result = can_use_tray_report(ready, age, 6)
                self.assertIs(type(result), bool)
                self.assertIs(result, expected)


class AgentReadinessTests(unittest.TestCase):
    def test_receiver_validates_ready_flag_and_stamps_locally(self):
        env = load_parts(
            "agent/ogk_agent/service/console.py", {"update_tray_activity"},
            {"state_lock": threading.Lock(), "math": math, "tray_activity": None,
             "time": SimpleNamespace(monotonic=lambda: 100.0)},
        )
        update = env["update_tray_activity"]
        for ready in (None, "true", 1):
            self.assertFalse(update({"idle_seconds": 0, "is_locked": False,
                                     "icon_ready": ready}))
        self.assertIsNone(env["tray_activity"])
        for ready in (False, True):
            self.assertTrue(update({"idle_seconds": 12, "is_locked": False,
                                    "icon_ready": ready}))
            self.assertEqual(env["tray_activity"], {
                "idle_seconds": 12.0, "is_locked": False,
                "icon_ready": ready, "received_at": 100.0,
            })

    def test_counter_counts_only_when_report_is_ready_and_fresh(self):
        scenarios = (
            ("ready", True, 100.0, False, 1, 1, False),
            ("not ready", False, 100.0, False, 1, 0, True),
            ("stale", True, 94.0, False, 1, 0, True),
            ("locked", True, 100.0, True, 1, 0, False),
            ("waiting initially", None, 100.0, False, 1, 0, False),
            ("no first report", None, 100.0, False, 7, 0, True),
        )
        for label, ready, received, locked, ticks, used, stopped in scenarios:
            with self.subTest(label=label):
                clock = SimpleNamespace(now=100.0)
                stop = threading.Event()
                remaining_ticks = [ticks]

                def wait(seconds):
                    if stop.is_set() or remaining_ticks[0] <= 0:
                        return True
                    remaining_ticks[0] -= 1
                    clock.now += seconds
                    return False

                report = None if ready is None else {
                    "idle_seconds": 0.0, "is_locked": locked,
                    "icon_ready": ready, "received_at": received,
                }
                counter = TimeCounter(180, 300, date(2026, 11, 27))
                env = load_parts(
                    "agent/ogk_agent/service/console.py", {"run_counter"},
                    {
                        "budget_selectors": (), "app_controller": None,
                        "budgets": AppBudgetTracker(counter.current_day, {}),
                        "USE_TRAY_ACTIVITY": True, "TRAY_REPORT_TIMEOUT_SECONDS": 6,
                        "tray_activity": report, "can_use_tray_report": can_use_tray_report,
                        "time": SimpleNamespace(monotonic=lambda: clock.now, time=lambda: 1800000000.0),
                        "datetime": SimpleNamespace(now=lambda: datetime(2026, 11, 27, 12)),
                        "stop_event": SimpleNamespace(wait=wait), "state_lock": threading.Lock(),
                        "request_stop": stop.set, "logging": Mock(),
                        "observe_policy_expiry": lambda: None, "policy_expiry": None,
                         "event_queue": None, "sqlite3": sqlite3,
                         "active_policy": {},
                        "counter": counter, "grace_period": GracePeriod(60),
                        "weekly_schedule": WeeklySchedule([[True] * 48 for _ in range(7)]),
                        "warning_tracker": WarningTracker(), "IDLE_TIMEOUT_SECONDS": 300,
                        "pending_policy": None, "warning_state": {}, "activity_status": {},
                        "time_status": {}, "counter_store": Mock(), "uuid4": uuid4,
                        "get_idle_seconds": Mock(side_effect=AssertionError("Unexpected Session 0 read")),
                        "is_session_locked": Mock(side_effect=AssertionError("Unexpected Session 0 read")),
                        "lock_workstation": Mock(side_effect=AssertionError("Unexpected desktop lock")),
                    },
                )
                env["run_counter"]()
                self.assertEqual(counter.used_seconds, used)
                self.assertEqual(stop.is_set(), stopped)
                env["get_idle_seconds"].assert_not_called()
                env["is_session_locked"].assert_not_called()
                env["lock_workstation"].assert_not_called()

    def test_ipc_requests_lock_only_for_current_ready_report(self):
        for service in (True, False):
            with self.subTest(service=service):
                stop = threading.Event()
                responses = []
                requests = [
                    {"type": "get_status", "activity": {
                        "idle_seconds": 0, "is_locked": False, "icon_ready": True}},
                    {"type": "get_status"},
                    {"type": "get_status", "activity": {
                        "idle_seconds": 0, "is_locked": False, "icon_ready": False}},
                ]

                class Connection:
                    def __init__(self, request):
                        self.request = request

                    def poll(self, timeout):
                        return True

                    def recv_bytes(self, maxlength=None):
                        return json.dumps(self.request).encode()

                    def send_bytes(self, data):
                        responses.append(json.loads(data))
                        if len(responses) == 3:
                            stop.set()

                    def close(self):
                        pass

                class Listener:
                    def __init__(self, *args, **kwargs):
                        pass

                    def accept(self):
                        return Connection(requests.pop(0))

                    def close(self):
                        pass

                class NoWorkerThread:
                    def __init__(self, **kwargs):
                        self.ident = None

                    def start(self):
                        pass

                    def join(self, timeout):
                        pass

                env = load_parts(
                    "agent/ogk_agent/service/console.py",
                    {"update_tray_activity", "build_status_data", "run_agent"},
                    {
                        "threading": SimpleNamespace(Thread=NoWorkerThread, Event=threading.Event),
                        "Listener": Listener, "PIPE_NAME": "test-only", "HEARTBEAT_URL": None,
                        "sys": SimpleNamespace(argv=[]), "json": json, "math": math,
                        "logging": Mock(), "state_lock": threading.Lock(), "stop_event": stop,
                        "time": SimpleNamespace(monotonic=lambda: 100.0),
                        "request_stop": stop.set, "TrayWatchdog": TrayWatchdog, "run_counter": Mock(), "tray_activity": None,
                        "run_app_control": Mock(),
                         "record_app_event": Mock(),
                        "network_status": {"websocket": "not_started", "heartbeat": "not_started"},
                        "observe_policy_expiry": lambda: None, "policy_expiry": None,
                        "dns_runtime": None,
                        "initialize_state": Mock(), "DeviceClient": SimpleNamespace(load=Mock(return_value=None)),
                        "DEFAULT_DATA_DIR": PROJECT_ROOT, "os": os,
                        "can_use_tray_report": can_use_tray_report, "TRAY_REPORT_TIMEOUT_SECONDS": 6,
                        "budget_selectors": (), "budget_status": budget_status,
                        "budgets": AppBudgetTracker(date(2026, 11, 27), {}),
                        "active_policy": {"version": 2},
                        "datetime": datetime,
                        "weekly_schedule": WeeklySchedule([[True] * 48 for _ in range(7)]),
                        "counter": SimpleNamespace(used_seconds=180.0, remaining_seconds=0.0,
                                                   exhausted=True, current_day=date(2026, 11, 27), quota_seconds=180),
                        "warning_state": {}, "time_status": {"state": "blocked", "blocked_reason": "quota_exhausted"},
                        "grace_period": SimpleNamespace(remaining_seconds=0.0),
                        "activity_status": {"idle_seconds": 0, "is_idle": False, "is_locked": False},
                    },
                )
                env["run_agent"](use_tray_activity=service)
                self.assertTrue(all(r["data"]["schedule_allowed"] for r in responses))
                self.assertEqual(
                    [r["data"]["lock_requested"] for r in responses],
                    [True, False, False] if service else [False, False, False],
                )


if __name__ == "__main__":
    unittest.main()
