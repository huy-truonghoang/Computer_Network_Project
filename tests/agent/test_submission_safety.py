"""Deadline regression: NT6 DNS and F5.09 watchdog logic, no Windows side effects."""
import unittest

from agent.ogk_agent.dns.domain_rules import (
    DATASET_PATH, load_rules, decide_domain, index_domain_list, is_nt6_exempt,
)
from agent.ogk_agent.dns.runtime import DnsRuntime, DnsSettings
from agent.ogk_agent.time_tracking.tray_readiness import TrayWatchdog, can_use_tray_report

ESSENTIAL = (
    "hcmus.edu.vn", "tongdai111.vn", "canhsatpccc.gov.vn",
    "115.soytequangninh.gov.vn", "www.tongdai111.vn",
)
NON_ESSENTIAL = ("tongdai111.vn.example", "nottongdai111.vn", "edu.vn.example", "youtube.com")


class SubmissionSafetyTests(unittest.TestCase):
    def test_nt6_overrides_blacklist(self):
        dataset = load_rules(DATASET_PATH)
        for name in ESSENTIAL:
            with self.subTest(name=name):
                deny = index_domain_list([name])
                for priority in (True, False):
                    self.assertEqual(decide_domain(name, dataset, {}, deny,
                                                   whitelist_first=priority)[0], "allow")

    def test_nt6_no_lookalike_exception(self):
        dataset = load_rules(DATASET_PATH)
        for name in NON_ESSENTIAL:
            with self.subTest(name=name):
                self.assertFalse(is_nt6_exempt(name, dataset))
                self.assertEqual(decide_domain(name, dataset, {}, index_domain_list([name]),
                                               whitelist_first=True)[0], "block")

    def test_nt6_policy_restriction(self):
        # No listening socket, no DNS adapter changes, no real network queries.
        runtime = DnsRuntime(DnsSettings(), recovery_hostname="server.example")
        runtime.set_policy({}, 1, restriction="policy_expired")
        for name in ESSENTIAL + ("server.example",):
            with self.subTest(name=name):
                self.assertEqual(runtime._decide(name)[0], "allow")
        for name in NON_ESSENTIAL:
            with self.subTest(name=name):
                self.assertEqual(runtime._decide(name)[0], "block")

    def test_missing_icon_requests_immediate_stop(self):
        watchdog = TrayWatchdog()
        self.assertEqual(watchdog.decide(0, {"icon_ready": False}), "stop")
        self.assertFalse(can_use_tray_report(False, 0, 3.0))

    def test_tray_exited_and_stale_stop(self):
        for peer, attempts in (("exited", 1), ("running", 2), ("unknown", 2)):
            with self.subTest(peer=peer):
                watchdog = TrayWatchdog()
                self.assertEqual(watchdog.decide(100, None, peer), "recover")
                self.assertEqual(watchdog.decide(100 + attempts * watchdog.window - 0.01,
                                                  None, peer), "recover")
                self.assertEqual(watchdog.decide(100 + attempts * watchdog.window + 0.01,
                                                  None, peer), "stop")

    def test_tray_recovery_resets_deadline(self):
        watchdog = TrayWatchdog()
        self.assertEqual(watchdog.decide(100, None), "recover")
        self.assertTrue(watchdog.fresh(102))
        self.assertIsNone(watchdog.recovering_since)
        self.assertEqual(watchdog.decide(108, None), "recover")
        self.assertEqual(watchdog.decide(109, None), "recover")
        self.assertFalse(can_use_tray_report(True, 3.01, 3.0))
        self.assertTrue(can_use_tray_report(True, 2.99, 3.0))


if __name__ == "__main__":
    unittest.main()
