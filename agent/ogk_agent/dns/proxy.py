"""Apply T07 DNS rules and start the loopback DNS proxy."""

import argparse
from collections.abc import Callable
from ipaddress import ip_address
import logging
from pathlib import Path

import dns.message
import dns.rcode
import dns.rdatatype

from .domain_rules import DATASET_PATH, decide_domain, index_domain_list, load_rules, normalize_domain
from .safesearch import make_cname_reply
from .transport import QueryHandler, forward_udp, make_reply, serve_dns

SAFE_SEARCH_TARGETS = {
    "www.google.com": "forcesafesearch.google.com.",
    "www.google.com.vn": "forcesafesearch.google.com.",
}
SAFE_SEARCH_TYPES = {
    dns.rdatatype.A, dns.rdatatype.AAAA, dns.rdatatype.CNAME, dns.rdatatype.HTTPS, dns.rdatatype.SVCB,
}
logger = logging.getLogger(__name__)


def resolve_query(
    query: dns.message.Message,
    decide: Callable[[str], tuple[str, str]],
    upstream: tuple[str, int],
) -> dns.message.Message:
    question = query.question[0]
    name = question.name.to_text()
    action, reason = decide(name)

    if action == "block":
        logger.info("DNS blocked: %s", reason)
        return make_reply(query, dns.rcode.REFUSED)

    target = SAFE_SEARCH_TARGETS.get(normalize_domain(name))
    if target is not None and question.rdtype in SAFE_SEARCH_TYPES:
        return make_cname_reply(query, target, upstream)
    return forward_udp(query, upstream)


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
