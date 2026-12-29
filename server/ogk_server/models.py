from sqlalchemy import (
    Column, String, Integer, ForeignKey, DateTime,
    Text, UniqueConstraint, CheckConstraint
)
from sqlalchemy.orm import Mapped, mapped_column
from datetime import datetime, timezone

from database import Base
from services.crypto_service import ProtectedText


class Parent(Base):
    __tablename__ = "parents"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(
        String(100), unique=True, nullable=False
    )
    password_hash: Mapped[str] = mapped_column(
        String(255), nullable=False
    )
    failed_attempts: Mapped[int] = mapped_column(
        Integer,
        default=0,
        nullable=False
    )
    locked_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True
    )


class AccountSecurity(Base):
    __tablename__ = "account_security"
    parent_id: Mapped[int] = mapped_column(ForeignKey("parents.id"), primary_key=True)
    role: Mapped[str] = mapped_column(String(16), default="parent")
    secret: Mapped[str | None] = mapped_column(Text)
    pending: Mapped[str | None] = mapped_column(Text)
    pending_until: Mapped[int | None]
    last_step: Mapped[int] = mapped_column(default=-1)


class AuthSession(Base):
    __tablename__ = "auth_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)

    parent_id: Mapped[int] = mapped_column(
        ForeignKey("parents.id", ondelete="CASCADE"),
        nullable=False,
        index=True
    )

    session_token_hash: Mapped[str] = mapped_column(
        String(64),
        unique=True,
        nullable=False
    )

    csrf_token_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc)
    )

    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False
    )

    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True
    )


class Child(Base):
    __tablename__ = "children"

    id: Mapped[int] = mapped_column(primary_key=True)
    parent_id: Mapped[int] = mapped_column(
        ForeignKey("parents.id"), nullable=False
    )
    age: Mapped[str | None] = mapped_column(ProtectedText("children.age"), nullable=True)
    display_name: Mapped[str] = mapped_column(
        ProtectedText("children.display_name"), nullable=False
    )


