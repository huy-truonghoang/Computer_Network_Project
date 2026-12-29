import threading
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch, Mock
from agent.ogk_agent.tray.activity import bounded_foreground
from agent.ogk_agent.tray.tray_ui_custom import connection_text, budget_warning, OpenGuardTrayUI
from agent.ogk_agent.dns import windows_config as dns


class Hotfix(unittest.TestCase):
    def test_slow_sample_is_discarded_and_not_queued(self):
        gate = threading.Event()
        late = threading.Event()
        def slow():
            gate.wait(2)
            late.set()
            return {"pid": 999}
        try:
            self.assertIsNone(bounded_foreground(slow, .02))
            self.assertIsNone(bounded_foreground(lambda: self.fail("Worker overlap")))
        finally:
            gate.set()
        self.assertTrue(late.wait(1))
        from agent.ogk_agent.tray.activity import _foreground_slot
        self.assertTrue(_foreground_slot.acquire(timeout=1))
        _foreground_slot.release()
        self.assertEqual(bounded_foreground(lambda: {"pid": 42}, 1), {"pid": 42})

    def test_retry_only_before_snapshot(self):
        with TemporaryDirectory() as folder:
            lease = dns.WindowsDnsLease(4, Path(folder))
            timeout = subprocess.TimeoutExpired("Apply", 35)
            with patch.object(lease,"healthy",return_value=True), patch.object(dns.time,"sleep"), patch.object(
                    dns,"_configure",side_effect=[timeout,None]) as configure:
                lease._apply_ready("guid")
                self.assertEqual(configure.call_count,2)
            lease.backup.touch()
            with patch.object(lease,"healthy",return_value=True), patch.object(
                    dns,"_configure",side_effect=timeout) as configure:
                with self.assertRaises(subprocess.TimeoutExpired):
                    lease._apply_ready("guid")
                self.assertEqual(configure.call_count,1)

    def test_network_cycle(self):
        data={"policy_expiry":{"state":"valid"},"network":{"websocket":"connected","heartbeat":"online"}}
        self.assertEqual(connection_text(data),"Đã kết nối máy chủ")
        data["network"].update(websocket="disconnected",heartbeat="offline")
        self.assertEqual(connection_text(data),"Mất kết nối máy chủ — vẫn áp dụng quy định đã lưu")
        data["policy_expiry"]["state"]="expired"
        self.assertNotIn("vẫn áp dụng",connection_text(data))
        data["network"]["websocket"]="connected"
        self.assertEqual(connection_text(data),"Đã kết nối máy chủ")
        self.assertEqual(connection_text({}),"Chưa xác định kết nối")

    def test_countdown_rearm_and_pause(self):
        warned={}
        data={"foreground_budget":"game","budget_day":"d","app_budgets":{"game":{}}}
        def tick(left):
            data["app_budgets"]["game"]["remaining_seconds"]=left
            return budget_warning(data,warned)
        self.assertFalse(tick(16)[1])
        self.assertTrue(tick(15)[1])
        self.assertFalse(tick(9)[1])
        data["is_locked"]=True
        self.assertEqual(tick(8),("",False))
        data["is_locked"]=False
        self.assertFalse(tick(7)[1])
        tick(65)
        self.assertTrue(tick(14)[1])
        data["budget_day"]="next"
        self.assertTrue(tick(14)[1])
        self.assertEqual(tick(0),("",False))

    def test_budget_banner(self):
        ui=Mock()
        ui.current_state={"app_budgets":{"game":{"used_seconds":61,"limit_seconds":60}}}
        OpenGuardTrayUI._set_block_banner(ui,{"reason":"budget","subject":"notepad.exe",
            "blocked_reason":"app_budget_exhausted","rule_id":"budget:game:0"})
        self.assertIn("đã hết thời gian",ui.block_title_var.set.call_args.args[0])
        self.assertIn("Trò chơi",ui.block_reason_var.set.call_args.args[0])
