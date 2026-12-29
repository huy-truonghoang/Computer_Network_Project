"""Isolated DNS wire tests and independent elapsed-time measurement. No adapter changes."""
import argparse
from datetime import datetime
import json
import logging
from pathlib import Path
import sys
import tempfile
import threading
import time

import dns.message
import dns.query
import dns.rcode
import dns.rrset

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent.ogk_agent.dns.domain_rules import DATASET_PATH, load_rules  # noqa: E402
from agent.ogk_agent.dns.proxy import resolve_query  # noqa: E402
from agent.ogk_agent.dns.runtime import DnsRuntime, DnsSettings  # noqa: E402
from agent.ogk_agent.dns.transport import DnsServerGroup  # noqa: E402


def upstream_answer(query):
    reply = dns.message.make_response(query)
    reply.answer.append(dns.rrset.from_text(query.question[0].name, 60, "IN", "A", "192.0.2.1"))
    return reply


def dns_lab():
    manifest = json.loads((ROOT / "data/test_domains/test_domains_w2.json").read_text("utf8"))
    cases = manifest["cases"]
    edu = [row["domain"] for row in cases if row["is_fp_benchmark"]]
    block = manifest["block_benchmark"]
    extra_blacklist = manifest.get("block_benchmark_extra_blacklist", [])
    if len(set(block)) != 50 or len(set(edu)) != 20 or len(edu) != 20 or len(block) != 50:
        raise ValueError("Recheck the benchmark manifest before measuring a changed dataset")
    runtime = DnsRuntime(DnsSettings())
    if extra_blacklist:
        # Lab-only fixture blacklist for the 27 neutral example domains removed from production dataset.
        runtime.set_policy(
            {
                "whitelist": [],
                "blacklist": [
                    {"domain": d, "rule_id": f"lab-bench-{i}", "set_by": "lab"}
                    for i, d in enumerate(extra_blacklist)
                ],
                "safesearch": True,
            },
            1,
        )
    upstream = DnsServerGroup(0, upstream_answer, ipv6=False)
    lab = DnsServerGroup(0, lambda q: resolve_query(q, runtime._decide, ("127.0.0.1", upstream.port)), ipv6=False)
    passed = True
    try:
        upstream.start()
        lab.start()
        for send in (dns.query.udp, dns.query.tcp):
            def check(host, expected, kind="A"):
                packet = dns.message.make_query(host, kind)
                try:
                    answer = send(packet, "127.0.0.1", port=lab.port, timeout=3)
                    actual = dns.rcode.to_text(answer.rcode())
                    if actual == "NOERROR":
                        actual = str(answer.answer[0][0]) if answer.answer else "EMPTY"
                except (OSError, dns.exception.DNSException) as exc:
                    actual = type(exc).__name__
                print(send.__name__, host, "expected", expected, "actual", actual,
                      "PASS" if actual == expected else "FAIL")
                return actual == expected

            assert len(cases)==60 and len({row["domain"] for row in cases})==60
            outcomes = [check(row["domain"], "NXDOMAIN" if row["expected_action"] in ("block","block_doh")
                              else "192.0.2.1") for row in cases]
            print(send.__name__, f"public={sum(outcomes[:50])}/50 neutral={sum(outcomes[50:])}/10")
            passed &= all(outcomes)
            hits = sum(check(name, "NXDOMAIN") for name in block)
            allowed = sum(check(name, "192.0.2.1") for name in edu)
            extra = [check("a." + block[0], "NXDOMAIN"), check("not" + block[0], "192.0.2.1"),
                     check("www.google.com", "forcesafesearch.google.com.", "CNAME")]
            print(send.__name__, f"block={hits}/50 edu_allowed={allowed}/20 boundary_safesearch={sum(extra)}/3")
            passed &= hits >= 48 and allowed == 20 and all(extra)
    finally:
        lab.close()
        upstream.close()
    return passed


def measure(seconds, tray_loss=False):
    from agent.ogk_agent.service import console
    from agent.ogk_agent.policy.demo_policy import get_demo_policy
    from agent.ogk_agent.storage.counter_store import CounterStore
    from agent.ogk_agent.service.workstation import configure_locking
    from agent.ogk_agent.time_tracking.idle import get_idle_seconds
    from agent.ogk_agent.time_tracking.session import is_session_locked

    configure_locking(False)
    console.USE_TRAY_ACTIVITY = tray_loss
    console.stop_event = threading.Event()
    # Never wake a real Agent Pipe during a standalone counter lab.
    console.PIPE_NAME = r"\\.\pipe\ogk-t13-" + str(time.time_ns())
    with tempfile.TemporaryDirectory() as tmp:
        policy = get_demo_policy()
        policy["content"].update(weekday_seconds=86400, weekend_seconds=86400)
        CounterStore(Path(tmp) / "agent.db").save_policy(policy)
        console.initialize_state(Path(tmp))
        if tray_loss:
            console.update_tray_activity({"idle_seconds": 0, "is_locked": False, "icon_ready": True})
        if not tray_loss:
            # Abort before starting if Windows denies the observation API.
            is_session_locked()
            get_idle_seconds()
        worker = threading.Thread(target=console.run_counter, daemon=True)
        start = time.perf_counter()
        worker.start()
        try:
            if tray_loss:
                stopped = console.stop_event.wait(10)
                elapsed = time.perf_counter() - start
                print(f"Tray fixture lost, expected stop (6,9]s actual={elapsed:.3f}s stopped={stopped}")
                return stopped and 6 < elapsed <= 9
            reference = previous = 0.0
            report_at = 60
            day = datetime.now().date()
            while previous < seconds:
                time.sleep(min(.25, seconds - previous))
                elapsed = time.perf_counter() - start
                if not worker.is_alive() or datetime.now().date() != day or elapsed - previous > 3:
                    raise RuntimeError("Invalid measurement: worker stopped, midnight or suspended sampler")
                if get_idle_seconds() < 300 and not is_session_locked():
                    reference += elapsed - previous
                previous = elapsed
                if elapsed >= report_at:
                    print(f"elapsed={elapsed:.3f} reference={reference:.3f} used={console.counter.used_seconds:.3f}",
                          flush=True)
                    report_at += 60
        finally:
            console.stop_event.set()
            worker.join(5)
        error = console.counter.used_seconds - reference
        print(f"elapsed={previous:.3f} active={reference:.3f} used={console.counter.used_seconds:.3f} "
              f"error={error:+.3f}s")
        if seconds != 3600:
            print("SMOKE ONLY - no hourly verdict")
            return abs(error) <= 3
        if reference < 60:
            raise RuntimeError("Insufficient active time for a useful run")
        return not worker.is_alive() and abs(error) <= 30


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["dns", "tray-loss", "quota"])
    parser.add_argument("--seconds", type=int, default=3600)
    args = parser.parse_args()
    logging.getLogger().setLevel(logging.WARNING)
    print(datetime.now().isoformat(), args.mode, flush=True)
    ok = dns_lab() if args.mode == "dns" else measure(args.seconds, args.mode == "tray-loss")
    print("PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)
