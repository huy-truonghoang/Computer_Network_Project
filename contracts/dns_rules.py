"""Signed DNS list contract; the Agent's existing matcher makes enforcement decisions."""

import re
from typing import TypedDict


class DomainRuleData(TypedDict):
    domain: str
    rule_id: str
    set_by: str


class DnsRulesData(TypedDict, total=False):
    whitelist: list[DomainRuleData]
    blacklist: list[DomainRuleData]
    safesearch: bool


def parse_dns_rules(value: object) -> DnsRulesData:
    if not isinstance(value, dict) or set(value) - {"whitelist", "blacklist", "safesearch"}:
        raise ValueError("dns_rules must contain whitelist, blacklist and/or safesearch")
    safesearch = value.get("safesearch", True)
    if type(safesearch) is not bool:
        raise ValueError("dns_rules.safesearch must be a boolean")
    result: DnsRulesData = {"whitelist": [], "blacklist": [], "safesearch": safesearch}
    ids: set[str] = set()
    for field in ("whitelist", "blacklist"):
        entries = value.get(field, [])
        if not isinstance(entries, list) or len(entries) > 256:
            raise ValueError("Each DNS list supports at most 256 rules")
        domains: set[str] = set()
        for raw in entries:
            if not isinstance(raw, dict) or set(raw) != {"domain", "rule_id", "set_by"}:
                raise ValueError("A DNS rule requires domain, rule_id and set_by")
            domain, rule_id, actor = raw["domain"], raw["rule_id"], raw["set_by"]
            if not isinstance(domain, str):
                raise ValueError("DNS domain must be a string")
            domain = domain.strip().lower().removesuffix(".").encode("idna").decode("ascii")
            if len(domain) > 253 or not all(re.fullmatch(r"[a-z0-9_-]{1,63}", label) for label in domain.split(".")):
                raise ValueError("Invalid DNS hostname")
            if (not isinstance(rule_id, str) or not rule_id.strip() or len(rule_id) > 128
                    or not isinstance(actor, str) or not actor.strip() or len(actor) > 128):
                raise ValueError("Invalid DNS rule metadata")
            if domain in domains or rule_id in ids:
                raise ValueError("Duplicate DNS domain or rule_id")
            domains.add(domain)
            ids.add(rule_id)
            rule: DomainRuleData = {"domain": domain, "rule_id": rule_id, "set_by": actor}
            if field == "whitelist":
                result["whitelist"].append(rule)
            else:
                result["blacklist"].append(rule)
    return result
