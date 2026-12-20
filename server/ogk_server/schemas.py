from datetime import datetime, timezone
from typing import Generic, Literal, TypeVar
from pydantic import BaseModel, ConfigDict, Field, model_validator, field_validator
from contracts.app_rules import parse_app_rules
from contracts.app_budget import parse_budgets
from contracts.dns_rules import parse_dns_rules

T = TypeVar("T")


class PaginatedResponse(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int
    limit: int
    total_pages: int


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
    client_event_id: str | None = Field(default=None, min_length=1, max_length=128)
    @field_validator("ts")
    @classmethod
    def normalize_ts_to_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

class EventBatchRequest(BaseModel):
    events: list[EventCreate] = Field(min_length=1, max_length=500)
    purge_epoch: int = Field(default=0, strict=True, ge=0, le=2**63 - 1)


class EventBatchResponse(BaseModel):
    received: int
    inserted: int
    skipped: int
    acked_ids: list[str]
    event_ids: list[int]
    purge_epoch: int = Field(default=0, strict=True, ge=0, le=2**63 - 1)


class EventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    ts: datetime
    device_id: int
    child_id: int
    type: str
    subject: str
    duration_sec: int
    policy_id: str | None = None
    client_event_id: str | None = None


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
    otp_code: str | None = Field(
        default=None,
        min_length=6,
        max_length=6,
        pattern=r"^\d{6}$",
        description="Mã TOTP 6 chữ số (bắt buộc nếu tài khoản đã bật 2FA)"
    )


class DeviceRefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1)

class DailyQuota(BaseModel):
    weekday: int = Field(ge=0, le=1440, description="Hạn mức ngày thường (phút)")
    weekend: int = Field(ge=0, le=1440, description="Hạn mức cuối tuần (phút)")

class AppRuleModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rule_id: str = Field(min_length=1, max_length=128)
    sha256: str | None = None
    process_name: str | None = None
    set_by: str = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def validate_rule(self):
        parse_app_rules([self.model_dump()])
        return self


class DomainRuleModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    domain: str
    rule_id: str
    set_by: str


class DnsRulesModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    whitelist: list[DomainRuleModel] = Field(default_factory=list, max_length=256)
    blacklist: list[DomainRuleModel] = Field(default_factory=list, max_length=256)

    @model_validator(mode="after")
    def validate_rules(self):
        parse_dns_rules(self.model_dump())
        return self


class PolicyContent(BaseModel):
    daily_quota_minutes: DailyQuota
    # schedule gồm 7 phần tử (Thứ 2 -> Chủ nhật), mỗi phần tử là mảng 48 số (0 hoặc 1)
    schedule: list[list[int]] = Field(
        description="Lịch 7 ngày x 48 khung giờ (0 hoặc 1)"
    )
    grace_period_sec: int = Field(default=60, ge=0, le=300)
    app_rules: list[AppRuleModel] = Field(default_factory=list, max_length=256)
    dns_rules: DnsRulesModel = Field(default_factory=DnsRulesModel)
    app_budgets: list[dict] = Field(default_factory=list, max_length=2)

    @field_validator("app_budgets")
    @classmethod
    def validate_budgets(cls, groups):
        parse_budgets(groups)
        return groups

    @model_validator(mode="after")
    def validate_app_rules(self):
        parse_app_rules([rule.model_dump() for rule in self.app_rules])
        return self

class RewardCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=100)
    reward_min: int = Field(strict=True, ge=1, le=240)


class PolicyUpdateRequest(BaseModel):
    expected_version: int | None = Field(default=None, gt=0)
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

class BudgetUsage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    study: int | None = Field(default=None, ge=0, strict=True)
    game: int | None = Field(default=None, ge=0, strict=True)


class HeartbeatRequest(BaseModel):
    budget_usage: BudgetUsage | None = None
    status: Literal["online", "locked", "idle"]
    quota_used_sec: int = Field(ge=0)
    policy_version: int = Field(ge=0)
    purge_child_id: int | None = Field(default=None, strict=True, gt=0, le=2**63 - 1)
    purge_epoch: int = Field(default=0, strict=True, ge=0, le=2**63 - 1)

