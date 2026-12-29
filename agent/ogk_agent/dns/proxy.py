"""Apply T07 DNS rules and start the loopback DNS proxy."""

import argparse
from collections.abc import Callable
from ipaddress import ip_address
import logging
from pathlib import Path

import dns.message
import dns.name
import dns.rcode
import dns.rdatatype
import dns.rrset

from .domain_rules import DATASET_PATH, decide_domain, index_domain_list, load_rules, normalize_domain
from .safesearch import make_cname_reply
from .transport import QueryHandler, forward_udp, make_reply, serve_dns

SAFE_SEARCH_TARGETS = {
    "google.com": "forcesafesearch.google.com.",
    "www.google.com": "forcesafesearch.google.com.",
    "google.com.vn": "forcesafesearch.google.com.",
    "www.google.com.vn": "forcesafesearch.google.com.",
    "bing.com": "strict.bing.com.",
    "www.bing.com": "strict.bing.com.",
    "duckduckgo.com": "safe.duckduckgo.com.",
    "www.duckduckgo.com": "safe.duckduckgo.com.",
    "www.youtube.com": "restrictmoderate.youtube.com.",
    "m.youtube.com": "restrictmoderate.youtube.com.",
    "youtubei.googleapis.com": "restrictmoderate.youtube.com.",
    "youtube.googleapis.com": "restrictmoderate.youtube.com.",
    "www.youtube-nocookie.com": "restrictmoderate.youtube.com.",
}
DOH_CANARY_DOMAINS = {
    "use-application-dns.net",
    "_dns.resolver.arpa",
    "mask.icloud.com",
    "mask-h2.icloud.com",
}
MAX_UPSTREAM_TTL = 10
SAFE_SEARCH_TYPES = {
    dns.rdatatype.A, dns.rdatatype.AAAA, dns.rdatatype.CNAME, dns.rdatatype.HTTPS, dns.rdatatype.SVCB,
}
_BLOCKED_SOA = dns.rrset.from_text(
    ".", 5, "IN", "SOA",
    "blocked.openguard.internal. hostmaster.openguard.internal. 1 30 30 30 5",
)
logger = logging.getLogger(__name__)


def _cap_reply_ttl(reply: dns.message.Message, max_ttl: int = MAX_UPSTREAM_TTL) -> dns.message.Message:
    """Keep allowed answers short-lived so block/unblock policy flips take effect promptly."""
    for section in (reply.answer, reply.authority, reply.additional):
        for rrset in section:
            if rrset.rdtype != dns.rdatatype.OPT and rrset.ttl > max_ttl:
                rrset.ttl = max_ttl
    return reply


def make_blocked_reply(query: dns.message.Message) -> dns.message.Message:
    """Fast NXDOMAIN with short-TTL SOA so Windows Dnscache fails fast without BAD_CONFIG."""
    reply = make_reply(query, dns.rcode.NXDOMAIN)
    reply.authority.append(_BLOCKED_SOA)
    return reply


def resolve_query(
    query: dns.message.Message,
    decide: Callable[[str], tuple[str, str]],
    upstream: tuple[str, int],
    *,
    safesearch: bool = True,
) -> dns.message.Message:
    question = query.question[0]
    name = question.name.to_text()
    normalized = normalize_domain(name)
    if normalized in DOH_CANARY_DOMAINS:
        # Browser/OS DoH & DDR canary: fast NXDOMAIN signals fallback to local OS DNS proxy.
        return make_blocked_reply(query)
    action, reason = decide(name)

    if action == "block":
        return make_blocked_reply(query)

    if safesearch:
        target = SAFE_SEARCH_TARGETS.get(normalized)
        if target is not None and question.rdtype in SAFE_SEARCH_TYPES:
            return _cap_reply_ttl(make_cname_reply(query, target, upstream))
    return _cap_reply_ttl(forward_udp(query, upstream))


def build_query_handler(
    upstream: tuple[str, int],
    dataset_path: Path,
    whitelist_names: list[str],
    blacklist_names: list[str],
    *,
    whitelist_first: bool,
) -> QueryHandler:
    dataset = load_rules(dataset_path)
    whitelist = index_domain_list(whitelist_names)
    blacklist = index_domain_list(blacklist_names)

    def decide(name: str) -> tuple[str, str]:
        return decide_domain(name, dataset, whitelist, blacklist, whitelist_first=whitelist_first)

    def handle_query(query: dns.message.Message) -> dns.message.Message:
        return resolve_query(query, decide, upstream)

    return handle_query


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", required=True, help="IP address of the upstream DNS resolver")
    parser.add_argument("--priority", choices=("whitelist", "blacklist"), required=True)
    parser.add_argument("--whitelist", action="append", default=[], metavar="HOSTNAME")
    parser.add_argument("--blacklist", action="append", default=[], metavar="HOSTNAME")
    parser.add_argument("--dataset", type=Path, default=DATASET_PATH)
    parser.add_argument("--port", type=int, default=53)
    parser.add_argument("--ipv4-only", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")

    try:
        address = ip_address(args.upstream)
        address = getattr(address, "ipv4_mapped", None) or address
        if address.is_loopback or address.is_unspecified or address.is_multicast:
            raise ValueError("Use an upstream IP outside the loopback listener")
        handle_query = build_query_handler(
            (str(address), 53), args.dataset, args.whitelist, args.blacklist,
            whitelist_first=args.priority == "whitelist",
        )
    except (OSError, ValueError) as error:
        parser.error(str(error))

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        serve_dns(args.port, handle_query, ipv6=not args.ipv4_only)
    except KeyboardInterrupt:
        pass
    except OSError as error:
        parser.exit(1, f"DNS listener failed: {error}\n")


if __name__ == "__main__":
    main()
