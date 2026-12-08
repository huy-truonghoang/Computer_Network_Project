"""Run a DNS proxy, an upstream fixture, or a query client on loopback."""

import argparse
import logging

import dns.message
import dns.query
import dns.rcode
import dns.rdataclass
import dns.rdatatype
import dns.rrset

from .domain_rules import DATASET_PATH
from .transport import make_reply, serve_dns


HOST = "127.0.0.1"
PROXY_PORT = 5353
UPSTREAM_PORT = 15353
LAB_A_RECORDS = {
    "allowed.example.test.": "192.0.2.10",
    "forcesafesearch.google.com.": "192.0.2.11",
}


def fixture_reply(query: dns.message.Message) -> dns.message.Message:
    question = query.question[0]
    name = question.name.to_text().lower()
    print(f"Upstream received {name}", flush=True)
    address = LAB_A_RECORDS.get(name)
    if address is None:
        return make_reply(query, dns.rcode.NXDOMAIN)

    response = make_reply(query, dns.rcode.NOERROR)
    if question.rdtype == dns.rdatatype.A and question.rdclass == dns.rdataclass.IN:
        response.answer.append(dns.rrset.from_text(question.name, 60, "IN", "A", address))
    return response


def run_proxy(args: argparse.Namespace) -> None:
    from .proxy import build_query_handler

    handle_query = build_query_handler(
        (HOST, args.upstream_port), DATASET_PATH, args.whitelist, args.blacklist,
        whitelist_first=args.priority == "whitelist",
    )
    serve_dns(args.port, handle_query, ipv6=args.ipv6)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    upstream = modes.add_parser("upstream", help="Start the simulated DNS upstream")
    upstream.add_argument("--port", type=int, default=UPSTREAM_PORT)

    proxy = modes.add_parser("proxy", help="Start the local DNS proxy")
    proxy.add_argument("--priority", choices=("whitelist", "blacklist"), required=True)
    proxy.add_argument("--whitelist", action="append", default=[])
    proxy.add_argument("--blacklist", action="append", default=[])
    proxy.add_argument("--port", type=int, default=PROXY_PORT)
    proxy.add_argument("--upstream-port", type=int, default=UPSTREAM_PORT)
    proxy.add_argument("--ipv6", action="store_true", help="Also listen on ::1")

    client = modes.add_parser("query", help="Ask the local DNS proxy")
    client.add_argument("name")
    client.add_argument("--port", type=int, default=PROXY_PORT)
    client.add_argument("--type", default="A")
    client.add_argument("--tcp", action="store_true")
    client.add_argument("--ipv6", action="store_true", help="Query ::1")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    if args.mode == "upstream":
        serve_dns(args.port, fixture_reply, ipv6=False)
    elif args.mode == "proxy":
        run_proxy(args)
    else:
        query = dns.message.make_query(args.name, args.type)
        ask = dns.query.tcp if args.tcp else dns.query.udp
        response = ask(query, "::1" if args.ipv6 else HOST, port=args.port, timeout=5.0)
        print(dns.rcode.to_text(response.rcode()))
        for rrset in response.answer:
            for record in rrset:
                print(record.to_text())


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
