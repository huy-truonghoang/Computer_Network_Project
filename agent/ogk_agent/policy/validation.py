from agent.ogk_agent.time_tracking.schedule import WeeklySchedule
from contracts.app_budget import parse_budgets
from contracts.app_rules import parse_app_rules
from contracts.dns_rules import parse_dns_rules


def validate_policy_data(policy: dict) -> None:
    # Policy phải có mã và phiên bản hợp lệ.
    policy_id = policy.get("policy_id")
    if not isinstance(policy_id, str) or not policy_id.strip():
        raise ValueError("Policy must have a policy_id")

    version = policy.get("version")
    if type(version) is not int or version < 1:
        raise ValueError("Policy version must be a positive integer")

    # Các luật thời gian nằm trong content.
    content = policy.get("content")
    if not isinstance(content, dict):
        raise ValueError("Policy content must be an object")
    from contracts.daily_quota import validate_overrides, policy_timezone
    validate_overrides(content.get("daily_quota_overrides", {}))
    policy_timezone(content.get("timezone", "Asia/Ho_Chi_Minh"))
    parse_budgets(content.get("app_budgets", []))
    parse_app_rules(content.get("app_rules", []))
    parse_dns_rules(content.get("dns_rules", {}))

    # Các giá trị thời gian phải là số nguyên không âm.
    for field in (
        "weekday_seconds",
        "weekend_seconds",
        "grace_seconds",
        "idle_timeout_seconds",
    ):
        value = content.get(field)

        if type(value) is not int or value < 0:
            raise ValueError(f"Invalid time value: {field}")

    if content["idle_timeout_seconds"] == 0:
        raise ValueError("Idle timeout must be greater than zero")

    # Kiểm tra dạng danh sách trước khi kiểm tra kích thước lịch.
    slots = content.get("schedule")
    if not isinstance(slots, list):
        raise ValueError("Schedule must be a list")

    if any(not isinstance(day, list) for day in slots):
        raise ValueError("Each schedule day must be a list")

    # Tận dụng kiểm tra 7×48 và True/False đã viết trong WeeklySchedule.
    WeeklySchedule(slots)
