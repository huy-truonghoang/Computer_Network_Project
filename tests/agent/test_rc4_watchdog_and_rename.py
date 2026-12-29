"""Targeted RC4 tests: BUG-03 (Watchdog lock inversion, WAL, hung pipe close), UX-02, UX-03."""
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch

from agent.ogk_agent.app_control.controller import AppController
from agent.ogk_agent.storage.counter_store import CounterStore
from agent.ogk_agent.storage.event_queue import EventQueue
from agent.ogk_agent.tray import activity as a
from contracts.protected_apps import BACKGROUND_HELPER_NAMES, PROTECTED_NAMES


class RC4WatchdogAndRenameTests(unittest.TestCase):
    def test_bug03_sqlite_wal_enabled_on_stores(self):
        with tempfile.TemporaryDirectory() as tmp:
            cs = CounterStore(Path(tmp) / "agent.db")
            eq = EventQueue(Path(tmp) / "events.db", 1, 1)
            for db_path in (cs.db_path, eq.path):
                with closing(sqlite3.connect(db_path)) as conn:
                    mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
                    self.assertEqual(mode.lower(), "wal")

    def test_bug03_terminate_does_not_hold_app_controller_lock(self):
        entered = threading.Event()
        release = threading.Event()

        def slow_terminate(_identity):
            entered.set()
            release.wait(2.0)
            return "terminated"

        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "mines.exe"
            exe.write_bytes(b"MZ-test-binary")
            proc = MagicMock()
            proc.pid = 42424
            proc.name.return_value = "mines.exe"
            proc.exe.return_value = str(exe)
            proc.create_time.return_value = 100.0
            proc.username.return_value = "LAB\\Child"
            proc.is_running.return_value = True

            ctl = AppController(target_user="LAB\\Child", terminate=slow_terminate)
            ctl._protected_roots = (Path(r"C:\Windows").resolve(),)
            ctl.set_rules([{"process_name": "mines.exe", "action": "block", "rule_id": "r1", "set_by": "parent:1"}])

            t = threading.Thread(target=ctl.scan_once, args=([proc],))
            t.start()
            self.assertTrue(entered.wait(2.0))
            try:
                # status() must respond immediately without waiting for slow _terminate()!
                t0 = time.monotonic()
                st = ctl.status()
                elapsed = time.monotonic() - t0
                self.assertEqual(st["state"], "running")
                self.assertLess(elapsed, 0.1)
            finally:
                release.set()
                t.join(timeout=3.0)
            self.assertEqual(ctl.status()["last_event"]["outcome"], "terminated")

    def test_bug03_poller_closes_stale_pipe_handle_on_timeout(self):
        ready = threading.Event()
        ready.set()
        poller = a.AgentPoller(ready)
        poller.icon_proof = lambda: time.monotonic()
        closed = threading.Event()
        fake_conn = MagicMock()
        fake_conn.close.side_effect = closed.set

        def hung_send(*args, **kwargs):
            holder = kwargs.get("conn_holder")
            if holder is not None:
                holder[0] = fake_conn
            closed.wait(2.0)
            return None, "connection_lost"

        try:
            with patch.object(a, "TIMEOUT_SEC", 0.15), patch.object(a, "send_command", side_effect=hung_send):
                res = poller._attempt(False)
                self.assertEqual(res, (None, "timeout"))
                self.assertTrue(closed.wait(1.0))
        finally:
            poller.stop()

    def test_ux02_defender_protected_and_filecoauth_background(self):
        self.assertIn("defendersessionhelper.exe", PROTECTED_NAMES)
        self.assertIn("msmpeng.exe", PROTECTED_NAMES)
        self.assertIn("securityhealthservice.exe", PROTECTED_NAMES)
        self.assertIn("filecoauth.exe", BACKGROUND_HELPER_NAMES)
        self.assertNotIn("mines.exe", PROTECTED_NAMES)
        self.assertNotIn("mines.exe", BACKGROUND_HELPER_NAMES)
        self.assertNotIn("python.exe", PROTECTED_NAMES)
        self.assertNotIn("python.exe", BACKGROUND_HELPER_NAMES)

    def test_ux03_controller_tracks_canonical_rename_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            orig = Path(tmp) / "mines.exe"
            orig.write_bytes(b"real-mines-content-v1")
            renamed = Path(tmp) / "study puzzle.exe"
            renamed.write_bytes(b"real-mines-content-v1")
            import hashlib
            digest = hashlib.sha256(b"real-mines-content-v1").hexdigest()

            ctl = AppController(
                target_user="LAB\\Child",
                terminate=lambda _id: "terminated",
                on_lifecycle=lambda *args: True,
            )
            ctl._protected_roots = (Path(r"C:\Windows").resolve(),)
            ctl._record_detected_app("mines.exe", "Mine-finding puzzle", digest)
            ctl.set_rules([{"sha256": digest, "process_name": "mines.exe", "action": "block", "rule_id": "r-sha", "set_by": "parent:1"}])

            p = MagicMock()
            p.pid = 51515
            p.name.return_value = "study puzzle.exe"
            p.exe.return_value = str(renamed)
            p.create_time.return_value = 200.0
            p.username.return_value = "LAB\\Child"
            p.is_running.return_value = True

            ctl.scan_once([p])
            ev = ctl.status()["last_event"]
            self.assertIsNotNone(ev)
            self.assertEqual(ev["display_name"], "Mines (Dò mìn)")
            self.assertEqual(ev["detected_filename"], "study puzzle.exe")
            self.assertTrue(ev["rename_detected"])
            self.assertEqual(ev["matched_by"], "sha256")


if __name__ == "__main__":
    unittest.main()
