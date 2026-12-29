from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from models import Event, ChildRequest, BudgetSnapshot


def erase_requests(db, criterion, model=ChildRequest):
    # Preserve the primary key and retry linkage, never the child's text.
    return db.query(model).filter(criterion, model.erased == 0).update(
        {"reason": None, "target": None, "review_note": None, "requested_minutes": None,
         "reviewed_by": None, "reviewed_at": None, "erased": 1}, synchronize_session=False)


DEFAULT_RETENTION_DAYS = 90


def purge_expired_activity_data(
    db: Session,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    now: datetime | None = None,
) -> dict:
    """
    Xóa các bản ghi Event (dữ liệu hoạt động) cũ hơn `retention_days` ngày (ts < now - retention_days).
    """
    if retention_days < 1:
        raise ValueError("retention_days phải >= 1")

    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=timezone.utc)
    else:
        current_time = current_time.astimezone(timezone.utc)

    cutoff = current_time - timedelta(days=retention_days)

    deleted_events = (
        db.query(Event)
        .filter(Event.ts < cutoff)
        .delete(synchronize_session=False)
    )
    erase_requests(db, ChildRequest.created_at < cutoff)
    db.query(BudgetSnapshot).filter(BudgetSnapshot.observed_at < cutoff).delete(synchronize_session=False)
    db.commit()

    return {
        "retention_days": retention_days,
        "cutoff": cutoff.isoformat(),
        "deleted_events": deleted_events,
    }
