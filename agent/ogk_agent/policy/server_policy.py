"""Verify the T05 envelope, then adapt its time rules for T04."""

from copy import deepcopy
import hmac
import json
import re

from agent.ogk_agent.policy.validation import validate_policy_data
from contracts.app_rules import app_rule_data, parse_app_rules
from contracts.dns_rules import parse_dns_rules


def adapt_server_policy(policy: dict, *, child_id: int, hmac_key: bytes) -> dict:
    if not isinstance(policy, dict):
        raise ValueError("Server Policy must be an object")
    if type(policy.get("child_id")) is not int or policy["child_id"] != child_id:
        raise ValueError("Server Policy child does not match enrollment")
    version = policy.get("version")
    content = policy.get("content")
    signature = policy.get("signature")
    if type(version) is not int or version < 1 or not isinstance(content, dict):
        raise ValueError("Invalid Server Policy envelope")
    if not hmac_key or not isinstance(signature, str) or not re.fullmatch("[0-9a-f]{64}", signature):
        raise ValueError("Missing Policy verification key or invalid signature format")
    canonical = json.dumps(content, sort_keys=True, separators=(",", ":"), allow_nan=False)
    expected = hmac.digest(hmac_key, f"{version}:{canonical}".encode("utf-8"), "sha256").hex()
    if not hmac.compare_digest(expected, signature):
        raise ValueError("Policy signature verification failed")
    app_rules = parse_app_rules(content.get("app_rules", []))
    dns_rules = parse_dns_rules(content.get("dns_rules", {}))

    quota = content.get("daily_quota_minutes")
    if not isinstance(quota, dict) or any(
        type(quota.get(day)) is not int or not 0 <= quota[day] <= 1440
        for day in ("weekday", "weekend")
    ):
        raise ValueError("Invalid Server Policy quota")
    grace = content.get("grace_period_sec")
    if type(grace) is not int or not 0 <= grace <= 300:
        raise ValueError("Invalid Server Policy grace period")
    schedule = content.get("schedule")
    if not isinstance(schedule, list) or len(schedule) != 7 or any(
        not isinstance(day, list) or len(day) != 48
        or any(type(slot) is not int or slot not in (0, 1) for slot in day)
        for day in schedule
    ):
        raise ValueError("Invalid Server Policy schedule")

    adapted = {
        "policy_id": policy.get("policy_id"),
        "child_id": child_id,
        "version": version,
        "content": {
            "weekday_seconds": quota["weekday"] * 60,
            "weekend_seconds": quota["weekend"] * 60,
            "schedule": [[slot == 1 for slot in day] for day in schedule],
            "grace_seconds": grace,
            # The current T05 time rules have no idle timeout field.
            "idle_timeout_seconds": 300,
        },
    }
    if "app_budgets" in content:
        adapted["content"]["app_budgets"] = deepcopy(content["app_budgets"])
    for field in ("daily_quota_overrides", "timezone"):
        if field in content:
            adapted["content"][field] = deepcopy(content[field])
    validate_policy_data(adapted)
    adapted["content"]["app_rules"] = [app_rule_data(rule) for rule in app_rules]
    adapted["content"]["dns_rules"] = dns_rules
    return adapted