class HeartbeatResponse(BaseModel):
    server_time: datetime
    latest_policy_version: int
    needs_policy_update: bool
    pending_commands: list[dict] = []
    purge_child_id: int | None = None
    purge_epoch: int = 0
    purge_acked_epoch: int = 0

# 7. Device Commands (WS + Heartbeat fallback)
class DeviceCommandCreate(BaseModel):
    command_type: Literal["lock", "unlock", "add_time", "purge"]
    minutes: int | None = Field(
        default=None,
        ge=1,
        le=240,
        description="Số phút cộng thêm khi command_type là add_time (ví dụ 15)"
    )

    @model_validator(mode="after")
    def validate_add_time_minutes(self):
        if self.command_type == "add_time" and self.minutes is None:
            self.minutes = 15  # Mặc định +15 phút theo yêu cầu T08
        if self.command_type != "add_time":
            self.minutes = None
        return self


class DeviceCommandResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    device_id: int
    issued_by: int
    command_type: Literal["lock", "unlock", "add_time", "purge"]
    payload: str
    status: Literal["pending", "delivered", "acked"]
    created_at: datetime
    delivered_at: datetime | None = None
    acked_at: datetime | None = None

# 8. Child Requests (xin giờ / báo chặn nhầm)
class ChildRequestCreate(BaseModel):
    request_type: Literal["extra_time", "unblock_mistake"]
    requested_minutes: int | None = Field(default=None, ge=1, le=240)
    target: str | None = Field(default=None, max_length=255)
    reason: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def validate_request_fields(self):
        if self.request_type == "extra_time":
            if self.requested_minutes is None:
                self.requested_minutes = 15
        elif self.request_type == "unblock_mistake":
            if not self.target or not self.target.strip():
                raise ValueError("Báo chặn nhầm bắt buộc phải có target (app/domain)")
            self.target = self.target.strip()
        return self


class ChildRequestReview(BaseModel):
    decision: Literal["approve", "reject"]
    granted_minutes: int | None = Field(default=15, ge=1, le=240)
    review_note: str | None = Field(default=None, max_length=500)


class ChildRequestResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    child_id: int
    device_id: int
    request_type: Literal["extra_time", "unblock_mistake"]
    requested_minutes: int | None = None
    target: str | None = None
    reason: str | None = None
    status: Literal["pending", "approved", "rejected"]
    reviewed_by: int | None = None
    review_note: str | None = None
    created_at: datetime
    reviewed_at: datetime | None = None


# 9. Reports (Ngày / Tuần, Top 10, Block / Request)
class ReportDailyBreakdownItem(BaseModel):
    date: str
    total_duration_sec: int
    event_count: int
    blocked_count: int


class ReportTopUsageItem(BaseModel):
    subject: str
    duration_sec: int
    count: int


class ReportTopBlockedItem(BaseModel):
    type: Literal["blocked_app", "blocked_domain"]
    subject: str
    count: int


class ReportBlocksSummary(BaseModel):
    total: int
    blocked_app: int
    blocked_domain: int
    top_blocked: list[ReportTopBlockedItem]


class ReportRequestsSummary(BaseModel):
    total: int
    pending: int
    approved: int
    rejected: int


class ChildReportResponse(BaseModel):
    child_id: int
    period: Literal["day", "week"]
    timezone: str
    start_date: str
    end_date: str
    total_duration_sec: int
    daily_breakdown: list[ReportDailyBreakdownItem]
    top_apps: list[ReportTopUsageItem]
    top_domains: list[ReportTopUsageItem]
    blocks: ReportBlocksSummary
    requests: ReportRequestsSummary


class TotpSetupResponse(BaseModel):
    secret: str
    otpauth_uri: str
    totp_enabled: bool


class TotpCodeRequest(BaseModel):
    otp_code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")


class TotpStatusResponse(BaseModel):
    totp_enabled: bool
    message: str
