"""2712 merge regressions. Tk builds real widgets; IPC is isolated from the host."""
import tkinter as tk
import unittest
from unittest.mock import patch

from agent.ogk_agent.tray import tray_ui_custom as tray
from agent.ogk_agent.tray import w4_report_sync as report


class Merge2712TrayTests(unittest.TestCase):
    def test_pending_authoritative_flag_and_rewards_widget_coexist(self):
        root = tk.Tk()
        root.withdraw()
        try:
            with patch.object(tray, "register_windows_notification_identity", return_value=None):
                ui = tray.OpenGuardTrayUI(root)
            ui.current_state = {"time_state": "grace", "quota_seconds": 60,
                                "remaining_seconds": 0, "used_seconds": 60, "grace_remaining_seconds": 42,
                                "policy_version": 2, "schedule_allowed": True}
            ui.grace_remaining_sec = 42
            ui.total_granted_sec = 60
            ui._render_recent_requests([], has_pending_extra_time=True)
            self.assertTrue(ui.has_pending_time_request)
            self.assertEqual(str(ui.ask_time.cget("state")), "disabled")
            self.assertEqual(ui.pending_badge.winfo_manager(), "pack")
            ui._render_recent_requests([{"kind": "unblock", "status": "rejected"}],
                                       has_pending_extra_time=False)
            self.assertFalse(ui.has_pending_time_request)
            self.assertEqual(str(ui.ask_time.cget("state")), "normal")
            self.assertNotEqual(ui.pending_badge.winfo_manager(), "pack")
            ui._render_today_rewards([{"id": "test-1", "title": "Bài tập", "reward_min": 5, "status": "pending"},
                                      {"id": "test-2", "title": "Đọc sách", "reward_min": 10, "status": "acked"}])
            self.assertEqual(len(ui.today_rewards_container.winfo_children()), 2)
            root.update_idletasks()
            self.assertTrue(ui.server_line.winfo_exists())
            self.assertTrue(ui.budget_alert.winfo_exists())
        finally:
            root.destroy()

    def test_child_audit_quota_override_and_friendly_status(self):
        self.assertEqual(report.format_duration_vi(7466), "2 giờ 4 phút")
        self.assertEqual(report.format_request_status_vi("rejected"), "Không được duyệt")
        before = {"daily_quota_overrides": {"2026-12-27": 0}}
        after = {"daily_quota_overrides": {}}
        self.assertIn("Hạn mức riêng 2026-12-27: 0 phút → mặc định",
                      report.summarize_policy_diff(before, after))
        root = tk.Tk()
        root.withdraw()
        try:
            with patch.object(report, "send_command", return_value=(None, "lab IPC unavailable")):
                for mode in (False, True):
                    win = report.T12ReportWindow(root, audit_only=mode)
                    win.withdraw()
                    root.update_idletasks()
                    self.assertTrue(win.content.winfo_exists())
                    win.destroy()
        finally:
            root.destroy()
