from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone, tzinfo
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from models import ChildRequest, Event


DEFAULT_TIMEZONE = "Asia/Ho_Chi_Minh"
APP_USAGE_TYPES = {"app_start", "app_stop"}
DOMAIN_USAGE_TYPES = {"domain_query"}
BLOCK_TYPES = {"blocked_app", "blocked_domain"}


def resolve_timezone(tz_name: str | None) -> tuple[tzinfo, str]:
    """Chuyển chuỗi timezone (vd 'Asia/Ho_Chi_Minh', 'UTC+7', '+07:00') thành tzinfo."""
    raw = (tz_name or DEFAULT_TIMEZONE).strip()
    if not raw:
        raw = DEFAULT_TIMEZONE

    # Hỗ trợ dạng UTC+7, UTC-5, +07:00, -05:30
    offset_match = re.fullmatch(
        r"(?:UTC)?\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?",
        raw,
        flags=re.IGNORECASE,
    )
    if offset_match:
        sign = 1 if offset_match.group(1) == "+" else -1
        hours = int(offset_match.group(2))
        minutes = int(offset_match.group(3) or 0)
        if hours <= 23 and minutes <= 59:
            return timezone(sign * timedelta(hours=hours, minutes=minutes)), raw

    if raw.upper() == "UTC":
        return timezone.utc, "UTC"

    try:
        return ZoneInfo(raw), raw
    except (ZoneInfoNotFoundError, Exception):
        # Fallback an toàn trên Windows nếu thiếu gói tzdata cho Asia/Ho_Chi_Minh
        if raw == "Asia/Ho_Chi_Minh":
            return timezone(timedelta(hours=7)), raw
        raise ValueError(f"Timezone không hợp lệ: {raw}")


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def build_child_report(
    db: Session,
    child_id: int,
    period: str = "day",
    target_date: date | None = None,
    tz_name: str = DEFAULT_TIMEZONE,
) -> dict:
    """Hàm service dùng chung cho cả Parent và Child để tạo báo cáo ngày/tuần thống nhất."""
    tz_obj, resolved_tz_name = resolve_timezone(tz_name)
    local_today = datetime.now(tz_obj).date()
    end_date = target_date or local_today

    if period == "week":
        start_date = end_date - timedelta(days=6)
    else:
        period = "day"
        start_date = end_date

    # Khoảng thời gian địa phương [start_date 00:00:00, (end_date + 1) 00:00:00)
    local_start = datetime.combine(start_date, time.min, tzinfo=tz_obj)
    local_end = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=tz_obj)
    utc_start = local_start.astimezone(timezone.utc)
    utc_end = local_end.astimezone(timezone.utc)

    events = (
        db.query(Event)
        .filter(
            Event.child_id == child_id,
            Event.ts >= utc_start,
            Event.ts < utc_end,
        )
        .all()
    )

    requests = (
        db.query(ChildRequest)
        .filter(
            ChildRequest.child_id == child_id,
            ChildRequest.created_at >= utc_start,
            ChildRequest.created_at < utc_end,
        )
        .all()
    )

    # Khởi tạo từng ngày địa phương trong khoảng báo cáo
    day_buckets: dict[date, dict] = {}
    cursor = start_date
    while cursor <= end_date:
        day_buckets[cursor] = {
            "date": cursor.isoformat(),
            "total_duration_sec": 0,
            "event_count": 0,
            "blocked_count": 0,
        }
        cursor += timedelta(days=1)

    app_stats: dict[str, dict] = defaultdict(lambda: {"duration_sec": 0, "count": 0})
    domain_stats: dict[str, dict] = defaultdict(lambda: {"duration_sec": 0, "count": 0})
    blocked_app_count = 0
    blocked_domain_count = 0
    blocked_subjects: dict[tuple[str, str], int] = defaultdict(int)
    total_duration_sec = 0

    for ev in events:
        ev_local_date = _ensure_utc(ev.ts).astimezone(tz_obj).date()
        bucket = day_buckets.get(ev_local_date)
        if bucket is not None:
            bucket["event_count"] += 1

        if ev.type in APP_USAGE_TYPES:
            dur = ev.duration_sec or 0
            total_duration_sec += dur
            if bucket is not None:
                bucket["total_duration_sec"] += dur
            app_stats[ev.subject]["duration_sec"] += dur
            app_stats[ev.subject]["count"] += 1
        elif ev.type in DOMAIN_USAGE_TYPES:
            dur = ev.duration_sec or 0
            total_duration_sec += dur
            if bucket is not None:
                bucket["total_duration_sec"] += dur
            domain_stats[ev.subject]["duration_sec"] += dur
            domain_stats[ev.subject]["count"] += 1
        elif ev.type in BLOCK_TYPES:
            if bucket is not None:
                bucket["blocked_count"] += 1
            if ev.type == "blocked_app":
                blocked_app_count += 1
            else:
                blocked_domain_count += 1
            blocked_subjects[(ev.type, ev.subject)] += 1

    top_apps = [
        {
            "subject": subject,
            "duration_sec": stats["duration_sec"],
            "count": stats["count"],
        }
        for subject, stats in sorted(
            app_stats.items(),
            key=lambda item: (-item[1]["duration_sec"], -item[1]["count"], item[0]),
        )[:10]
    ]

    top_domains = [
        {
            "subject": subject,
            "duration_sec": stats["duration_sec"],
            "count": stats["count"],
        }
        for subject, stats in sorted(
            domain_stats.items(),
            key=lambda item: (-item[1]["count"], -item[1]["duration_sec"], item[0]),
        )[:10]
    ]

    top_blocked = [
        {
            "type": ev_type,
            "subject": subject,
            "count": count,
        }
        for (ev_type, subject), count in sorted(
            blocked_subjects.items(),
            key=lambda item: (-item[1], item[0][0], item[0][1]),
        )[:10]
    ]

    req_pending = sum(1 for r in requests if r.status == "pending")
    req_approved = sum(1 for r in requests if r.status == "approved")
    req_rejected = sum(1 for r in requests if r.status == "rejected")

    return {
        "child_id": child_id,
        "period": period,
        "timezone": resolved_tz_name,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "total_duration_sec": total_duration_sec,
        "daily_breakdown": [day_buckets[d] for d in sorted(day_buckets.keys())],
        "top_apps": top_apps,
        "top_domains": top_domains,
        "blocks": {
            "total": blocked_app_count + blocked_domain_count,
            "blocked_app": blocked_app_count,
            "blocked_domain": blocked_domain_count,
            "top_blocked": top_blocked,
        },
        "requests": {
            "total": len(requests),
            "pending": req_pending,
            "approved": req_approved,
            "rejected": req_rejected,
        },
    }
