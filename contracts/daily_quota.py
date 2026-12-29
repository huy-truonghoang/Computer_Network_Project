"""Shared date-scoped quota contract. Values on the wire are minutes."""
from datetime import date, datetime, timezone, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "Asia/Ho_Chi_Minh"

def policy_timezone(name=DEFAULT_TIMEZONE):
    if not isinstance(name, str):
        raise ValueError("Invalid timezone")
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        if name == DEFAULT_TIMEZONE:
            return timezone(timedelta(hours=7))
        if name == "UTC":
            return timezone.utc
        raise ValueError("Unknown IANA timezone") from None

def validate_overrides(raw):
    if not isinstance(raw, dict) or len(raw) > 64:
        raise ValueError("Expected at most 64 quota dates")
    for day, minutes in raw.items():
        if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
            raise ValueError("Expected ISO date")
        if type(minutes) is not int or not 0 <= minutes <= 1440:
            raise ValueError("Expected integer minutes 0..1440")
    return raw.copy()

def base_seconds(content, day):
    override = content.get("daily_quota_overrides", {}).get(day.isoformat())
    if override is not None:
        return override * 60
    return content["weekend_seconds" if day.weekday() >= 5 else "weekday_seconds"]
