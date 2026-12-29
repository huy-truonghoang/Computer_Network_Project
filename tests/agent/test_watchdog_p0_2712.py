"""P0 regression: simulated native stalls, never a real Windows desktop lock."""
import json
import threading
import time
import unittest
from unittest.mock import MagicMock, patch
from agent.ogk_agent.tray import activity as a
from agent.ogk_agent.tray.shell_readiness import IconMonitor, ShellNotifications
from agent.ogk_agent.time_tracking.tray_readiness import TrayWatchdog


def until(check, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(.025)
    return bool(check())


class WatchdogP0(unittest.TestCase):
    def test_25_second_shell_query_and_toast_do_not_hold_activity(self):
        ready = threading.Event(); ready.set()
        release = threading.Event()
        entered = threading.Event(); toast_entered = threading.Event()
        first = threading.Event()
        def query():
            if not first.is_set():
                first.set()
                entered.set()
                release.wait(28)
            return True
        def notify(*_):
            toast_entered.set()
            release.wait(28)
        monitor = IconMonitor(query, lambda: self.fail("unexpected repair"), ready.is_set)
        toast = ShellNotifications(notify)
        poller = a.AgentPoller(ready); poller.icon_proof = monitor.proof
        sent = []
        def send(*args, **kw):
            proof = kw["icon_proof"]()
            if proof is None:
                return None, "tray_not_ready"
            sent.append(time.monotonic())
            return {"ok": True, "data": {"activity_accepted": True}}, None
        with patch.object(a, "send_command", side_effect=send):
            monitor.start(); poller.start()
            try:
                toast.submit("10 min", "OGK", "quota")
                self.assertTrue(entered.wait(2))
                self.assertTrue(toast_entered.wait(2))
                self.assertTrue(until(lambda: len(sent) >= 2, 4))
                time.sleep(25)
                self.assertGreaterEqual(len(sent), 20)
                self.assertLess(max(y-x for x,y in zip(sent,sent[1:])), 4)
                self.assertIsNotNone(monitor.proof())
            finally:
                release.set(); ready.clear(); monitor.stop(); toast.stop(); poller.stop()

    def test_no_fresh_proof_fail_closed_and_recovery(self):
        ready = threading.Event(); ready.set()
        release = threading.Event()
        block = threading.Event()
        def query():
            if block.is_set():
                release.wait(3)
            return True
        monitor = IconMonitor(query, lambda: None, ready.is_set,
                              period=.05, max_probe=.15, max_age=.3)
        monitor.start()
        try:
            self.assertTrue(until(lambda: monitor.proof() is not None))
            block.set()
            self.assertTrue(until(lambda: monitor.proof() is None))
            poller = a.AgentPoller(ready); poller.icon_proof = monitor.proof
            self.addCleanup(poller.stop)
            with patch.object(a, "send_command") as send:
                self.assertEqual(poller._attempt(False), (None,"tray_not_ready"))
                send.assert_not_called()
            w = TrayWatchdog()
            self.assertEqual(w.decide(7, None, "running"), "recover")
            self.assertEqual(w.decide(14, None, "running"), "stop")
            block.clear(); release.set()
            self.assertTrue(until(lambda: monitor.proof() is not None))
            # A new timely proof, not an expired positive result, enables recovery.
            self.assertTrue(w.fresh(15))
        finally:
            release.set(); ready.clear(); monitor.stop()

    def test_ipc_proof_expiry_and_winerror_232(self):
        conn = MagicMock()
        conn.__enter__.return_value = conn
        conn.poll.return_value = True
        conn.recv_bytes.return_value = b'{"ok":true}'
        with patch.object(a, "is_session_locked", return_value=False), patch.object(a, "get_idle_seconds", return_value=0), patch.object(a, "connect_pipe", return_value=conn):
            proof = time.monotonic() - .2
            self.assertEqual(a.send_command("get_status", icon_ready=True, icon_proof=lambda: proof)[0], {"ok":True})
            data=json.loads(conn.send_bytes.call_args.args[0])
            self.assertEqual(data["icon_verified_at"], proof)
            self.assertGreater(data["sampled_at"], proof)
            conn.send_bytes.reset_mock()
            self.assertEqual(a.send_command("get_status", icon_ready=True, icon_proof=MagicMock(side_effect=[proof,None])), (None,"tray_not_ready"))
            conn.send_bytes.assert_not_called()
            error = OSError("pipe closing"); error.winerror=232
            conn.send_bytes.side_effect=error
            self.assertEqual(a.send_command("get_status", icon_ready=True, icon_proof=lambda: time.monotonic()),(None,"connection_lost"))
        with patch.object(a, "connect_pipe", side_effect=error), patch.object(a, "is_session_locked",return_value=True):
            self.assertEqual(a.send_command("get_status",icon_ready=True),(None,"connection_lost"))

    def test_ipc_timeout_replacement_and_late_response(self):
        ready=threading.Event(); ready.set()
        poller=a.AgentPoller(ready); poller.icon_proof=lambda:time.monotonic()
        release=threading.Event()
        def stalled(*args,**kw):
            release.wait(3)
            return {"ok":True,"data":{"lock_requested":True}},None
        try:
            with patch.object(a,"TIMEOUT_SEC",.15),patch.object(a,"send_command",side_effect=stalled):
                self.assertEqual(poller._attempt(False),(None,"timeout"))
            with patch.object(a,"send_command",return_value=({"ok":True},None)):
                self.assertEqual(poller._attempt(False),({"ok":True},None))
        finally:
            release.set(); poller.stop()

    def test_service_shell_proof_caps_readiness_without_changing_sample_order(self):
        from agent.ogk_agent.service import console as c
        sample = {"icon_ready":True,"idle_seconds":0,"is_locked":False}
        now=time.monotonic()
        with patch.object(c,"tray_activity",None):
            self.assertTrue(c.update_tray_activity(sample,sampled_at=now,icon_verified_at=now-.2))
            self.assertEqual(c.tray_activity["received_at"],now-.2)
            self.assertEqual(c.tray_activity["sampled_at"],now)
            self.assertFalse(c.update_tray_activity(sample,sampled_at=now-.01,icon_verified_at=now-.2))
            self.assertFalse(c.update_tray_activity(sample,sampled_at=now,icon_verified_at=now-10))
            self.assertFalse(c.update_tray_activity(sample,sampled_at=now,icon_verified_at=True))

    def test_rejected_startup_report_not_used_for_lock(self):
        ready=threading.Event(); ready.set()
        poller=a.AgentPoller(ready); poller.icon_proof=lambda:time.monotonic()
        rejected={"ok":True,"data":{"activity_accepted":False,"lock_requested":True}}
        good={"ok":True,"data":{"activity_accepted":True,"lock_requested":False}}
        with patch.object(a,"send_command",side_effect=[(rejected,None)]+[(good,None)]*10), patch.object(a,"handle_lock_request") as lock:
            poller.start()
            try:
                self.assertTrue(until(lambda: poller.latest()[0] == good))
                lock.assert_not_called()
            finally:
                poller.stop()

    def test_late_positive_cannot_resurrect_icon(self):
        release=threading.Event()
        entered=threading.Event()
        count=[0]
        def query():
            count[0]+=1
            if count[0]==1:
                entered.set(); release.wait(2); return True
            return False
        mon=IconMonitor(query,lambda:None,lambda:True,period=.05,max_probe=.1,max_age=.25)
        mon.start()
        try:
            self.assertTrue(entered.wait(1))
            time.sleep(.2)
            release.set();time.sleep(.15)
            self.assertIsNone(mon.proof())
        finally:
            release.set();mon.stop()
