"""Targeted tests for BUG-05 (child-friendly Tray copy), BUG-07 (notification identity), and BUG-08 (grace UI)."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from agent.ogk_agent.tray.tray_ui_custom import (
    OpenGuardTrayUI,
    ROSE_SOFT,
    ROSE_TEXT,
    RoundedCard,
    agent_status_text,
    register_windows_notification_identity,
)


class TrayUiPolishTests(unittest.TestCase):
    def _make_tray(self):
        tray = OpenGuardTrayUI.__new__(OpenGuardTrayUI)
        tray.current_state = {}
        tray.last_blocked_subject = ""
        for attr in (
            "poller", "ask_time", "quota_main_var", "quota_sub_var", "quota_title_var",
            "progress_bar", "agent_status_var", "sync_footer_var", "schedule_var",
            "block_card", "block_top_line", "block_icon_var", "block_icon_lbl",
            "block_title_var", "block_title_lbl", "block_reason_var", "block_reason_lbl",
            "review_link", "quota_card", "quota_title_lbl", "quota_main_lbl",
            "detail_label", "grace_alert_lbl", "status_dot_lbl", "status_text_lbl",
            "_render_recent_requests",
        ):
            setattr(tray, attr, Mock())
        tray.grace_alert_lbl.winfo_ismapped.return_value = False
        tray.review_link.winfo_ismapped.return_value = False
        tray.root = Mock()
        tray.root.winfo_children.return_value = []
        tray.tray_icon = Mock()
        tray.show_window = Mock()
        return tray

    def test_bug05_friendly_timer_and_no_debug_tokens(self):
        base = {
            "quota_seconds": 3600, "used_seconds": 600, "policy_version": 4,
            "policy_source": "server", "time_state": "active", "schedule_allowed": True,
            "last_block": {
                "subject": "notepad.exe",
                "reason": "termination_pending",
                "rule_id": "550e8400-e29b-41d4-a716-446655440000",
                "set_by": "parent:1",
            },
        }
        cases = [
            (1800, "Em còn thời gian sử dụng máy."),
            (540, "Sắp hết giờ rồi, em nhớ lưu bài nhé!"),
            (240, "Em sắp hết thời gian sử dụng rồi."),
            (45, "Em chỉ còn chưa đầy 1 phút. Hãy lưu bài nhé!"),
        ]
        for remaining, expected in cases:
            with self.subTest(remaining=remaining):
                status, detail = agent_status_text({**base, "remaining_seconds": remaining})
                self.assertEqual(detail, expected)
                for forbidden in ("550e8400", "parent:1", "termination_pending", "quota_exhausted", "outside_schedule"):
                    self.assertNotIn(forbidden, detail)
                    self.assertNotIn(forbidden, status)

        tray = self._make_tray()
        tray._set_block_banner(base["last_block"])
        self.assertEqual(tray.last_blocked_subject, "notepad.exe")
        tray.block_title_var.set.assert_called_with("Notepad chưa được phép")
        reason_arg = tray.block_reason_var.set.call_args.args[0]
        self.assertIn("Lý do: Ứng dụng nằm trong danh sách chặn.", reason_arg)
        self.assertIn("Người đặt: Bố/Mẹ", reason_arg)
        for forbidden in ("550e8400", "parent:1", "termination_pending"):
            self.assertNotIn(forbidden, reason_arg)

    def test_bug05_offline_message(self):
        tray = self._make_tray()
        tray.current_state = {}
        tray._render_quota_display()
        tray.quota_sub_var.set.assert_called_with("Đang kết nối lại. Em chờ một chút nhé!")
        tray._set_block_banner(None)
        tray.block_reason_var.set.assert_called_with("Đang kết nối lại. Em chờ một chút nhé!")

    def test_bug08_grace_red_alert_without_mutating_quota(self):
        tray = self._make_tray()
        data = {
            "quota_seconds": 180, "remaining_seconds": 0, "used_seconds": 180,
            "grace_remaining_seconds": 47, "policy_version": 5, "time_state": "grace",
            "schedule_allowed": True,
        }
        tray.poller.latest.return_value = ({"ok": True, "data": data}, None)
        tray.refresh_agent_status()
        tray.quota_card.set_palette.assert_called_with(bg=ROSE_SOFT, border_color="#FCA5A5", border_width=2)
        tray.quota_title_var.set.assert_called_with("Thời gian ân hạn")
        tray.quota_main_var.set.assert_called_with("00:47")
        tray.grace_alert_lbl.pack.assert_called_once()
        tray.ask_time.pack.assert_called_once()
        sub = tray.quota_sub_var.set.call_args.args[0]
        self.assertIn("Đã hết giờ! Em còn 47 giây để lưu bài.", sub)
        self.assertIn("tự động khóa", sub)
        self.assertEqual(data["grace_remaining_seconds"], 47)
        self.assertEqual(data["quota_seconds"], 180)
        tray.quota_main_lbl.configure.assert_called_with(bg=ROSE_SOFT, fg=ROSE_TEXT, font=("Segoe UI", 32, "bold"))
        tray.ask_time.configure.assert_called_with(
            text="Xin thêm thời gian",
            state="normal",
            bg=ROSE_TEXT,
            fg="#FFFFFF",
            activebackground="#991B1B",
            activeforeground="#FFFFFF",
            cursor="hand2",
        )

    def test_bug09_grace_ask_time_button_high_contrast(self):
        import tkinter as tk

        root = tk.Tk()
        try:
            root.withdraw()
            card = RoundedCard(root, radius=20, bg="#E7F4EC", border_color="#C9E6D4", border_width=1)
            btn = tk.Button(
                card.inner,
                text="Xin thêm thời gian",
                bg=ROSE_TEXT,
                fg="#FFFFFF",
                activebackground="#991B1B",
                activeforeground="#FFFFFF",
                highlightthickness=0,
                relief="flat",
                bd=0,
            )
            btn.pack()
            card.set_palette(bg=ROSE_SOFT, border_color="#FCA5A5", border_width=2)
            self.assertEqual(btn.cget("bg"), ROSE_TEXT)
            self.assertEqual(btn.cget("fg"), "#FFFFFF")
        finally:
            root.destroy()

        tray = self._make_tray()
        tray.current_state = {
            "quota_seconds": 180, "remaining_seconds": 0, "used_seconds": 180,
            "grace_remaining_seconds": 0, "policy_version": 5, "time_state": "blocked",
            "blocked_reason": "quota_exhausted", "is_locked": False,
        }
        tray.remaining_sec = 0
        tray.total_granted_sec = 180
        tray._render_quota_display()
        tray.ask_time.configure.assert_called_with(
            text="Xin thêm thời gian",
            state="normal",
            bg=ROSE_TEXT,
            fg="#FFFFFF",
            activebackground="#991B1B",
            activeforeground="#FFFFFF",
            cursor="hand2",
        )

    def test_bug12_tray_pending_time_request_blocks_duplicate_and_allows_unblock(self):
        from io import BytesIO
        from urllib.error import HTTPError
        from uuid import uuid4
        from agent.ogk_agent.service import console
        from agent.ogk_agent.tray import tray_ui_custom as ui_mod

        fake_device = Mock()
        fake_device.request.side_effect = HTTPError(
            "https://test/devices/requests", 409, "Conflict", None, BytesIO(b'{"detail":{"code":"pending_time_request_exists"}}'),
        )
        res = console.forward_time_request(
            fake_device, {"request_key": str(uuid4()), "minutes": 15, "note": "Học bài"},
        )
        self.assertEqual(
            res, {"ok": False, "error": {"code": "pending_time_request_exists", "retryable": False}},
        )

        tray = self._make_tray()
        tray.has_pending_time_request = False
        tray.recent_req_container = Mock()
        tray.recent_req_container.winfo_children.return_value = []
        tray.btn_ext = Mock()
        tray.btn_ext_lbl = Mock()
        tray.btn_ext_arrow = Mock()

        # Pending extra_time disables ask_time and btn_ext, blocks extra_time dialog, allows unblock dialog.
        with patch.object(ui_mod, "RoundedCard"), patch.object(ui_mod.tk, "Label"), patch.object(ui_mod.tk, "Frame"):
            OpenGuardTrayUI._render_recent_requests(tray, [{"kind": "time_extension", "status": "pending", "minutes": 15}])
        self.assertTrue(tray.has_pending_time_request)
        tray.ask_time.configure.assert_called_with(
            text="Đang chờ Ba/Mẹ duyệt",
            state="disabled",
            bg="#64748B",
            fg="#FFFFFF",
            disabledforeground="#FFFFFF",
            cursor="",
        )
        tray.btn_ext_lbl.configure.assert_called_with(
            text="🕒  Đang chờ Ba/Mẹ duyệt", bg=ui_mod.AMBER_SOFT, fg=ui_mod.AMBER_TEXT,
        )
        with patch.object(ui_mod, "RequestDialog") as dlg_mock:
            tray.open_request_dialog("time_extension")
            dlg_mock.assert_not_called()
            tray.open_request_dialog("false_positive", default_subject="example.edu.vn")
            dlg_mock.assert_called_once()

        # After approved/rejected, button re-enables for a new request.
        with patch.object(ui_mod, "RoundedCard"), patch.object(ui_mod.tk, "Label"), patch.object(ui_mod.tk, "Frame"):
            OpenGuardTrayUI._render_recent_requests(tray, [{"kind": "time_extension", "status": "approved", "minutes": 15}])
        self.assertFalse(tray.has_pending_time_request)
        tray.ask_time.configure.assert_called_with(
            text="Xin thêm thời gian",
            state="normal",
            bg=ROSE_TEXT,
            fg="#FFFFFF",
            activebackground="#991B1B",
            activeforeground="#FFFFFF",
            cursor="hand2",
        )
        with patch.object(ui_mod, "RoundedCard"), patch.object(ui_mod.tk, "Label"), patch.object(ui_mod.tk, "Frame"):
            OpenGuardTrayUI._render_recent_requests(tray, [{"kind": "time_extension", "status": "rejected", "minutes": 15}])
        self.assertFalse(tray.has_pending_time_request)

    def test_bug07_registers_windows_notification_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("winreg.CreateKeyEx") as create_key, \
                 patch("winreg.SetValueEx") as set_val, \
                 patch("ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID") as set_aumid:
                ico = register_windows_notification_identity(Path(tmp))
                self.assertIsNotNone(ico)
                self.assertTrue(ico.is_file())
                create_key.assert_called_once()
                values = {call.args[1]: call.args[4] for call in set_val.call_args_list}
                self.assertEqual(values["DisplayName"], "OpenGuard Kids")
                self.assertEqual(values["IconUri"], str(ico))
                set_aumid.assert_called_once_with("OpenGuardKids.Tray")


if __name__ == "__main__":
    unittest.main()