class Device(Base):
    __tablename__ = "devices"

    id: Mapped[int] = mapped_column(primary_key=True)
    fingerprint: Mapped[str] = mapped_column(
        String(255), unique=True, nullable=False
    )
    device_name: Mapped[str] = mapped_column(
        ProtectedText("devices.device_name"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(20), default="offline"
    )
    last_seen: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ChildDevice(Base):
    __tablename__ = "child_devices"

    __table_args__ = (
        UniqueConstraint("child_id", "device_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    child_id: Mapped[int] = mapped_column(
        ForeignKey("children.id"), nullable=False
    )
    device_id: Mapped[int] = mapped_column(
        ForeignKey("devices.id"), nullable=False
    )


class BudgetSnapshot(Base):
    """Only the latest per-device aggregate, no process identities."""
    __tablename__ = "budget_snapshots"

    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), primary_key=True)
    child_id: Mapped[int] = mapped_column(ForeignKey("children.id", ondelete="CASCADE"))
    version: Mapped[int]
    usage: Mapped[str] = mapped_column(Text)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RewardTask(Base):
    __tablename__ = "reward_tasks"
    __table_args__ = (CheckConstraint("reward_min BETWEEN 1 AND 240"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    child_id: Mapped[int] = mapped_column(ForeignKey("children.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(ProtectedText("reward_tasks.title"))
    reward_min: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    command_id: Mapped[int | None] = mapped_column(ForeignKey("device_commands.id"), unique=True)


class RewardEvidence(Base):
    """FEAT-02: Optional completion evidence file metadata (never served publicly)."""
    __tablename__ = "reward_evidence"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("reward_tasks.id", ondelete="CASCADE"), index=True, nullable=False)
    child_id: Mapped[int] = mapped_column(ForeignKey("children.id", ondelete="CASCADE"), index=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    original_filename: Mapped[str] = mapped_column(ProtectedText("reward_evidence.original_filename"))
    stored_name: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    content_type: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DetectedApp(Base):
    """FEAT-01: Minimal app catalog observed while the child uses applications (no paths)."""
    __tablename__ = "detected_apps"
    __table_args__ = (UniqueConstraint("device_id", "process_name", "sha256", name="uq_detected_apps_dev_proc_hash"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    child_id: Mapped[int] = mapped_column(ForeignKey("children.id", ondelete="CASCADE"), index=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    process_name: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Policy(Base):
    __tablename__ = "policies"

    id: Mapped[int] = mapped_column(primary_key=True)

    policy_id: Mapped[str] = mapped_column(
        String(100), 
        unique=True, 
        nullable=False
    )

    child_id: Mapped[int] = mapped_column(
        ForeignKey("children.id"), 
        unique=True, 
        nullable=False
    )

    version: Mapped[int] = mapped_column(
        Integer, default=1
    )

    content: Mapped[str] = mapped_column(
        Text, nullable=False
    )

    signature: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    EVENT_TYPES = {
    "app_start",
    "app_stop",
    "domain_query",
    "blocked_app",
    "blocked_domain",
    "quota_warning",
    "locked",
    "unlock_request",
    "override_granted"
}

class ChildRequest(Base):
    __tablename__ = "child_requests"
    erased: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    id: Mapped[int] = mapped_column(
        primary_key=True
    )

    child_id: Mapped[int] = mapped_column(
        ForeignKey("children.id"),
        nullable=False,
        index=True
    )

    device_id: Mapped[int] = mapped_column(
        ForeignKey("devices.id"),
        nullable=False,
        index=True
    )

    request_type: Mapped[str] = mapped_column(
        String(30),
        nullable=False
    )

    requested_minutes: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True
    )

    target: Mapped[str | None] = mapped_column(
        ProtectedText("child_requests.target"),
        nullable=True
    )

    reason: Mapped[str | None] = mapped_column(
        ProtectedText("child_requests.reason"),
        nullable=True
    )

    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="pending"
    )

    reviewed_by: Mapped[int | None] = mapped_column(
        ForeignKey("parents.id"),
        nullable=True
    )

    review_note: Mapped[str | None] = mapped_column(
        ProtectedText("child_requests.review_note"),
        nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc)
    )

    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True
    )
class Event(Base):
    __tablename__ = "events"

    __table_args__ = (
        UniqueConstraint(
            "device_id",
            "client_event_id",
            name="uq_events_device_client_event"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    device_id: Mapped[int] = mapped_column(
        ForeignKey("devices.id"), nullable=False
    )

    child_id: Mapped[int] = mapped_column(
        ForeignKey("children.id"), nullable=False
    )

    type: Mapped[str] = mapped_column(
        String(30), nullable=False
    )

    subject: Mapped[str] = mapped_column(
        String(255), nullable=False
    )

    duration_sec: Mapped[int] = mapped_column(
        Integer, default=0
    )

    policy_id: Mapped[str | None] = mapped_column(
        String(100), nullable=True
    )

    client_event_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True
    )
class Audit(Base):
    __tablename__ = "audits"

    id: Mapped[int] = mapped_column(primary_key=True)

    actor_id: Mapped[int] = mapped_column(
        ForeignKey("parents.id"), nullable=False
    )

    action: Mapped[str] = mapped_column(
        String(100), nullable=False
    )

    target_type: Mapped[str] = mapped_column(
        String(50), nullable=False
    )

    target_id: Mapped[str] = mapped_column(
        String(100), nullable=False
    )

    ip_address: Mapped[str | None] = mapped_column(
        String(45), nullable=True
    )

    before_value: Mapped[str | None] = mapped_column(Text)
    after_value: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc)
    )



class EnrollmentCode(Base):
    __tablename__ = "enrollment_codes"

    id: Mapped[int] = mapped_column(primary_key=True)

    code_hash: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False
    )

    parent_id: Mapped[int] = mapped_column(
        ForeignKey("parents.id"), nullable=False
    )

    child_id: Mapped[int] = mapped_column(
        ForeignKey("children.id"), nullable=False
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ParentConsent(Base):
    __tablename__ = "parent_consents"

    id: Mapped[int] = mapped_column(primary_key=True)

    parent_id: Mapped[int] = mapped_column(
        ForeignKey("parents.id"), nullable=False
    )

    child_id: Mapped[int] = mapped_column(
        ForeignKey("children.id"), nullable=False
    )

    device_id: Mapped[int] = mapped_column(
        ForeignKey("devices.id"), nullable=False
    )

    consented_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class DeviceCredential(Base):
    __tablename__ = "device_credentials"

    id: Mapped[int] = mapped_column(primary_key=True)

    device_id: Mapped[int] = mapped_column(
        ForeignKey("devices.id"),
        unique=True,
        nullable=False
    )

    refresh_token_hash: Mapped[str] = mapped_column(
        String(64), nullable=False
    )

    device_secret_hash: Mapped[str] = mapped_column(
        String(64), nullable=False
    )

    refresh_expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class DeviceCommand(Base):
    __tablename__ = "device_commands"

    __table_args__ = (
        CheckConstraint(
            "command_type IN ('lock', 'unlock', 'add_time', 'purge', 'purge_events')",
            name="ck_device_command_type"
        ),
        CheckConstraint(
            "status IN ('pending', 'delivered', 'acked')",
            name="ck_device_command_status"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    device_id: Mapped[int] = mapped_column(
        ForeignKey("devices.id"),
        nullable=False,
        index=True
    )

    issued_by: Mapped[int] = mapped_column(
        ForeignKey("parents.id"),
        nullable=False
    )

    command_type: Mapped[str] = mapped_column(
        String(30),
        nullable=False
    )

    payload: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="{}"
    )

    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="pending"
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc)
    )

    delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True
    )

    acked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True
    )


class DeviceCommandDelivery(Base):
    __tablename__ = "device_command_deliveries"

    command_id: Mapped[int] = mapped_column(ForeignKey("device_commands.id"), primary_key=True)
    key_tag: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    outcome: Mapped[str | None] = mapped_column(String(20), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)



class ChildRequestReceipt(Base):
    """Separate retry metadata so existing request and Event rows need no migration."""

    __tablename__ = "child_request_receipts"

    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), primary_key=True)
    request_key: Mapped[str] = mapped_column(String(36), primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("child_requests.id"), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)



class ActivityPurge(Base):
    __tablename__ = "activity_purges"
    __table_args__ = (UniqueConstraint("child_id", "request_key"),)

    child_id: Mapped[int] = mapped_column(ForeignKey("children.id"), primary_key=True)
    purge_epoch: Mapped[int] = mapped_column(primary_key=True)
    request_key: Mapped[str] = mapped_column(String(36), nullable=False)
    issued_by: Mapped[int] = mapped_column(ForeignKey("parents.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)



class ActivityPurgeDevice(Base):
    __tablename__ = "activity_purge_devices"

    child_id: Mapped[int] = mapped_column(ForeignKey("children.id"), primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), primary_key=True)
    acked_epoch: Mapped[int] = mapped_column(default=0, nullable=False)
    acked_key_tag: Mapped[str | None] = mapped_column(String(64))
    command_id: Mapped[int | None] = mapped_column(ForeignKey("device_commands.id"))
