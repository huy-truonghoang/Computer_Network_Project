"""UTC wire timestamps and presentation-only timezone conversion."""
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
import re

from contracts.daily_quota import DEFAULT_TIMEZONE


def as_utc(value: datetime) -> datetime:
    # SQLite drops tzinfo; OGK stores UTC wall-clock values in its existing DB.
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def display_zone(name: str = DEFAULT_TIMEZONE):
    # Existing report-view offset selections are still supported.
    match = re.fullmatch(r"UTC([+-])(\d{1,2})", name)
    if match:
        sign = 1 if match[1] == "+" else -1
        return timezone(timedelta(hours=sign * int(match[2])))
    return ZoneInfo(name)


def format_timestamp(value: object, zone: str = DEFAULT_TIMEZONE) -> str:
    if not value:
        return "-"
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return as_utc(stamp).astimezone(display_zone(zone)).strftime("%H:%M:%S %d/%m/%Y")
    except (ValueError, TypeError):
        return str(value)
