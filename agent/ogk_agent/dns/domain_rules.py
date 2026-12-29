import json
from pathlib import Path
import re

from tldextract import TLDExtract


DATASET_PATH = Path(__file__).resolve().parents[3] / "data/classification/domains_classification.json"
ALLOW_ACTIONS = {"allow", "quota_limited", "schedule_limited"}
DATASET_ACTIONS = ALLOW_ACTIONS | {"block", "block_doh", "warn_or_block"}
_DNS_LABEL = re.compile(r"[a-z0-9_-]{1,63}")
_EVENT_SUFFIX = TLDExtract(suffix_list_urls=(), cache_dir=None, include_psl_private_domains=False)


def normalize_domain(name: str) -> str:
    return name.strip().lower().removesuffix(".")


def _domain_key(name: object) -> str:
    if not isinstance(name, str):
        raise ValueError("A DNS rule must contain a hostname")
    domain = normalize_domain(name).encode("idna").decode("ascii")
    if len(domain) > 253 or not all(_DNS_LABEL.fullmatch(label) for label in domain.split(".")):
        raise ValueError(f"Invalid DNS rule hostname: {name!r}")
    return domain


def dns_event_subject(rule_domain: str) -> str:
    """Use only the registered public domain from a matched hostname, using the bundled PSL."""
    try:
        hostname = _domain_key(rule_domain)
    except ValueError:
        return ""
    if hostname.startswith("_") or "._" in hostname:
        return ""
    ext = _EVENT_SUFFIX(hostname)
    registered = ext.top_domain_under_public_suffix
    if not registered or ext.suffix == "arpa" or ext.suffix.endswith(".arpa") or "_" in registered:
        return ""
    return registered


def load_rules(path: Path) -> dict[str, dict]:
    with path.open("r", encoding="utf-8") as file:
        dataset = json.load(file)
    if not isinstance(dataset, dict) or not isinstance(dataset.get("items"), list):
        raise ValueError("Dataset must contain an items list")
    rules_by_domain = {}
    for rule in dataset["items"]:
        if not isinstance(rule, dict):
            raise ValueError("Dataset entries must be JSON objects")
        domain = _domain_key(rule.get("domain"))
        action = rule.get("default_action_6_11")
        if domain in rules_by_domain or not isinstance(action, str) or action not in DATASET_ACTIONS:
            raise ValueError(f"Duplicate domain or invalid classification: {domain}")
        if not isinstance(rule.get("category"), str) or type(rule.get("nt6_exempt")) is not bool:
            raise ValueError(f"Missing category or invalid NT6 flag: {domain}")
        rules_by_domain[domain] = rule
    return rules_by_domain


def _domain_candidates(name: str):
    candidate = normalize_domain(name)
    while candidate:
        yield candidate
        candidate = candidate.partition(".")[2]


def find_rule(name: str, rules_by_domain: dict[str, dict]) -> dict | None:
    for candidate in _domain_candidates(name):
        rule = rules_by_domain.get(candidate)
        if rule is not None:
            return rule
    return None


def is_nt6_exempt(name: str, dataset_rules: dict[str, dict] | None = None) -> bool:
    # Tách theo nhãn DNS để không miễn các tên gần giống. Không phụ thuộc policy.
    essential = {"tongdai111.vn", "canhsatpccc.gov.vn", "115.soytequangninh.gov.vn"}
    if normalize_domain(name).endswith(".edu.vn") or any(
            candidate in essential for candidate in _domain_candidates(name)):
        return True
    return dataset_rules is not None and any(
        dataset_rules.get(candidate, {}).get("nt6_exempt") is True
        for candidate in _domain_candidates(name)
    )


def index_domain_list(names: list[str]) -> dict[str, dict]:
    rules_by_domain = {}
    for name in names:
        domain = _domain_key(name)
        rules_by_domain[domain] = {"domain": domain}
    return rules_by_domain


def decide_from_dataset(name: str, dataset_rules: dict[str, dict]) -> tuple[str, str]:
    rule = find_rule(name, dataset_rules)
    if rule is None:
        return "allow", "Không tìm thấy luật trong dataset"
    default_action = rule["default_action_6_11"]
    reason = f"Theo nhóm {rule['category']} ({rule['domain']})"
    if default_action in ALLOW_ACTIONS:
        return "allow", reason
    return "block", reason


SERVICE_COMPANION_DOMAINS: dict[str, tuple[str, ...]] = {
    "youtube.com": (
        "youtu.be",
        "youtube-nocookie.com",
        "youtubei.googleapis.com",
        "youtube.googleapis.com",
        "googlevideo.com",
        "ytimg.com",
    ),
    "facebook.com": ("fbcdn.net", "fbsbx.com", "fb.com"),
    "tiktok.com": ("tiktokcdn.com", "tiktokv.com"),
}


def expand_blacklist_companions(
    blacklist: dict[str, dict],
    whitelist: dict[str, dict] | None = None,
) -> dict[str, dict]:
    """Expand explicitly blacklisted service domains to their dedicated media/API domains."""
    if not blacklist:
        return {}
    expanded = dict(blacklist)
    wl = whitelist or {}
    for primary, companions in SERVICE_COMPANION_DOMAINS.items():
        parent_rule = blacklist.get(primary)
        if parent_rule is None:
            continue
        if find_rule(primary, wl) is not None:
            continue
        for comp in companions:
            if comp not in expanded and find_rule(comp, wl) is None:
                expanded[comp] = dict(parent_rule)
    return expanded


def decide_domain(
    name: str,
    dataset_rules: dict[str, dict],
    whitelist: dict[str, dict],
    blacklist: dict[str, dict],
    *,
    whitelist_first: bool,
) -> tuple[str, str]:
    if is_nt6_exempt(name, dataset_rules):
        return "allow", "Ngoại lệ NT6"
    effective_blacklist = expand_blacklist_companions(blacklist, whitelist)
    priorities = (
        (whitelist, "allow", "Whitelist"),
        (effective_blacklist, "block", "Blacklist"),
    )
    if not whitelist_first:
        priorities = priorities[::-1]
    for rules, action, source in priorities:
        rule = find_rule(name, rules)
        if rule is not None:
            return action, f"{source}: {rule['domain']}"
    return decide_from_dataset(name, dataset_rules)


if __name__ == "__main__":
    print(normalize_domain(" WWW.Example.NET. "))
