"""App allow/block contract shared by the signed Policy producer and consumer."""

from dataclasses import dataclass
import re
from typing import TypedDict


class AppRuleData(TypedDict):
    rule_id: str
    sha256: str | None
    process_name: str | None
    set_by: str
    action: str


@dataclass(frozen=True)
class AppRule:
    rule_id: str
    sha256: str | None
    process_name: str | None
    set_by: str
    action: str = "block"


def parse_app_rules(value: object) -> tuple[AppRule, ...]:
    if not isinstance(value, list) or len(value) > 256:
        raise ValueError("app_rules must be a list of at most 256 rules")
    rules: list[AppRule] = []
    ids: set[str] = set()
    actions: dict[tuple[str, str | None], str] = {}
    for raw in value:
        if not isinstance(raw, dict) or set(raw) - {"rule_id", "sha256", "process_name", "set_by", "action"}:
            raise ValueError("Invalid app rule fields")
        rule_id, actor = raw.get("rule_id"), raw.get("set_by")
        if any(not isinstance(s, str) or not s.strip() or len(s) > 128 for s in (rule_id, actor)):
            raise ValueError("App rules require rule_id and set_by")
        # Narrow explicitly so both Python and the type checker agree on the boundary.
        if not isinstance(rule_id, str) or not isinstance(actor, str):
            raise ValueError("Invalid app rule identity")
        digest, name = raw.get("sha256"), raw.get("process_name")
        if digest is not None:
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
                raise ValueError("sha256 must contain 64 hexadecimal characters")
            digest = digest.lower()
        if name is not None:
            if (not isinstance(name, str) or not re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]{1,255}\.exe', name, re.I)
                    or name != name.strip()):
                raise ValueError("process_name must be an exact executable basename")
            name = name.casefold()
        if digest is None and name is None:
            raise ValueError("An app rule requires sha256 or process_name")
        if rule_id in ids:
            raise ValueError("Duplicate app rule_id")
        ids.add(rule_id)
        action = raw.get("action", "block")
        if action not in ("allow", "block"):
            raise ValueError("Expected allow or block")
        key = ("sha256", digest) if digest else ("name", name)
        if actions.setdefault(key, action) != action:
            raise ValueError("Conflicting actions for the same application")
        rules.append(AppRule(rule_id, digest, name, actor, action))
    return tuple(rules)


def app_rule_data(rule: AppRule) -> AppRuleData:
    return {"rule_id": rule.rule_id, "sha256": rule.sha256,
            "process_name": rule.process_name, "set_by": rule.set_by, "action": rule.action}
