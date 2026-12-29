"""RC3 regression tests: BUG-01 (DNS outside dataset), BUG-02 (stale block clearing), UX-01 (Tray order), UX-02 (friendly names & helpers)."""
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from agent.ogk_agent.app_control.controller import AppController
from agent.ogk_agent.dns.domain_rules import dns_event_subject
from agent.ogk_agent.dns.runtime import DnsRuntime, DnsSettings
from agent.ogk_agent.storage.event_queue import EventQueue
from contracts.app_names import friendly_app_name
from contracts.protected_apps import BACKGROUND_HELPER_NAMES, PROTECTED_NAMES


class RC3DnsTrayAppsTests(unittest.TestCase):
    def test_bug01_outside_dataset_dns_psl_and_internal_exclusion(self):
        self.assertEqual(dns_event_subject("www.youtube.com"), "youtube.com")
        self.assertEqual(dns_event_subject("music.youtube.com"), "youtube.com")
        self.assertEqual(dns_event_subject("courses.hcmus.edu.vn"), "hcmus.edu.vn")
        self.assertEqual(dns_event_subject("docs.wikipedia.org"), "wikipedia.org")
        # Non-public / internal / reverse DNS must never become public website subjects.
        for internal in (
            "printer.local",
            "router.lan",
            "app.internal",
            "localhost",
            "192.168.1.1",
            "1.0.0.127.in-addr.arpa",
            "router.home.arpa",
            "_dns.resolver.arpa",
            "private-token.unknown.invalid",
        ):
            self.assertEqual(dns_event_subject(internal), "", f"Unexpected subject for {internal}")

        with tempfile.TemporaryDirectory() as tmp:
            queue = EventQueue(Path(tmp) / "agent.db", 11, 5)
            recorded = []

            def sink(action, subject, policy_id):
                recorded.append((action, subject))
                dom = dns_event_subject(subject)
                if dom:
                    queue.record_dns(dom, blocked=(action == "block"), policy_id=policy_id)

            rt = DnsRuntime(DnsSettings(enabled=True, upstream="1.1.1.1", port=0, ipv6=False), on_decision=sink)
            rt.set_policy(
                {"whitelist": [], "blacklist": [{"domain": "youtube.com", "rule_id": "b1", "set_by": "parent:1"}], "safesearch": True},
                1,
                policy_id="p1",
            )
            # Blocked YouTube records blocked pair; Facebook still blocked by default dataset.
            self.assertEqual(rt._decide("www.youtube.com")[0], "block")
            self.assertEqual(rt._decide("m.facebook.com")[0], "block")
            # Remove YouTube from blacklist -> allowed AND recorded under registered domain.
            rt.set_policy({"whitelist": [], "blacklist": [], "safesearch": True}, 2, policy_id="p2")
            self.assertEqual(rt._decide("music.youtube.com")[0], "allow")
            self.assertEqual(rt._decide("docs.wikipedia.org")[0], "allow")
            self.assertEqual(rt._decide("en.wikipedia.org")[0], "allow")
            self.assertEqual(rt._decide("printer.local")[0], "allow")
            self.assertEqual(rt._decide("1.0.0.127.in-addr.arpa")[0], "allow")
            # NT6 remains protected with fixed code "nt6"
            self.assertEqual(rt._decide("courses.hcmus.edu.vn")[0], "allow")
            self.assertIn(("allow", "nt6"), recorded)

            events = queue.read_pending()
            allowed_subjects = [e.event["subject"] for e in events if e.event["type"] == "domain_query"]
            blocked_subjects = [e.event["subject"] for e in events if e.event["type"] == "blocked_domain"]
            self.assertIn("youtube.com", blocked_subjects)
            self.assertIn("facebook.com", blocked_subjects)
            # wikipedia.org subdomains deduplicated to 1 allowed row!
            self.assertEqual(allowed_subjects.count("wikipedia.org"), 1)
            self.assertNotIn("printer.local", allowed_subjects)
            self.assertNotIn("127.in-addr.arpa", allowed_subjects)
            # After unblocking youtube.com, allowed domain_query count becomes 2 (1 paired with block + 1 unblocked).
            self.assertEqual(allowed_subjects.count("youtube.com"), 2)

            # Purge clears DNS queue and dedup cache
            with queue._transaction() as db:
                queue.apply_server_purge(db, 1)
            self.assertEqual(queue.read_pending(), [])
            self.assertEqual(queue._dns_dedup_cache, {})

    def test_bug02_stale_app_and_dns_block_notices_clear_on_policy_update(self):
        from contracts.app_rules import parse_app_rules

        ctrl = AppController()
        ctrl.set_rules([{"process_name": "notepad.exe", "action": "block", "rule_id": "r1", "set_by": "parent:1"}],
                       policy_id="p1", policy_version=1)
        ctrl._last_event = {
            "blocked_reason": "app_blacklist",
            "rule_id": "r1",
            "set_by": "parent:1",
            "pid": 9999,
            "process_name": "notepad.exe",
            "matched_by": "process_name",
            "outcome": "terminated",
            "observed_at": time.time(),
        }
        # Allow Notepad -> stale block clears immediately
        ctrl.set_rules([{"process_name": "notepad.exe", "action": "allow", "rule_id": "r2", "set_by": "parent:1"}],
                       policy_id="p2", policy_version=2)
        self.assertIsNone(ctrl.status()["last_event"])

        # Blocked by BOTH blacklist and exhausted budget -> removing blacklist keeps budget block active
        ctrl.set_rules([{"process_name": "notepad.exe", "action": "block", "rule_id": "r1", "set_by": "parent:1"}],
                       policy_id="p3", policy_version=3)
        budget_sel = parse_app_rules([{"process_name": "notepad.exe", "action": "block", "rule_id": "budget:game:0", "set_by": "parent:1"}])
        ctrl.set_budget(budget_sel, frozenset({"game"}))
        ctrl._last_event = {
            "blocked_reason": "app_blacklist",
            "rule_id": "r1",
            "set_by": "parent:1",
            "pid": 9999,
            "process_name": "notepad.exe",
            "matched_by": "process_name",
            "outcome": "terminated",
            "observed_at": time.time(),
        }
        ctrl.set_rules([], policy_id="p4", policy_version=4)
        self.assertIsNotNone(ctrl.status()["last_event"])
        self.assertEqual(ctrl.status()["last_event"]["blocked_reason"], "app_budget_exhausted")

        # Lifting budget exhaustion now clears notice completely
        ctrl.set_budget(budget_sel, frozenset())
        self.assertIsNone(ctrl.status()["last_event"])

        # DNS block cleared when removed from blacklist
        rt = DnsRuntime(DnsSettings(enabled=True, upstream="1.1.1.1", port=0, ipv6=False))
        rt.set_policy({"whitelist": [], "blacklist": [{"domain": "youtube.com", "rule_id": "d1", "set_by": "parent:1"}]}, 1)
        self.assertEqual(rt._decide("www.youtube.com")[0], "block")
        self.assertIsNotNone(rt.status()["last_event"])
        rt.set_policy({"whitelist": [], "blacklist": []}, 2)
        self.assertIsNone(rt.status()["last_event"])

    def test_ux01_tray_budget_alert_order_and_text(self):
        import agent.ogk_agent.tray.tray_ui_custom as tray_mod

        root = tk.Tk()
        root.withdraw()
        try:
            payload = {
                "ok": True,
                "data": {
                    "agent_state": "running",
                    "policy_version": 42,
                    "policy_source": "server",
                    "policy_expiry": {"state": "valid", "reason": None},
                    "network": {"websocket": "connected", "heartbeat": "online"},
                    "quota_seconds": 3600,
                    "used_seconds": 1800,
                    "remaining_seconds": 1800,
                    "grace_remaining_seconds": 0,
                    "time_state": "active",
                    "is_idle": False,
                    "is_locked": False,
                    "schedule_allowed": True,
                    "budget_day": "2026-12-28",
                    "foreground_budget": "game",
                    "foreground_budget_app": "notepad.exe",
                    "app_budgets": {"game": {"limit_seconds": 60, "used_seconds": 45, "remaining_seconds": 15}},
                    "last_block": None,
                    "warning": {},
                },
            }
            with patch.object(tray_mod, "register_windows_notification_identity", return_value=None), \
                 patch.object(tray_mod, "AgentPoller") as mock_poller_cls, \
                 patch.object(tray_mod, "send_command", return_value=({"ok": True, "data": {"items": []}}, None)):
                mock_poller_cls.return_value.latest.return_value = (payload, None)
                ui = tray_mod.OpenGuardTrayUI(root)
                ui._notify_async = lambda *args, **kwargs: None
                ui.refresh_agent_status()
                root.update_idletasks()
                order = sorted(ui.page_today.pack_slaves(), key=lambda s: s.winfo_y())
                idx_quota = order.index(ui.quota_card)
                idx_alert = order.index(ui.budget_alert)
                idx_server = order.index(ui.server_line)
                idx_block = order.index(ui.block_card)
                idx_reward = order.index(ui.today_reward_card)
                self.assertEqual(idx_alert, idx_quota + 1)
                self.assertLess(idx_alert, idx_server)
                self.assertLess(idx_server, idx_block)
                self.assertLess(idx_block, idx_reward)
                self.assertEqual(
                    ui.budget_alert.cget("text"),
                    "Notepad sắp hết thời gian sử dụng\nNhóm: Trò chơi\nEm còn 15 giây. Hãy lưu nội dung trước khi ứng dụng đóng.",
                )
        finally:
            root.destroy()

    def test_ux02_friendly_names_and_process_separation(self):
        self.assertEqual(friendly_app_name("WindowsCamera.exe"), "Camera")
        self.assertEqual(friendly_app_name("CalculatorApp.exe"), "Máy tính")
        self.assertEqual(friendly_app_name("msedge.exe"), "Microsoft Edge")
        self.assertEqual(friendly_app_name("mines.exe", "Mine-finding puzzle"), "Mines (Dò mìn)")
        self.assertEqual(friendly_app_name("custompuzzle.exe", "Mine-finding puzzle"), "Mines (Dò mìn)")
        # Unknown apps must never be fabricated
        self.assertEqual(friendly_app_name("mytool.exe"), "mytool.exe")
        self.assertIn("searchhost.exe", PROTECTED_NAMES)
        self.assertIn("lockapp.exe", PROTECTED_NAMES)
        self.assertIn("msedgewebview2.exe", BACKGROUND_HELPER_NAMES)
        self.assertIn("vboxtray.exe", BACKGROUND_HELPER_NAMES)
        # User apps & Python must remain controllable
        for user_app in ("python.exe", "pythonw.exe", "notepad.exe", "calculatorapp.exe", "windowscamera.exe", "msedge.exe"):
            self.assertNotIn(user_app, PROTECTED_NAMES)
            self.assertNotIn(user_app, BACKGROUND_HELPER_NAMES)


if __name__ == "__main__":
    unittest.main()
