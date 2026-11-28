from sqlalchemy import (
    Column, String, Integer, ForeignKey, DateTime,
    Text, UniqueConstraint
)
from sqlalchemy.orm import Mapped, mapped_column
from datetime import datetime, timezone

from database import Base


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
    display_name: Mapped[str] = mapped_column(
        String(100), nullable=False
    )


class Device(Base):
    __tablename__ = "devices"

    id: Mapped[int] = mapped_column(primary_key=True)
    fingerprint: Mapped[str] = mapped_column(
        String(255), unique=True, nullable=False
    )
    device_name: Mapped[str] = mapped_column(
        String(100), nullable=False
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
class Event(Base):
    __tablename__ = "events"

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
