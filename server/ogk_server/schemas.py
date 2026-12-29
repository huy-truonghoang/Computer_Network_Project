from datetime import datetime, timezone
from typing import Annotated, Generic, Literal, TypeVar
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator, field_validator
from contracts.app_rules import parse_app_rules
from contracts.app_budget import parse_budgets
from contracts.dns_rules import parse_dns_rules
from contracts.display_time import as_utc
from contracts.daily_quota import DEFAULT_TIMEZONE

UTCDateTime = Annotated[datetime, AfterValidator(as_utc)]

T = TypeVar("T")


class PaginatedResponse(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int
    limit: int
    total_pages: int


# 1. Parent
class ParentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=3, max_length=100)
    password: str = Field(min_length=10)


# 2. Child
class ChildCreate(BaseModel):
    age: int | None = Field(default=None, ge=1, le=17, strict=True)
    display_name: str = Field(min_length=1, max_length=100)



# Enrollment Code
class EnrollmentCodeRequest(BaseModel):
    child_id: int


class EnrollmentCodeResponse(BaseModel):
    enrollment_code: str
    expires_at: UTCDateTime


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
    model_config = {"extra": "forbid"}

    @field_validator("subject")
    @classmethod
    def minimize(cls, value, info):
        from contracts.event_privacy import subject_for
        return subject_for(info.data.get("type"), value)

    @field_validator("policy_id")
    @classmethod
    def check_policy_id(cls, value):
        import re
        if value is not None and not re.fullmatch(r"[\w.:-]{1,128}", value):
            raise ValueError("Invalid policy id")
        return value

    @field_validator("ts")
    @classmethod
    def normalize_ts_to_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

class EventTransport(EventCreate):
    # Compatibility with older agents sending the receipt inline.
    client_event_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_.:-]{1,128}$")


class EventBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_ids: list[str] | None = Field(default=None, max_length=500)

    @model_validator(mode="before")
    @classmethod
    def attach_receipts(cls, data):
        if isinstance(data, dict) and data.get("event_ids") is not None:
            ids, items = data["event_ids"], data.get("events")
            if (not isinstance(ids, list) or not isinstance(items, list) or len(ids) != len(items)
                    or any(not isinstance(i, str) for i in ids)
                    or any(not isinstance(x, dict) or "client_event_id" in x for x in items)):
                raise ValueError("Expected a single receipt for each event")
            return {**data, "events": [dict(x, client_event_id=i) for x,i in zip(items,ids)]}
        return data

    events: list[EventTransport] = Field(min_length=1, max_length=500)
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
    ts: UTCDateTime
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
    created_at: UTCDateTime

class ParentLogin(BaseModel):
    otp: str | None = Field(default=None, pattern=r"^[0-9]{6}$")
    username: str
    password: str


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
    action: Literal["allow", "block"] = "block"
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
    safesearch: bool = True

    @model_validator(mode="after")
    def validate_rules(self):
        parse_dns_rules(self.model_dump())
        return self


class TodayQuotaUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(strict=True, gt=0)
    minutes: int | None = Field(strict=True, ge=0, le=1440)


class PolicyContent(BaseModel):
    timezone: str = "Asia/Ho_Chi_Minh"
    daily_quota_overrides: dict[str, int] = Field(default_factory=dict)

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value):
        from contracts.daily_quota import policy_timezone
        policy_timezone(value)
        return value

    @field_validator("daily_quota_overrides", mode="before")
    @classmethod
    def valid_overrides(cls, value):
        from contracts.daily_quota import validate_overrides
        return validate_overrides(value)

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


class RewardEvidenceUpload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: str = Field(min_length=1, max_length=120)
    content_base64: str = Field(min_length=1, max_length=7_000_000)


class RewardCompleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evidence: RewardEvidenceUpload | None = None
    evidences: list[RewardEvidenceUpload] | None = None

    @model_validator(mode="after")
    def validate_evidences(self):
        if self.evidence is not None and self.evidences is not None:
            raise ValueError("Chỉ gửi 'evidence' hoặc 'evidences', không gửi đồng thời cả hai.")
        if self.evidences is not None and len(self.evidences) > 5:
            raise ValueError("Mỗi nhiệm vụ chỉ được đính kèm tối đa 5 tệp minh chứng.")
        return self


class DetectedAppReportItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    process_name: str = Field(min_length=5, max_length=255)
    display_name: str = Field(min_length=1, max_length=120)
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-fA-F]{64}$")
    last_seen_at: datetime | None = None

    @field_validator("process_name")
    @classmethod
    def check_basename(cls, value: str) -> str:
        import re
        cleaned = value.strip()
        if not re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]{1,251}\.exe', cleaned, re.I):
            raise ValueError("process_name must be an exact .exe basename")
        return cleaned.casefold()

    @field_validator("sha256")
    @classmethod
    def normalize_hash(cls, value: str | None) -> str | None:
        return value.lower() if value else None


class DetectedAppBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    apps: list[DetectedAppReportItem] = Field(min_length=1, max_length=100)


class DetectedAppResponse(BaseModel):
    process_name: str
    display_name: str
    sha256: str | None = None
    last_seen_at: UTCDateTime | None = None
    device_id: int | None = None
    device_name: str | None = None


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
    created_at: UTCDateTime

class BudgetUsage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    study: int | None = Field(default=None, ge=0, strict=True)
    game: int | None = Field(default=None, ge=0, strict=True)


class HeartbeatRequest(BaseModel):
    manual_locked: bool | None = Field(default=None, strict=True)
    budget_usage: BudgetUsage | None = None
    status: Literal["online", "locked", "idle"]
    quota_used_sec: int = Field(ge=0)
    bonus_sec: int | None = Field(default=None, ge=0)
    policy_version: int = Field(ge=0)
    purge_child_id: int | None = Field(default=None, strict=True, gt=0, le=2**63 - 1)
    purge_epoch: int = Field(default=0, strict=True, ge=0, le=2**63 - 1)

class HeartbeatResponse(BaseModel):
    server_time: UTCDateTime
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
    created_at: UTCDateTime
    delivered_at: UTCDateTime | None = None
    acked_at: UTCDateTime | None = None

# 8. Child Requests (xin giờ / báo chặn nhầm)
class ChildRequestCreate(BaseModel):
    request_type: Literal["extra_time", "unblock_mistake"]
    requested_minutes: int | None = Field(default=None, ge=1, le=240)
    target: str | None = Field(default=None, max_length=255)
    reason: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def validate_request_fields(self):
        if self.target:
            from contracts.event_privacy import subject_for
            self.target = subject_for("blocked_app", self.target.strip())
        if self.request_type == "extra_time":
            if self.target not in (None, "budget_game", "budget_study"):
                raise ValueError("Invalid time scope")
            if self.requested_minutes is None:
                self.requested_minutes = 15
        elif self.request_type == "unblock_mistake":
            if not self.target or not self.target.strip():
                raise ValueError("Báo chặn nhầm bắt buộc phải có target (app/domain)")
            self.target = self.target.strip()
        return self


class ChildRequestReview(BaseModel):
    confirm_daily_budget: bool = Field(default=False, strict=True)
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
    created_at: UTCDateTime
    reviewed_at: UTCDateTime | None = None


class DeviceRequestsResponse(PaginatedResponse[ChildRequestResponse]):
    has_pending_extra_time: bool = False
    timezone: str = DEFAULT_TIMEZONE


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
    display_name: str | None = None
    detected_filenames: list[str] = Field(default_factory=list)
    rename_detected: bool = False
    sha256_matched: bool = False


class ReportTopBlockedItem(BaseModel):
    type: Literal["blocked_app", "blocked_domain"]
    subject: str
    count: int
    display_name: str | None = None
    detected_filenames: list[str] = Field(default_factory=list)
    rename_detected: bool = False
    sha256_matched: bool = False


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
