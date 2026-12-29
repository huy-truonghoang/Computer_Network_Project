"""Targeted Urgent Final Demo Fix tests: DNS companion/TTL/DDR and AppControl unreadable-hash/session/outcome."""
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import dns.message
import dns.rcode
import dns.rdatatype
import dns.rrset

from agent.ogk_agent.app_control.controller import AppController
from agent.ogk_agent.dns.domain_rules import decide_domain, expand_blacklist_companions
from agent.ogk_agent.dns.proxy import MAX_UPSTREAM_TTL, resolve_query
from agent.ogk_agent.dns.runtime import DnsRuntime, DnsSettings
from agent.ogk_agent.service import console


class UrgentDemoFixTests(unittest.TestCase):
    def test_bug01_companion_domains_ttl_cap_and_ddr_canary(self):
        bl = {"youtube.com": {"domain": "youtube.com", "rule_id": "bl-yt", "set_by": "parent:1"}}
        wl = {}
        # Dedicated YouTube companion domains are blocked when youtube.com is blacklisted.
        for host in ("youtube.com", "www.youtube.com", "youtu.be", "googlevideo.com", "rr1.googlevideo.com", "i.ytimg.com", "youtubei.googleapis.com"):
            action, _ = decide_domain(host, {}, wl, bl, whitelist_first=True)
            self.assertEqual(action, "block", f"Expected block for {host}")
        # Shared Google & education domains must remain allowed.
        for safe_host in ("google.com", "www.googleapis.com", "hcmus.edu.vn"):
            action, _ = decide_domain(safe_host, {}, wl, bl, whitelist_first=True)
            self.assertEqual(action, "allow", f"Unexpected block for {safe_host}")
        # Whitelisting youtube.com unblocks companions too.
        wl_yt = {"youtube.com": {"domain": "youtube.com", "rule_id": "wl-yt", "set_by": "parent:1"}}
        self.assertEqual(expand_blacklist_companions(bl, wl_yt).get("googlevideo.com"), None)
        self.assertEqual(decide_domain("www.youtube.com", {}, wl_yt, bl, whitelist_first=True)[0], "allow")

        # Windows 11 DDR canary returns fast NXDOMAIN.
        ddr_q = dns.message.make_query("_dns.resolver.arpa", dns.rdatatype.SVCB)
        ddr_r = resolve_query(ddr_q, lambda _: ("allow", "ok"), ("8.8.8.8", 53))
        self.assertEqual(ddr_r.rcode(), dns.rcode.NXDOMAIN)

        # Allowed upstream answer TTL is clamped to <= MAX_UPSTREAM_TTL.
        fake_upstream = dns.message.make_response(dns.message.make_query("example.com", dns.rdatatype.A))
        fake_upstream.answer.append(dns.rrset.from_text("example.com.", 3600, "IN", "A", "93.184.216.34"))
        with patch("agent.ogk_agent.dns.proxy.forward_udp", return_value=fake_upstream):
            ans = resolve_query(dns.message.make_query("example.com", dns.rdatatype.A), lambda _: ("allow", "ok"), ("8.8.8.8", 53))
        self.assertEqual(ans.answer[0].ttl, MAX_UPSTREAM_TTL)

        # DnsRuntime attributes companion block cleanly to youtube.com.
        rt = DnsRuntime(DnsSettings(enabled=False))
        rt.set_policy({"whitelist": [], "blacklist": [{"domain": "youtube.com", "rule_id": "bl-yt", "set_by": "parent:1"}], "safesearch": True}, version=1)
        act, _ = rt._decide("rr3---sn-test.googlevideo.com")
        self.assertEqual(act, "block")
        self.assertEqual(rt.status()["last_event"]["subject"], "youtube.com")

    def test_bug02_unreadable_digest_does_not_abort_name_rule_and_no_fake_banner(self):
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "mspaint.exe"
            exe.write_bytes(b"MZ-fake-paint")
            proc = Mock()
            proc.pid = 55555
            proc.name.return_value = "mspaint.exe"
            proc.exe.return_value = str(exe)
            proc.create_time.return_value = 123.0
            proc.username.return_value = "LAB\\Child"
            proc.is_running.return_value = True

            terminate = Mock(return_value="terminated")
            ctl = AppController(target_user="LAB\\Child", target_session=1, terminate=terminate)
            ctl._protected_roots = (Path(r"C:\Windows").resolve(),)
            # Active SHA-256 rule (Mines) + name rule (mspaint.exe)
            ctl.set_rules([
                {"rule_id": "r-mines", "sha256": "a" * 64, "process_name": None, "action": "block", "set_by": "parent:1"},
                {"rule_id": "r-paint", "sha256": None, "process_name": "mspaint.exe", "action": "block", "set_by": "parent:1"},
            ])
            # Even if hashing raises OSError (e.g. packaged WindowsApps ACL), name rule must still execute!
            with patch.object(ctl._cache, "digest", side_effect=PermissionError("locked")), \
                 patch("win32ts.ProcessIdToSessionId", return_value=1):
                ctl.scan_once([proc])
            terminate.assert_called_once()
            self.assertEqual(ctl.status()["last_event"]["outcome"], "terminated")

            # bind_session updates both _budget_session and _target_session
            ctl.bind_session(2)
            self.assertEqual(ctl._budget_session, 2)
            self.assertEqual(ctl._target_session, 2)

            # build_status_data suppresses failed termination from Tray last_block
            ctl_fail = AppController(target_user="LAB\\Child", terminate=Mock(return_value="access_denied"))
            ctl_fail._protected_roots = (Path(r"C:\Windows").resolve(),)
            ctl_fail.set_rules([{"rule_id": "r-paint", "sha256": None, "process_name": "mspaint.exe", "action": "block", "set_by": "parent:1"}])
            ctl_fail.scan_once([proc])
            self.assertEqual(ctl_fail.status()["last_event"]["outcome"], "access_denied")
            with tempfile.TemporaryDirectory() as st_dir:
                console.initialize_state(Path(st_dir))
                with patch.object(console, "app_controller", ctl_fail):
                    st = console.build_status_data()
            self.assertIsNone(st["last_block"])

    def test_bug02_systemroot_inbox_paint_allowed_but_kernel32_protected(self):
        sys_root = Path(r"C:\Windows").resolve()
        ctl = AppController()
        ctl._protected_roots = (sys_root, ctl._ogk_root)
        self.assertFalse(ctl._is_protected_root_exe(sys_root / "System32" / "mspaint.exe", "mspaint.exe"))
        self.assertTrue(ctl._is_protected_root_exe(sys_root / "System32" / "kernel32.dll", "kernel32.dll"))
        self.assertTrue(ctl._is_protected_root_exe(sys_root / "System32" / "svchost.exe", "svchost.exe"))
        self.assertTrue(ctl._is_protected_root_exe(sys_root / "System32" / "cmd.exe", "mspaint.exe"))


if __name__ == "__main__":
    unittest.main()
