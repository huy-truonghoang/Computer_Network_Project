from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone, tzinfo
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from models import ChildRequest, DetectedApp, Event
from contracts.app_names import APP_FRIENDLY_NAMES, friendly_app_name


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
            ChildRequest.child_id == child_id, ChildRequest.erased == 0,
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

    # UX-03: Load verified SHA-256 identities per device to merge renamed executables generically.
    detected_rows = (
        db.query(DetectedApp)
        .filter(DetectedApp.child_id == child_id, DetectedApp.sha256.isnot(None))
        .order_by(DetectedApp.first_seen_at.asc(), DetectedApp.id.asc())
        .all()
    )
    proc_to_sha: dict[tuple[int, str], str] = {}
    sha_entries: dict[tuple[int, str], list[DetectedApp]] = defaultdict(list)
    for row in detected_rows:
        if not row.sha256:
            continue
        sha_low = row.sha256.lower()
        proc_to_sha[(row.device_id, row.process_name.casefold())] = sha_low
        sha_entries[(row.device_id, sha_low)].append(row)
    sha_identity: dict[tuple[int, str], dict] = {}
    for key, entries in sha_entries.items():
        entries_sorted = sorted(
            entries,
            key=lambda r: (
                _ensure_utc(r.first_seen_at),
                0 if r.process_name.casefold() in APP_FRIENDLY_NAMES else 1,
                r.id,
            ),
        )
        canon = entries_sorted[0]
        sha_identity[key] = {
            "subject": canon.process_name,
            "display_name": friendly_app_name(canon.process_name, canon.display_name),
            "sha256": key[1],
        }

    app_stats: dict[str, dict] = defaultdict(lambda: {
        "duration_sec": 0, "count": 0, "subject": "", "display_name": None,
        "filenames": [], "sha256_matched": False,
    })
    domain_stats: dict[str, dict] = defaultdict(lambda: {"duration_sec": 0, "count": 0})
    blocked_app_count = 0
    blocked_domain_count = 0
    blocked_subjects: dict[tuple[str, str], dict] = defaultdict(lambda: {
        "count": 0, "subject": "", "display_name": None,
        "filenames": [], "sha256_matched": False,
    })
    total_duration_sec = 0

    def _app_group_info(dev_id: int | None, raw_subject: str) -> tuple[str, str, str | None, bool]:
        if dev_id is not None:
            sha_low = proc_to_sha.get((dev_id, raw_subject.casefold()))
            if sha_low:
                ident = sha_identity.get((dev_id, sha_low))
                if ident is not None:
                    return f"sha256:{dev_id}:{sha_low}", ident["subject"], ident["display_name"], True
        return f"name:{raw_subject}", raw_subject, None, False

    # A blocked DNS decision produces a pair. RC1 timestamped the second row
    # separately. Match only the nearest preceding query for that device/rule.
    latest = {}
    paired = set()
    for row in sorted(events, key=lambda e: (_ensure_utc(e.ts), e.type == "blocked_domain")):
        key = (row.device_id, row.subject, row.policy_id)
        if row.type == "domain_query":
            latest[key] = row
        elif row.type == "blocked_domain":
            query = latest.pop(key, None)
            if query and _ensure_utc(row.ts) - _ensure_utc(query.ts) <= timedelta(seconds=1):
                paired.add(query.id)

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
            gkey, canon_subj, canon_disp, matched = _app_group_info(ev.device_id, ev.subject)
            entry = app_stats[gkey]
            entry["subject"] = canon_subj
            if canon_disp is not None:
                entry["display_name"] = canon_disp
            entry["sha256_matched"] = entry["sha256_matched"] or matched
            if ev.subject not in entry["filenames"]:
                entry["filenames"].append(ev.subject)
            entry["duration_sec"] += dur
            entry["count"] += 1
        elif ev.type in DOMAIN_USAGE_TYPES and ev.id not in paired:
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
                gkey, canon_subj, canon_disp, matched = _app_group_info(ev.device_id, ev.subject)
                bentry = blocked_subjects[(ev.type, gkey)]
                bentry["subject"] = canon_subj
                if canon_disp is not None:
                    bentry["display_name"] = canon_disp
                bentry["sha256_matched"] = bentry["sha256_matched"] or matched
                if ev.subject not in bentry["filenames"]:
                    bentry["filenames"].append(ev.subject)
                bentry["count"] += 1
            else:
                blocked_domain_count += 1
                bentry = blocked_subjects[(ev.type, ev.subject)]
                bentry["subject"] = ev.subject
                bentry["count"] += 1

    def _build_rename_meta(stats: dict) -> dict:
        canon_low = (stats["subject"] or "").casefold()
        all_names = list(stats["filenames"])
        renamed_only = [n for n in all_names if n.casefold() != canon_low]
        rename_detected = bool(stats["sha256_matched"] and renamed_only)
        meta: dict = {}
        if stats.get("display_name"):
            meta["display_name"] = stats["display_name"]
        if rename_detected:
            meta["rename_detected"] = True
            meta["sha256_matched"] = True
            meta["detected_filenames"] = renamed_only if renamed_only else all_names
        elif all_names:
            meta["detected_filenames"] = all_names
            if stats["sha256_matched"]:
                meta["sha256_matched"] = True
        return meta

    top_apps = [
        {
            "subject": stats["subject"],
            "duration_sec": stats["duration_sec"],
            "count": stats["count"],
            **_build_rename_meta(stats),
        }
        for _, stats in sorted(
            app_stats.items(),
            key=lambda item: (-item[1]["duration_sec"], -item[1]["count"], item[1]["subject"]),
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
            "subject": stats["subject"],
            "count": stats["count"],
            **(_build_rename_meta(stats) if ev_type == "blocked_app" else {}),
        }
        for (ev_type, _), stats in sorted(
            blocked_subjects.items(),
            key=lambda item: (-item[1]["count"], item[0][0], item[1]["subject"]),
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
