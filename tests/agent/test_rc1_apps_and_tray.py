"""RC1 regression suite for FEAT-01 app detection/hash, BUG-05 pythonw exclusion,
BUG-06/07 IPC report/audit errors, UX-01/02/03 Tray UI, and non-blocking dashboard sync.
"""

import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from agent.ogk_agent.app_control.controller import AppController, HashCache, find_app_rule
from agent.ogk_agent.service import console
from agent.ogk_agent.tray import tray_ui_custom as tray
from agent.ogk_agent.tray import w4_report_sync as report
from contracts.app_rules import parse_app_rules


class Rc1AppsAndTrayTests(unittest.TestCase):
    def test_feat01_hash_rename_update_and_similar_name_safety(self):
        with tempfile.TemporaryDirectory(prefix="ogk-app-hash-") as folder:
            base = Path(folder)
            app_a = base / "mygame.exe"
            app_a.write_bytes(b"MZ-binary-alpha-v1")
            renamed = base / "homework_notes.exe"
            shutil.copyfile(app_a, renamed)
            similar = base / "mygame2.exe"
            similar.write_bytes(b"MZ-binary-different")

            cache = HashCache()
            h1, _ = cache.digest(app_a)
            h_renamed, _ = cache.digest(renamed)
            h_similar, _ = cache.digest(similar)
            self.assertEqual(h1, h_renamed)
            self.assertNotEqual(h1, h_similar)

            rules = parse_app_rules([
                {"rule_id": "blk-1", "sha256": h1, "process_name": "mygame.exe", "set_by": "parent:1", "action": "block"}
            ])
            # Renamed executable with identical content is still blocked.
            self.assertIsNotNone(find_app_rule("homework_notes.exe", h_renamed, rules))
            # Different binary with similar name is NOT blocked.
            self.assertIsNone(find_app_rule("mygame2.exe", h_similar, rules))
            # Updated binary with different content changes hash (invalidates cache).
            app_a.write_bytes(b"MZ-binary-alpha-v2-longer")
            h2, _ = cache.digest(app_a)
            self.assertNotEqual(h1, h2)
            self.assertEqual(h2, hashlib.sha256(b"MZ-binary-alpha-v2-longer").hexdigest())
            self.assertIsNone(find_app_rule("mygame.exe", h2, rules))

    def test_bug05_excludes_only_internal_ogk_pythonw(self):
        ctrl = AppController(target_user="child\\demo", target_session=2)
        ctrl.bind_tray_pid(4567)

        ogk_tray_proc = Mock(pid=4567)
        ogk_tray_proc.name.return_value = "pythonw.exe"
        ogk_tray_proc.exe.return_value = r"C:\Python312\pythonw.exe"
        ogk_tray_proc.cmdline.return_value = [r"C:\Python312\pythonw.exe", "-m", "agent.ogk_agent.tray.tray_ui_custom"]
        self.assertTrue(ctrl._is_internal_ogk_process(ogk_tray_proc))

        ogk_by_cmd = Mock(pid=9999)
        ogk_by_cmd.name.return_value = "pythonw.exe"
        ogk_by_cmd.exe.return_value = r"C:\Other\pythonw.exe"
        ogk_by_cmd.cmdline.return_value = [r"C:\Other\pythonw.exe", "-m", "agent.ogk_agent.tray.tray_ui_custom"]
        self.assertTrue(ctrl._is_internal_ogk_process(ogk_by_cmd))

        child_python = Mock(pid=8888)
        child_python.name.return_value = "python.exe"
        child_python.exe.return_value = r"C:\ChildTools\python.exe"
        child_python.cmdline.return_value = [r"C:\ChildTools\python.exe", "homework.py"]
        self.assertFalse(ctrl._is_internal_ogk_process(child_python))

    def test_feat01_detected_app_queue_and_no_paths(self):
        ctrl = AppController(target_user="child\\demo", target_session=2)
        ctrl._record_detected_app(r"C:\Users\Child\Games\BlockCraft.exe", "Block Craft", None)
        dirty1 = ctrl.consume_dirty_detected_apps()
        self.assertEqual(len(dirty1), 1)
        self.assertEqual(dirty1[0]["process_name"], "blockcraft.exe")
        self.assertEqual(dirty1[0]["display_name"], "Block Craft")
        self.assertIsNone(dirty1[0]["sha256"])
        # No repeat upload when unchanged
        ctrl._record_detected_app("blockcraft.exe", "Block Craft", None)
        self.assertEqual(ctrl.consume_dirty_detected_apps(), [])
        # When hash arrives, updates cleanly and replaces hash-pending entry
        digest = "a" * 64
        ctrl._record_detected_app("blockcraft.exe", "Block Craft", digest)
        dirty2 = ctrl.consume_dirty_detected_apps()
        self.assertEqual(len(dirty2), 1)
        self.assertEqual(dirty2[0]["sha256"], digest)
        self.assertNotIn("C:\\", json.dumps(dirty2))

    def test_bug06_07_forward_tray_data_errors_and_audit_only(self):
        device = Mock()
        device.request.side_effect = lambda ep, **_kw: {"items": [{"id": 1, "action": "UPDATE_POLICY"}]} if "audits" in ep else (_ for _ in ()).throw(AssertionError(f"Unexpected call {ep}"))
        res = console.forward_tray_data(device, {"type": "get_report", "period": "day", "tz_offset": 7, "audit_only": True})
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["data"]["audits"]), 1)

        # HTTP 500 -> data_error (NOT server_offline)
        device.request.side_effect = HTTPError("https://x", 500, "err", {}, None)
        res_err = console.forward_tray_data(device, {"type": "get_report", "period": "day", "tz_offset": 7, "audit_only": True})
        self.assertFalse(res_err["ok"])
        self.assertEqual(res_err["error"]["code"], "data_error")

        # OSError -> server_offline
        device.request.side_effect = OSError("connection refused")
        res_off = console.forward_tray_data(device, {"type": "get_report", "period": "day", "tz_offset": 7, "audit_only": True})
        self.assertFalse(res_off["ok"])
        self.assertEqual(res_off["error"]["code"], "server_offline")

        # w4_report_sync preserves distinction
        with patch.object(report, "send_command", return_value=(res_err, None)):
            out = report.build_synced_report("today", 7, audit_only=True)
            self.assertFalse(out["is_live"])
            self.assertEqual(out["error_code"], "data_error")

    def test_ux01_budget_warning_shows_app_and_group_with_fallback(self):
        warned = {}
        data = {
            "budget_day": "2026-12-27",
            "foreground_budget": "game",
            "foreground_budget_app": "notepad.exe",
            "app_budgets": {"game": {"remaining_seconds": 14.2, "used_seconds": 45.8, "limit_seconds": 60}},
        }
        msg, first = tray.budget_warning(data, warned)
        self.assertTrue(first)
        self.assertIn("Notepad sắp hết thời gian sử dụng", msg)
        self.assertIn("Nhóm: Trò chơi", msg)
        self.assertIn("15 giây", msg)
        # Second tick does not spam toast
        _, second = tray.budget_warning(data, warned)
        self.assertFalse(second)
        # Fallback to group name when app name missing
        warned2 = {}
        msg_fb, _ = tray.budget_warning({**data, "foreground_budget_app": None}, warned2)
        self.assertIn("Trò chơi sắp hết thời gian sử dụng", msg_fb)

    def test_ux02_single_instance_windows_and_ux03_reward_toast_once(self):
        root = tk.Tk()
        root.withdraw()
        try:
            with patch.object(tray, "register_windows_notification_identity", return_value=None):
                ui = tray.OpenGuardTrayUI(root)
            sent_toasts = []
            ui._notify_async = lambda msg, title, kind="notification": sent_toasts.append((kind, title, msg))

            # UX-02: opening report twice reuses exact same window instance
            with patch.object(report, "send_command", return_value=(None, "timeout")):
                w1 = ui._open_single_window("report", lambda: report.T12ReportWindow(root))
                w2 = ui._open_single_window("report", lambda: report.T12ReportWindow(root))
                self.assertIs(w1, w2)
                w1.destroy()
                root.update_idletasks()
                self.assertNotIn("report", ui._open_windows)
                w3 = ui._open_single_window("report", lambda: report.T12ReportWindow(root))
                self.assertIsNot(w1, w3)
                w3.destroy()

            # UX-03: first load seeds silently (no spam on startup/reconnect)
            ui._handle_new_reward_notifications([{"id": "t1", "title": "Đọc sách", "reward_min": 10, "status": "pending"}])
            self.assertEqual(sent_toasts, [])
            # Newly added task notifies exactly once
            ui._handle_new_reward_notifications([
                {"id": "t1", "title": "Đọc sách", "reward_min": 10, "status": "pending"},
                {"id": "t2", "title": "Làm Toán", "reward_min": 15, "status": "pending"},
            ])
            self.assertEqual(len(sent_toasts), 1)
            self.assertEqual(sent_toasts[0][0], "reward")
            self.assertIn("Làm Toán", sent_toasts[0][2])
            self.assertIn("+15 phút", sent_toasts[0][2])
            # Reconnect/poll does not repeat
            ui._handle_new_reward_notifications([
                {"id": "t1", "title": "Đọc sách", "reward_min": 10, "status": "pending"},
                {"id": "t2", "title": "Làm Toán", "reward_min": 15, "status": "pending"},
            ])
            self.assertEqual(len(sent_toasts), 1)

            # BUG-01: refresh_dashboard returns immediately without blocking Tk thread
            gate = threading.Event()
            def slow_send(cmd, **_kw):
                gate.wait(2.0)
                return ({"ok": True, "data": {"items": [], "reward_tasks": []}}, None)
            with patch.object(tray, "send_command", side_effect=slow_send):
                t0 = time.monotonic()
                ui.refresh_dashboard()
                elapsed = time.monotonic() - t0
                gate.set()
            self.assertLess(elapsed, 0.2)
            # Wait briefly for worker thread to finish before destroying root
            time.sleep(0.1)
        finally:
            ui.quit_requested.set()
            root.destroy()


if __name__ == "__main__":
    unittest.main()
