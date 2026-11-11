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


# 3. Device
class DeviceCreate(BaseModel):
    enrollment_code: str
    device_name: str
    fingerprint: str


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