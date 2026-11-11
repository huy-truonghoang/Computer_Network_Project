from sqlalchemy import (
    String, Integer, ForeignKey, DateTime,
    Text, UniqueConstraint
)
from sqlalchemy.orm import Mapped, mapped_column
from datetime import datetime, timezone

from ..database import Base


class Parent(Base):
    __tablename__ = "parents"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(
        String(100), unique=True, nullable=False
    )
    password_hash: Mapped[str] = mapped_column(
        String(255), nullable=False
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
        String(100), unique=True, nullable=False
    )

    child_id: Mapped[int] = mapped_column(
        ForeignKey("children.id"), nullable=False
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