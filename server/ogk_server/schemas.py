from datetime import datetime
from typing import Literal
from pydantic import BaseModel, Field


# 1. Parent
class ParentCreate(BaseModel):
    username: str = Field(min_length=3, max_length=100)
    password: str = Field(min_length=10)


# 2. Child
class ChildCreate(BaseModel):
    display_name: str = Field(min_length=1, max_length=100)



# Enrollment Code
class EnrollmentCodeRequest(BaseModel):
    child_id: int


class EnrollmentCodeResponse(BaseModel):
    enrollment_code: str
    expires_at: datetime


# Agent xác nhận ghép máy
class DeviceCreate(BaseModel):
    enrollment_code: str = Field(
        min_length=8,
        max_length=8,
        pattern=r"^[A-Z0-9]{8}$"
    )

    device_name: str = Field(
        min_length=1,
        max_length=100
    )

    fingerprint: str = Field(
        min_length=1,
        max_length=255
    )

# 4. Policy
class PolicyResponse(BaseModel):
    policy_id: str
    child_id: int
    version: int
    content: dict
    signature: str | None = None


# 5. Event
class EventCreate(BaseModel):
    ts: datetime
    device_id: int
    child_id: int

    type: Literal[
        "app_start",
        "app_stop",
        "domain_query",
        "blocked_app",
        "blocked_domain",
        "quota_warning",
        "locked",
        "unlock_request",
        "override_granted"
    ]

    subject: str = Field(max_length=255)
    duration_sec: int = Field(ge=0)
    policy_id: str | None = None


# 6. Audit
class AuditResponse(BaseModel):
    actor_id: int
    action: str
    target_type: str
    target_id: str
    created_at: datetime

class ParentLogin(BaseModel):
    username: str
    password: str


class DeviceRefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1)

class DailyQuota(BaseModel):
    weekday: int = Field(ge=0, le=1440, description="Hạn mức ngày thường (phút)")
    weekend: int = Field(ge=0, le=1440, description="Hạn mức cuối tuần (phút)")

class PolicyContent(BaseModel):
    daily_quota_minutes: DailyQuota
    # schedule gồm 7 phần tử (Thứ 2 -> Chủ nhật), mỗi phần tử là mảng 48 số (0 hoặc 1)
    schedule: list[list[int]] = Field(
        description="Lịch 7 ngày x 48 khung giờ (0 hoặc 1)"
    )
    grace_period_sec: int = Field(default=60, ge=0, le=300)

class PolicyUpdateRequest(BaseModel):
    content: PolicyContent

class PolicyDetailResponse(BaseModel):
    policy_id: str
    child_id: int
    version: int
    content: PolicyContent
    signature: str

class AuditLogItem(BaseModel):
    id: int
    actor_id: int
    action: str
    target_type: str
    target_id: str
    ip_address: str | None
    before_value: str | None
    after_value: str | None
    created_at: datetime

class HeartbeatRequest(BaseModel):
    status: Literal["online", "locked", "idle"]
    quota_used_sec: int = Field(ge=0)
    policy_version: int = Field(ge=0)

class HeartbeatResponse(BaseModel):
    server_time: datetime
    latest_policy_version: int
    needs_policy_update: bool
    pending_commands: list[dict] = []