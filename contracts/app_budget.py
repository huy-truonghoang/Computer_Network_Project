"""Validate group selectors before Policy signing and again on the Agent."""
from contracts.app_rules import AppRule, parse_app_rules


def parse_budgets(raw: object) -> tuple[dict[str, int | None], tuple[AppRule, ...]]:
    if not isinstance(raw, list) or len(raw) > 2:
        raise ValueError("Expected study/game budgets")
    limits: dict[str, int | None] = {}
    selectors = []
    for row in raw:
        if not isinstance(row, dict) or set(row) != {"group_id", "limit_minutes", "apps"}:
            raise ValueError("Invalid app budget fields")
        group, minutes, apps = row["group_id"], row["limit_minutes"], row["apps"]
        if group not in ("study", "game") or group in limits:
            raise ValueError("Invalid or repeated group")
        if minutes is not None and (type(minutes) is not int or not 0 <= minutes <= 1440):
            raise ValueError("Invalid group minutes")
        limits[group] = None if minutes is None else minutes * 60
        if not isinstance(apps, list) or not apps or len(selectors) + len(apps) > 256:
            raise ValueError("Invalid group selectors")
        for app in apps:
            if not isinstance(app, dict) or set(app) - {"sha256", "process_name"}:
                raise ValueError("Invalid budget app")
            selectors.append({**app, "rule_id": f"budget:{group}:{len(selectors)}", "set_by": "policy"})
    rules = parse_app_rules(selectors)
    if len({rule.sha256 or rule.process_name for rule in rules}) != len(rules):
        raise ValueError("Duplicate budget selector")
    return limits, rules


def group_of(rule: AppRule) -> str:
    return rule.rule_id.split(":")[1]
