"""RC1 regression suite for DNS stability, dataset benchmark, SafeSearch, and event dedup."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import dns.message
import dns.query
import dns.rcode
import dns.rdatatype
import dns.rrset

from agent.ogk_agent.dns.domain_rules import DATASET_PATH, decide_domain, index_domain_list, load_rules
from agent.ogk_agent.dns.proxy import DOH_CANARY_DOMAINS, SAFE_SEARCH_TARGETS, resolve_query
from agent.ogk_agent.dns.runtime import DnsRuntime, DnsSettings
from agent.ogk_agent.dns.safesearch import make_cname_reply
from agent.ogk_agent.dns.transport import DnsServerGroup, handle_wire, make_reply
from agent.ogk_agent.storage.event_queue import EventQueue
from contracts.dns_rules import parse_dns_rules


class Rc1DnsAndSafeSearchTests(unittest.TestCase):
    def test_dataset_categories_count_and_benchmark_accuracy(self):
        rules = load_rules(DATASET_PATH)
        self.assertGreaterEqual(len(rules), 200)
        categories = {entry["category"] for entry in rules.values()}
        self.assertEqual(
            categories,
            {"giao_duc", "giai_tri", "mang_xa_hoi", "tro_choi", "khong_phu_hop", "chua_phan_loai"},
        )

        bench_path = DATASET_PATH.parents[1] / "test_domains" / "test_domains_w2.json"
        bench = json.loads(bench_path.read_text(encoding="utf-8"))
        lab_blacklist = index_domain_list(bench.get("block_benchmark_extra_blacklist", []))
        block_list = bench["block_benchmark"]
        self.assertEqual(len(block_list), 50)
        blocked_hits = sum(
            1 for d in block_list if decide_domain(d, rules, {}, lab_blacklist, whitelist_first=True)[0] == "block"
        )
        self.assertGreaterEqual(blocked_hits, 48, f"Expected >=48/50 blocked, got {blocked_hits}/50")

        edu_cases = [c for c in bench["cases"] if c.get("is_fp_benchmark")]
        self.assertEqual(len(edu_cases), 20)
        false_positives = [
            c["domain"] for c in edu_cases if decide_domain(c["domain"], rules, {}, lab_blacklist, whitelist_first=True)[0] == "block"
        ]
        self.assertEqual(false_positives, [], f"Education false positives: {false_positives}")

    def test_fast_nxdomain_soa_and_doh_canary(self):
        query = dns.message.make_query("sub.blocked.example", "A")
        reply = resolve_query(query, lambda _n: ("block", "Blacklist: blocked.example"), ("1.1.1.1", 53))
        self.assertEqual(reply.rcode(), dns.rcode.NXDOMAIN)
        self.assertTrue(any(rr.rdtype == dns.rdatatype.SOA for rr in reply.authority))

        for canary in DOH_CANARY_DOMAINS:
            decisions = []
            c_reply = resolve_query(
                dns.message.make_query(canary, "A"),
                lambda n: (decisions.append(n) or ("allow", "ok")),
                ("1.1.1.1", 53),
            )
            self.assertEqual(c_reply.rcode(), dns.rcode.NXDOMAIN)
            self.assertEqual(decisions, [])

    def test_concurrent_udp_queries_do_not_block_behind_slow_upstream(self):
        slow_entered = threading.Event()

        def handler(query: dns.message.Message) -> dns.message.Message:
            name = query.question[0].name.to_text().rstrip(".")
            if name == "slow.example":
                slow_entered.set()
                time.sleep(0.6)
                return make_reply(query, dns.rcode.NOERROR)
            return resolve_query(query, lambda _n: ("block", "Blacklist"), ("1.1.1.1", 53))

        group = DnsServerGroup(0, handler, ipv6=False)
        group.start()
        self.addCleanup(group.close)

        def ask(host: str):
            t0 = time.monotonic()
            resp = dns.query.udp(dns.message.make_query(host, "A"), "127.0.0.1", port=group.port, timeout=2.0)
            return resp.rcode(), time.monotonic() - t0

        with ThreadPoolExecutor(max_workers=2) as pool:
            slow_fut = pool.submit(ask, "slow.example")
            self.assertTrue(slow_entered.wait(1.0))
            fast_rcode, fast_elapsed = ask("blocked.example")
            slow_rcode, _ = slow_fut.result(timeout=3.0)

        self.assertEqual(fast_rcode, dns.rcode.NXDOMAIN)
        self.assertEqual(slow_rcode, dns.rcode.NOERROR)
        self.assertLess(fast_elapsed, 0.35, f"Blocked query waited behind slow upstream: {fast_elapsed:.3f}s")

    def test_safesearch_all_engines_on_off_and_https_nodata(self):
        expected = {
            "www.google.com": "forcesafesearch.google.com.",
            "www.google.com.vn": "forcesafesearch.google.com.",
            "www.bing.com": "strict.bing.com.",
            "duckduckgo.com": "safe.duckduckgo.com.",
            "www.youtube.com": "restrictmoderate.youtube.com.",
        }
        for host, target in expected.items():
            self.assertEqual(SAFE_SEARCH_TARGETS.get(host), target)
            # CNAME
            c_reply = resolve_query(dns.message.make_query(host, "CNAME"), lambda _n: ("allow", "ok"), ("1.1.1.1", 53))
            self.assertEqual(c_reply.answer[0][0].to_text(), target)
            # HTTPS/SVCB returns NODATA (NOERROR, empty answer)
            h_reply = resolve_query(dns.message.make_query(host, "HTTPS"), lambda _n: ("allow", "ok"), ("1.1.1.1", 53))
            self.assertEqual(h_reply.rcode(), dns.rcode.NOERROR)
            self.assertEqual(h_reply.answer, [])
            # A / AAAA rewrite via upstream target lookup
            for qtype, addr in (("A", "216.239.38.120"), ("AAAA", "2001:4860:4802:32::78")):
                fake_upstream = make_reply(dns.message.make_query(target, qtype), dns.rcode.NOERROR)
                fake_upstream.answer.append(dns.rrset.from_text(target, 300, "IN", qtype, addr))
                with patch("agent.ogk_agent.dns.safesearch.forward_udp", return_value=fake_upstream):
                    reply = make_cname_reply(dns.message.make_query(host, qtype), target, ("1.1.1.1", 53))
                self.assertEqual(reply.rcode(), dns.rcode.NOERROR)
                self.assertEqual(reply.answer[0][0].to_text(), target)
                self.assertEqual(reply.answer[1][0].to_text(), addr)
                self.assertLessEqual(reply.answer[0].ttl, 60)

        # SafeSearch OFF forwards directly without CNAME rewrite
        with patch("agent.ogk_agent.dns.proxy.forward_udp", return_value=make_reply(dns.message.make_query("www.google.com", "A"), dns.rcode.NOERROR)) as fwd:
            reply = resolve_query(
                dns.message.make_query("www.google.com", "A"),
                lambda _n: ("allow", "ok"),
                ("1.1.1.1", 53),
                safesearch=False,
            )
            fwd.assert_called_once()
            self.assertEqual(reply.answer, [])

    def test_dns_rules_safesearch_contract_and_cache_flush_on_managed_change(self):
        parsed = parse_dns_rules({"whitelist": [], "blacklist": [], "safesearch": False})
        self.assertFalse(parsed["safesearch"])
        self.assertTrue(parse_dns_rules({"whitelist": [], "blacklist": []})["safesearch"])
        with self.assertRaises(ValueError):
            parse_dns_rules({"whitelist": [], "blacklist": [], "safesearch": "yes"})

        runtime = DnsRuntime(DnsSettings(enabled=True, upstream="1.1.1.1", port=0, ipv6=False))
        runtime._state = "listening"
        runtime._lease = object()  # type: ignore[assignment]
        with patch("agent.ogk_agent.dns.runtime._flush_windows_dns_cache") as flusher:
            runtime.set_policy({"whitelist": [], "blacklist": [{"domain": "blocked.example", "rule_id": "r1", "set_by": "parent:1"}], "safesearch": True}, 1)
            flusher.assert_called_once()
            runtime.set_policy({"whitelist": [], "blacklist": [{"domain": "blocked.example", "rule_id": "r1", "set_by": "parent:1"}], "safesearch": True}, 1)
            flusher.assert_called_once()  # No duplicate flush when unchanged
            runtime.set_policy({"whitelist": [], "blacklist": [], "safesearch": False}, 2)
            self.assertEqual(flusher.call_count, 2)

        # Friendly Vietnamese block reason
        runtime.set_policy({"whitelist": [], "blacklist": [{"domain": "python.org", "rule_id": "b-py", "set_by": "parent:1"}]}, 3)
        action, _ = runtime._decide("www.python.org")
        self.assertEqual(action, "block")
        ev = runtime.status()["last_event"]
        assert ev is not None
        self.assertEqual(ev["blocked_reason"], "dns_blacklist")
        self.assertIn("danh sách chặn", ev["reason"])

    def test_dns_dedup_fast_path_and_restart_persistence(self):
        with tempfile.TemporaryDirectory(prefix="ogk-dns-dedup-") as folder:
            db_path = Path(folder) / "agent.db"
            q1 = EventQueue(db_path, 1, 2)
            self.assertTrue(q1.record_dns("example.com", blocked=True, policy_id="p1"))
            # Fast-path hit skips SQLite entirely
            with patch("agent.ogk_agent.storage.event_queue.sqlite3.connect") as conn:
                self.assertFalse(q1.record_dns("example.com", blocked=True, policy_id="p1"))
                conn.assert_not_called()
            # Restarting EventQueue clears RAM cache, but SQLite limiter still prevents duplicates
            q2 = EventQueue(db_path, 1, 2)
            self.assertFalse(q2.record_dns("example.com", blocked=True, policy_id="p1"))
            self.assertEqual([r.event["type"] for r in q2.read_pending()], ["domain_query", "blocked_domain"])


if __name__ == "__main__":
    unittest.main()
