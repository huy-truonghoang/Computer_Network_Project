from fastapi import (
    FastAPI, Depends, HTTPException, Response, Cookie, Header, Request, Query,
    WebSocket, WebSocketDisconnect
)
from fastapi.responses import FileResponse, JSONResponse
from pathlib import Path
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
security_bearer = HTTPBearer(auto_error=False)
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session
from argon2 import PasswordHasher

from command_delivery import (
    claim_due_commands, command_master, derive_command_key, device_purge_key_tag, queue_command, record_command_result,
)
from api.activity_purge import (
    latest_purge, migrate_activity_purge, paired_device_ids, purge_state,
    request_activity_purge, require_event_epoch, require_owned_child,
)
from api.event_batch import remember_event
from contracts.command_protocol import MAX_COMMAND_ID
from database import Base, engine, SessionLocal
from models import (
    Parent, Child, Event, AuthSession, Device, ChildDevice, ParentConsent, 
    DeviceCredential, EnrollmentCode, Policy, Audit, ChildRequest, ChildRequestReceipt, DeviceCommand,
    ActivityPurge, ActivityPurgeDevice, RewardTask, DeviceCommandDelivery, BudgetSnapshot
)
from schemas import ( 
    ParentCreate, ChildCreate, EventCreate, EventBatchRequest, EventBatchResponse,
    EventResponse, PaginatedResponse,
    ParentLogin, EnrollmentCodeResponse,
    DeviceCreate, DeviceRefreshRequest, EnrollmentCodeRequest, PolicyDetailResponse,
    AuditLogItem, PolicyUpdateRequest, HeartbeatResponse, HeartbeatRequest,
    DeviceCommandCreate, DeviceCommandResponse,
    ChildRequestCreate, ChildRequestReview, ChildRequestResponse,
    ChildReportResponse, RewardCreate,
    TotpSetupResponse, TotpCodeRequest, TotpStatusResponse
)
from services.rate_limiter import SlidingWindowRateLimiter
from services.report_service import DEFAULT_TIMEZONE, build_child_report
from services.retention_service import DEFAULT_RETENTION_DAYS, purge_expired_activity_data
from services.totp_service import (
    build_otpauth_uri, generate_totp_secret, protect_totp_secret,
    unprotect_totp_secret, verify_totp_code
)

import asyncio
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone, timedelta
from typing import Literal
from argon2.exceptions import VerifyMismatchError

from uuid import uuid4
import secrets
import hashlib
import hmac
import string
import json
import base64
import os

password_hasher = PasswordHasher()
MAX_FAILED_ATTEMPTS = 5
LOCK_DURATION_MINUTES = 15

SESSION_EXPIRE_SECONDS = 12 * 60 * 60

ACCESS_TOKEN_EXPIRE_SECONDS = 15 * 60

REFRESH_TOKEN_EXPIRE_DAYS = 30


RETENTION_PURGE_INTERVAL_SECONDS = 24 * 60 * 60


def _run_retention_purge_once():
    with SessionLocal() as db:
        purge_expired_activity_data(db, retention_days=DEFAULT_RETENTION_DAYS)


async def _daily_retention_loop():
    while True:
        await asyncio.sleep(RETENTION_PURGE_INTERVAL_SECONDS)
        try:
            _run_retention_purge_once()
        except Exception:
            pass


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        _run_retention_purge_once()
    except Exception:
        pass

    retention_task = asyncio.create_task(_daily_retention_loop())
    try:
        yield
    finally:
        retention_task.cancel()
        try:
            await retention_task
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="OGK Server",
    version="0.1.0",
    lifespan=lifespan,
)

RATE_LIMIT_MAX_REQUESTS = int(os.environ.get("RATE_LIMIT_MAX_REQUESTS", "120"))
RATE_LIMIT_WINDOW_SECONDS = int(os.environ.get("RATE_LIMIT_WINDOW_SECONDS", "60"))
rate_limiter = SlidingWindowRateLimiter(
    max_requests=RATE_LIMIT_MAX_REQUESTS,
    window_seconds=RATE_LIMIT_WINDOW_SECONDS,
)

AUTH_RATE_LIMIT_PATHS = {"/auth/login", "/devices/enroll", "/devices/refresh"}
AUTH_RATE_LIMIT_MAX_REQUESTS = int(os.environ.get("AUTH_RATE_LIMIT_MAX_REQUESTS", "20"))
AUTH_RATE_LIMIT_WINDOW_SECONDS = int(os.environ.get("AUTH_RATE_LIMIT_WINDOW_SECONDS", "60"))
auth_rate_limiter = SlidingWindowRateLimiter(
    max_requests=AUTH_RATE_LIMIT_MAX_REQUESTS,
    window_seconds=AUTH_RATE_LIMIT_WINDOW_SECONDS,
)


def is_cookie_secure() -> bool:
    """Bật cờ Secure cho cookie khi chạy HTTPS (COOKIE_SECURE=true/1)."""
    return os.environ.get("COOKIE_SECURE", "false").strip().lower() in {
        "1", "true", "yes", "on"
    }


def _resolve_rate_limit_key(request: Request) -> str:
    """Xác định khóa rate limit theo device_id, parent_id (nếu có) hoặc IP."""
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            try:
                device_id = verify_access_token(token)
                return f"device:{device_id}"
            except Exception:
                pass

    session_id = request.cookies.get("session_id")
    if session_id:
        token_hash = hash_token(session_id)
        with SessionLocal() as db:
            auth_session = db.query(AuthSession.parent_id).filter(
                AuthSession.session_token_hash == token_hash,
                AuthSession.revoked_at.is_(None),
            ).first()
            if auth_session is not None:
                return f"parent:{auth_session[0]}"

    client_host = request.client.host if request.client else "unknown"
    return f"ip:{client_host}"


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    if request.url.path in {"/health", "/docs", "/redoc", "/openapi.json"}:
        return await call_next(request)

    if request.url.path in AUTH_RATE_LIMIT_PATHS:
        client_host = request.client.host if request.client else "unknown"
        auth_allowed, _, auth_retry_after = auth_rate_limiter.check(f"auth-ip:{client_host}")
        if not auth_allowed:
            return JSONResponse(
                status_code=429,
                content={"detail": "Quá nhiều yêu cầu xác thực từ IP này, vui lòng thử lại sau"},
                headers={
                    "Retry-After": str(auth_retry_after),
                    "X-RateLimit-Limit": str(auth_rate_limiter.max_requests),
                    "X-RateLimit-Remaining": "0",
                },
            )

    key = _resolve_rate_limit_key(request)
    allowed, remaining, retry_after = rate_limiter.check(key)
    if not allowed:
        return JSONResponse(
            status_code=429,
            content={"detail": "Quá nhiều yêu cầu, vui lòng thử lại sau"},
            headers={
                "Retry-After": str(retry_after),
                "X-RateLimit-Limit": str(rate_limiter.max_requests),
                "X-RateLimit-Remaining": "0",
            },
        )

    response = await call_next(request)
    response.headers["X-RateLimit-Limit"] = str(rate_limiter.max_requests)
    response.headers["X-RateLimit-Remaining"] = str(remaining)
    return response

Base.metadata.create_all(bind=engine)


def ensure_event_idempotency_schema():
    """Bổ sung cột client_event_id và unique index (device_id, client_event_id) cho DB cũ."""
    with engine.begin() as conn:
        columns = conn.execute(text("PRAGMA table_info(events)")).fetchall()
        column_names = {row[1] for row in columns}
        if "client_event_id" not in column_names:
            conn.execute(text("ALTER TABLE events ADD COLUMN client_event_id VARCHAR(128)"))
        conn.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_events_device_client_event "
                "ON events(device_id, client_event_id)"
            )
        )


ensure_event_idempotency_schema()


migrate_activity_purge(engine)


def ensure_parent_totp_schema():
    """Bổ sung cột totp_secret và totp_enabled vào bảng parents cho DB cũ."""
    with engine.begin() as conn:
        columns = conn.execute(text("PRAGMA table_info(parents)")).fetchall()
        column_names = {row[1] for row in columns}
        if "totp_secret" not in column_names:
            conn.execute(text("ALTER TABLE parents ADD COLUMN totp_secret TEXT"))
        if "totp_enabled" not in column_names:
            conn.execute(text("ALTER TABLE parents ADD COLUMN totp_enabled BOOLEAN NOT NULL DEFAULT 0"))


ensure_parent_totp_schema()


def base64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(
        data
    ).rstrip(b"=").decode("utf-8")


def create_access_token(device_id: int):
    jwt_secret = os.environ.get("DEVICE_JWT_SECRET")

    if not jwt_secret:
        raise RuntimeError(
            "DEVICE_JWT_SECRET chưa được cấu hình"
        )

    now = int(datetime.now(timezone.utc).timestamp())

    header = {
        "alg": "HS256",
        "typ": "JWT"
    }

    payload = {
        "device_id": device_id,
        "iat": now,
        "exp": now + ACCESS_TOKEN_EXPIRE_SECONDS,
        "type": "access"
    }

    encoded_header = base64url_encode(
        json.dumps(header, separators=(",", ":")).encode()
    )

    encoded_payload = base64url_encode(
        json.dumps(payload, separators=(",", ":")).encode()
    )

    message = f"{encoded_header}.{encoded_payload}"

    signature = hmac.new(
        jwt_secret.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256
    ).digest()

    encoded_signature = base64url_encode(signature)

    return f"{message}.{encoded_signature}"

def hash_token(token: str) -> str:
    return hashlib.sha256(
        token.encode("utf-8")
    ).hexdigest()


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)

    return dt.astimezone(timezone.utc)

# Lấy database session cho mỗi request
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()



def get_current_session(
    session_id: str | None = Cookie(default=None),
    db: Session = Depends(get_db)
):
    # 1. Kiểm tra cookie
    if not session_id:
        raise HTTPException(
            status_code=401,
            detail="Chưa đăng nhập"
        )

    # 2. Hash session ID để tìm trong database
    token_hash = hash_token(session_id)

    auth_session = db.query(AuthSession).filter(
        AuthSession.session_token_hash == token_hash
    ).first()

    # 3. Không tìm thấy hoặc đã bị thu hồi
    if auth_session is None or auth_session.revoked_at is not None:
        raise HTTPException(
            status_code=401,
            detail="Phiên đăng nhập không hợp lệ"
        )

    # 4. Kiểm tra thời hạn
    now = datetime.now(timezone.utc)

    if ensure_utc(auth_session.expires_at) <= now:
        auth_session.revoked_at = now
        db.commit()

        raise HTTPException(
            status_code=401,
            detail="Phiên đăng nhập đã hết hạn"
        )

    return auth_session


def get_current_parent(
    auth_session: AuthSession = Depends(get_current_session),
    db: Session = Depends(get_db)
):
    # Tìm Parent sở hữu session
    parent = db.query(Parent).filter(
        Parent.id == auth_session.parent_id
    ).first()

    if parent is None:
        raise HTTPException(
            status_code=401,
            detail="Tài khoản không còn tồn tại"
        )

    return parent


def verify_csrf(
    csrf_token: str | None = Header(
        default=None,
        alias="X-CSRF-Token"
    ),
    auth_session: AuthSession = Depends(get_current_session)
):
    # 1. Kiểm tra CSRF token
    if not csrf_token:
        raise HTTPException(
            status_code=403,
            detail="Thiếu CSRF token"
        )

    # 2. Hash token nhận được
    received_hash = hash_token(csrf_token)

    # 3. So sánh với hash trong database
    if not hmac.compare_digest(
        received_hash,
        auth_session.csrf_token_hash
    ):
        raise HTTPException(
            status_code=403,
            detail="CSRF token không hợp lệ"
        )

    return auth_session

def get_policy_hmac_secret() -> str:
    secret = os.environ.get("POLICY_HMAC_SECRET")
    if not secret:
        raise RuntimeError("POLICY_HMAC_SECRET chưa được cấu hình")
    return secret


def canonicalize_json(data: dict) -> str:
    """Chuẩn hóa JSON: sắp xếp key và bỏ khoảng trắng thừa"""
    return json.dumps(data, sort_keys=True, separators=(',', ':'))


def sign_policy(content_dict: dict, version: int) -> str:
    """Ký HMAC-SHA256 trên chuỗi 'version:canonical_json'"""
    policy_secret = get_policy_hmac_secret()
    canonical_content = canonicalize_json(content_dict)
    payload_to_sign = f"{version}:{canonical_content}"

    return hmac.new(
        policy_secret.encode("utf-8"),
        payload_to_sign.encode("utf-8"),
        hashlib.sha256
    ).hexdigest()

def get_default_policy_content() -> dict:
    # 48 khung giờ 30 phút trong ngày. Cho phép từ slot 12 (06:00) đến slot 43 (21:59)
    default_day_schedule = [1 if 12 <= slot <= 43 else 0 for slot in range(48)]
    return {
        "daily_quota_minutes": {
            "weekday": 120,
            "weekend": 180
        },
        "schedule": [default_day_schedule for _ in range(7)],
        "grace_period_sec": 60
    }

def base64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)

def verify_access_token(token: str) -> int:
    jwt_secret = os.environ.get("DEVICE_JWT_SECRET")
    if not jwt_secret:
        raise RuntimeError("DEVICE_JWT_SECRET chưa được cấu hình")

    parts = token.split(".")
    if len(parts) != 3:
        raise HTTPException(status_code=401, detail="Token không đúng định dạng")

    encoded_header, encoded_payload, encoded_sig = parts
    message = f"{encoded_header}.{encoded_payload}"

    # 1. Kiểm tra chữ ký HMAC-SHA256
    expected_sig = hmac.new(
        jwt_secret.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256
    ).digest()

    if not hmac.compare_digest(base64url_encode(expected_sig), encoded_sig):
        raise HTTPException(status_code=401, detail="Chữ ký token không hợp lệ")

    # 2. Giải mã payload & kiểm tra hạn (exp)
    try:
        payload = json.loads(base64url_decode(encoded_payload).decode("utf-8"))
    except Exception:
        raise HTTPException(status_code=401, detail="Payload token không hợp lệ")

    now = int(datetime.now(timezone.utc).timestamp())
    if payload.get("type") != "access" or payload.get("exp", 0) <= now:
        raise HTTPException(status_code=401, detail="Access token đã hết hạn hoặc sai loại")

    device_id = payload.get("device_id")
    if not device_id:
        raise HTTPException(status_code=401, detail="Token thiếu device_id")

    return device_id

def get_current_device(
    credentials: HTTPAuthorizationCredentials | None = Depends(security_bearer),
    db: Session = Depends(get_db)
) -> Device:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=401, detail="Thiếu Bearer token")

    token = credentials.credentials
    device_id = verify_access_token(token)

    device = db.query(Device).filter(Device.id == device_id).first()
    credential = db.query(DeviceCredential).filter(DeviceCredential.device_id == device_id).first()

    if device is None or credential is None or credential.revoked_at is not None:
        raise HTTPException(status_code=401, detail="Thiết bị không tồn tại hoặc đã bị thu hồi")

    return device

def get_or_create_child_policy(child_id: int, db: Session) -> Policy:
    policy = db.query(Policy).filter(Policy.child_id == child_id).first()

    if policy is None:
        content_dict = get_default_policy_content()
        version = 1
        canonical_content = canonicalize_json(content_dict)
        signature = sign_policy(content_dict, version)

        policy = Policy(
            policy_id=f"policy_{secrets.token_hex(8)}",
            child_id=child_id,
            version=version,
            content=canonical_content,
            signature=signature
        )
        db.add(policy)
        db.commit()
        db.refresh(policy)

    elif not policy.signature:
        content_dict = json.loads(policy.content)
        policy.signature = sign_policy(content_dict, policy.version)
        db.commit()
        db.refresh(policy)

    return policy

@app.get("/health")
def health():
    return {"status": "healthy"}

@app.get(
    "/children/{child_id}/policy",
    response_model=PolicyDetailResponse, response_model_exclude_unset=True
)
def get_child_policy(
    child_id: int,
    current_parent: Parent = Depends(get_current_parent),
    db: Session = Depends(get_db)
):
    # 1. Kiểm tra Child có thuộc Parent đang đăng nhập không
    child = db.query(Child).filter(
        Child.id == child_id,
        Child.parent_id == current_parent.id
    ).first()

    if child is None:
        raise HTTPException(
            status_code=404,
            detail="Không tìm thấy trẻ hoặc bạn không có quyền truy cập"
        )

    # 2. Tìm Policy của Child
    policy = db.query(Policy).filter(
        Policy.child_id == child_id
    ).first()

    # 3. Nếu chưa có Policy thì tạo Policy mặc định
    if policy is None:

        content_dict = get_default_policy_content()

        version = 1

        canonical_content = canonicalize_json(
            content_dict
        )

        signature = sign_policy(
            content_dict,
            version
        )

        policy = Policy(
            policy_id=f"policy_{secrets.token_hex(8)}",
            child_id=child_id,
            version=version,
            content=canonical_content,
            signature=signature
        )

        db.add(policy)
        db.commit()
        db.refresh(policy)

    # 4. Giải mã content từ JSON string thành dict
    content_dict = json.loads(policy.content)

    # 5. Đảm bảo Policy có chữ ký
    if not policy.signature:
        policy.signature = sign_policy(
            content_dict,
            policy.version
        )
        db.commit()
        db.refresh(policy)

    # 6. Trả về Policy
    return {
        "policy_id": policy.policy_id,
        "child_id": policy.child_id,
        "version": policy.version,
        "content": content_dict,
        "signature": policy.signature
    }

@app.get("/children/{child_id}/policy/verify")
def verify_child_policy(
    child_id: int,
    current_parent: Parent = Depends(get_current_parent),
    db: Session = Depends(get_db)
):
    # Kiểm tra quyền sở hữu Child
    child = db.query(Child).filter(
        Child.id == child_id,
        Child.parent_id == current_parent.id
    ).first()

    if child is None:
        raise HTTPException(
            status_code=404,
            detail="Không tìm thấy trẻ hoặc bạn không có quyền truy cập"
        )

    # Lấy Policy
    policy = db.query(Policy).filter(
        Policy.child_id == child_id
    ).first()

    if policy is None:
        raise HTTPException(
            status_code=404,
            detail="Policy chưa tồn tại"
        )

    # Chuyển nội dung Policy từ JSON string thành dict
    content_dict = json.loads(policy.content)

    # Tính lại chữ ký
    expected_signature = sign_policy(
        content_dict,
        policy.version
    )

    # So sánh chữ ký
    is_valid = hmac.compare_digest(
        policy.signature or "",
        expected_signature
    )

    return {
        "child_id": child_id,
        "policy_id": policy.policy_id,
        "version": policy.version,
        "is_valid": is_valid,
        "message": (
            "Chữ ký HMAC hợp lệ"
            if is_valid
            else "Chữ ký HMAC không hợp lệ"
        )
    }

@app.put(
    "/children/{child_id}/policy",
    response_model=PolicyDetailResponse, response_model_exclude_unset=True
)
def update_child_policy(
    child_id: int,
    request: PolicyUpdateRequest,
    http_request: Request,
    current_parent: Parent = Depends(get_current_parent),
    auth_session: AuthSession = Depends(verify_csrf),
    db: Session = Depends(get_db)
):
    # 1. Kiểm tra Child có thuộc Parent đang đăng nhập không
    child = db.query(Child).filter(
        Child.id == child_id,
        Child.parent_id == current_parent.id
    ).first()

    if child is None:
        raise HTTPException(
            status_code=404,
            detail="Không tìm thấy trẻ hoặc bạn không có quyền truy cập"
        )

    # 2. Kiểm tra cấu trúc schedule
    schedule = request.content.schedule

    if len(schedule) != 7:
        raise HTTPException(
            status_code=422,
            detail="Schedule phải có đúng 7 ngày"
        )

    for day_index, day in enumerate(schedule):
        if len(day) != 48:
            raise HTTPException(
                status_code=422,
                detail=f"Ngày thứ {day_index + 1} phải có đúng 48 phần tử"
            )

        if any(value not in (0, 1) for value in day):
            raise HTTPException(
                status_code=422,
                detail=f"Ngày thứ {day_index + 1} chỉ được chứa 0 hoặc 1"
            )

    # Serialize form edits with the version check on SQLite.
    db.execute(text("BEGIN IMMEDIATE"))
    policy = db.query(Policy).filter(
        Policy.child_id == child.id
    ).first()

    if policy is None:
        raise HTTPException(
            status_code=404,
            detail="Policy của trẻ chưa tồn tại"
        )

    try:
        # 4. Lưu nội dung trước khi thay đổi
        before_value = policy.content

        # 5. Tăng version
        new_version = policy.version + 1

        # 6. Chuẩn hóa nội dung mới
        if request.expected_version is not None and request.expected_version != policy.version:
            raise HTTPException(409, "Policy đã thay đổi. Tải lại trước khi lưu.")
        new_content_dict = request.content.model_dump()
        if "app_budgets" not in request.content.model_fields_set:
            # Legacy clients cannot clear a configured budget inadvertently.
            previous = json.loads(before_value)
            if "app_budgets" in previous:
                new_content_dict["app_budgets"] = previous["app_budgets"]
            else:
                new_content_dict.pop("app_budgets")
        for rule in new_content_dict["app_rules"]:
            rule["set_by"] = f"parent:{current_parent.id}"
        for entries in new_content_dict["dns_rules"].values():
            for rule in entries:
                rule["set_by"] = f"parent:{current_parent.id}"

        new_content = canonicalize_json(new_content_dict)
        if len(new_content.encode()) > 60000:
            raise HTTPException(422, "Policy vượt giới hạn truyền của Agent")

        # 7. Tạo chữ ký HMAC mới
        new_signature = sign_policy(
            new_content_dict,
            new_version
        )

        # 8. Cập nhật Policy
        policy.version = new_version
        policy.content = new_content
        policy.signature = new_signature

        # 9. Tạo Audit Log
        audit_entry = Audit(
            actor_id=current_parent.id,
            action="UPDATE_POLICY",
            target_type="child_policy",
            target_id=str(child.id),
            ip_address=(
                http_request.client.host
                if http_request.client else None
            ),
            before_value=before_value,
            after_value=policy.content
        )

        db.add(audit_entry)

        # 10. Lưu Policy và Audit trong cùng transaction
        db.commit()
        db.refresh(policy)

        return {
            "policy_id": policy.policy_id,
            "child_id": policy.child_id,
            "version": policy.version,
            "content": new_content_dict,
            "signature": policy.signature
        }

    except Exception:
        db.rollback()
        raise

@app.get(
    "/children/{child_id}/audits",
    response_model=PaginatedResponse[AuditLogItem]
)
def get_child_audits(
    child_id: int,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    current_parent: Parent = Depends(get_current_parent),
    db: Session = Depends(get_db)
):
    # 1. Kiểm tra quyền sở hữu Child
    child = db.query(Child).filter(
        Child.id == child_id,
        Child.parent_id == current_parent.id
    ).first()

    if child is None:
        raise HTTPException(
            status_code=404,
            detail="Không tìm thấy trẻ hoặc bạn không có quyền truy cập"
        )

    # 2. Lấy lịch sử thay đổi Policy dùng chung với Child-view
    return fetch_child_policy_audits(child_id, db, page=page, limit=limit)

@app.post("/auth/login")
def login(
    request: ParentLogin,
    response: Response,
    db: Session = Depends(get_db)
):
    # 1. Tìm Parent theo username
    parent = db.query(Parent).filter(
        Parent.username == request.username
    ).first()

    # Không tìm thấy tài khoản
    if parent is None:
        raise HTTPException(
            status_code=401,
            detail="Tên tài khoản hoặc mật khẩu không chính xác"
        )

    now = datetime.now(timezone.utc)

    # 2. Kiểm tra tài khoản có đang bị khóa không
    if parent.locked_until is not None:

        locked_until = parent.locked_until

        # SQLite có thể trả về datetime không có timezone
        if locked_until.tzinfo is None:
            locked_until = locked_until.replace(
                tzinfo=timezone.utc
            )

        if now < locked_until:
            raise HTTPException(
                status_code=403,
                detail="Tài khoản bị tạm khóa 15 phút do nhập sai quá nhiều lần"
            )

        # 3. Đã hết thời gian khóa
        parent.failed_attempts = 0
        parent.locked_until = None

    # 4. Kiểm tra mật khẩu bằng Argon2
    try:
        password_hasher.verify(
            parent.password_hash,
            request.password
        )
    except VerifyMismatchError:
        parent.failed_attempts += 1

        # Đạt giới hạn: khóa tài khoản 15 phút
        if parent.failed_attempts >= MAX_FAILED_ATTEMPTS:
            parent.locked_until = (
                now + timedelta(minutes=LOCK_DURATION_MINUTES)
            )
            db.commit()
            raise HTTPException(
                status_code=403,
                detail="Tài khoản bị tạm khóa 15 phút do nhập sai quá nhiều lần"
            )

        db.commit()
        raise HTTPException(
            status_code=401,
            detail="Tên tài khoản hoặc mật khẩu không chính xác"
        )

    # 5. Kiểm tra TOTP nếu tài khoản đã bật 2FA (không phá luồng login cũ khi totp_enabled=False)
    if parent.totp_enabled:
        if not request.otp_code:
            raise HTTPException(
                status_code=401,
                detail="Tài khoản đã bật TOTP, vui lòng nhập mã OTP 6 chữ số"
            )
        if not parent.totp_secret:
            raise HTTPException(status_code=500, detail="Cấu hình TOTP không hợp lệ")
        secret = unprotect_totp_secret(parent.totp_secret, parent.id)
        if not verify_totp_code(secret, request.otp_code):
            parent.failed_attempts += 1
            if parent.failed_attempts >= MAX_FAILED_ATTEMPTS:
                parent.locked_until = now + timedelta(minutes=LOCK_DURATION_MINUTES)
                db.commit()
                raise HTTPException(
                    status_code=403,
                    detail="Tài khoản bị tạm khóa 15 phút do nhập sai quá nhiều lần"
                )
            db.commit()
            raise HTTPException(
                status_code=401,
                detail="Mã OTP không chính xác hoặc đã hết hạn"
            )

    # Đăng nhập thành công
    # 6. Reset trạng thái chống brute-force
    parent.failed_attempts = 0
    parent.locked_until = None

    # 7. Tạo session ID và CSRF token ngẫu nhiên
    session_id = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)

    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(
        seconds=SESSION_EXPIRE_SECONDS
    )

    # 8. Tạo bản ghi session
    auth_session = AuthSession(
        parent_id=parent.id,
        session_token_hash=hash_token(session_id),
        csrf_token_hash=hash_token(csrf_token),
        created_at=now,
        expires_at=expires_at
    )

    db.add(auth_session)

    # 9. Commit Parent và Session cùng nhau
    db.commit()

    # 10. Thiết lập cookie
    response.set_cookie(
        key="session_id",
        value=session_id,
        max_age=SESSION_EXPIRE_SECONDS,
        httponly=True,
        secure=is_cookie_secure(),
        samesite="lax",
        path="/"
    )

    # 11. Trả CSRF token cho frontend
    return {
        "message": "Đăng nhập thành công",
        "parent_id": parent.id,
        "username": parent.username,
        "csrf_token": csrf_token,
        "totp_enabled": bool(parent.totp_enabled),
    }
        


# Tạo Parent
@app.post("/parents", status_code=201)
def create_parent(
    request: ParentCreate,
    db: Session = Depends(get_db)
):
    existing = db.query(Parent).filter(
        Parent.username == request.username
    ).first()

    if existing:
        raise HTTPException(
            status_code=409,
            detail="Username already exists"
        )

    parent = Parent(
        username=request.username,
        password_hash=password_hasher.hash(request.password)
    )

    db.add(parent)
    db.commit()
    db.refresh(parent)

    return {
        "id": parent.id,
        "username": parent.username
    }


# Tạo Child

@app.post("/parents/{parent_id}/children", status_code=201)
def create_child(
    parent_id: int,
    request: ChildCreate,
    current_parent: Parent = Depends(get_current_parent),
    auth_session: AuthSession = Depends(verify_csrf),
    db: Session = Depends(get_db)
):
    # 1. Kiểm tra quyền sở hữu Parent
    if parent_id != current_parent.id:
        raise HTTPException(
            status_code=403,
            detail="Bạn không có quyền truy cập tài khoản này"
        )

    # 2. Tạo Child thuộc Parent đang đăng nhập
    child = Child(
        parent_id=current_parent.id,
        display_name=request.display_name
    )

    db.add(child)
    db.commit()
    db.refresh(child)

    return {
        "id": child.id,
        "parent_id": child.parent_id,
        "display_name": child.display_name
    }


# Agent gửi Event
@app.post("/events", status_code=201)
def create_event(
    request: EventCreate,
    device: Device = Depends(get_current_device),
    db: Session = Depends(get_db),
    purge_epoch: int = Header(default=0, alias="X-Event-Epoch", ge=0, le=MAX_COMMAND_ID),
):
    # 1. Chống giả mạo device_id: token của máy nào chỉ được gửi event cho máy đó
    if request.device_id != device.id:
        raise HTTPException(
            status_code=403,
            detail="Không được phép gửi sự kiện thay cho thiết bị khác"
        )

    # 2. Kiểm tra thiết bị có thực sự gắn với child_id này không
    child_device = db.query(ChildDevice).filter(
        ChildDevice.device_id == device.id,
        ChildDevice.child_id == request.child_id
    ).first()

    if child_device is None:
        raise HTTPException(
            status_code=403,
            detail="Thiết bị không thuộc quyền quản lý của hồ sơ trẻ này"
        )

    db.execute(text("BEGIN IMMEDIATE"))
    tag = device_purge_key_tag(db, device.id) if latest_purge(db, request.child_id) else None
    require_event_epoch(db, request.child_id, device.id, purge_epoch, tag)
    if request.type == "unlock_request":
        raise HTTPException(422, "Unlock events must originate from a T08 child request")
    already_recorded = remember_event(db, request, purge_epoch)
    if request.client_event_id is not None:
        existing = db.query(Event).filter(
            Event.device_id == device.id,
            Event.client_event_id == request.client_event_id
        ).first()
        if existing is not None:
            return {
                "message": "Event already recorded",
                "event_id": existing.id,
                "duplicate": True
            }

    if already_recorded:
        return {"message": "Event already recorded", "event_id": None, "duplicate": True}
    event = Event(**request.model_dump())
    db.add(event)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if request.client_event_id is not None:
            existing = db.query(Event).filter(
                Event.device_id == device.id,
                Event.client_event_id == request.client_event_id
            ).first()
            if existing is not None:
                return {
                    "message": "Event already recorded",
                    "event_id": existing.id,
                    "duplicate": True
                }
        raise
    db.refresh(event)

    return {
        "message": "Event received",
        "event_id": event.id,
        "duplicate": False
    }


@app.post("/events/batch", response_model=EventBatchResponse, status_code=201)
def create_events_batch(
    request: EventBatchRequest,
    device: Device = Depends(get_current_device),
    db: Session = Depends(get_db)
):
    # 1. Kiểm tra tất cả event trong lô có đúng device_id đang xác thực không
    for item in request.events:
        if item.device_id != device.id:
            raise HTTPException(
                status_code=403,
                detail="Không được phép gửi sự kiện thay cho thiết bị khác"
            )

    # 2. Kiểm tra quyền gắn với từng child_id xuất hiện trong lô
    child_ids = {item.child_id for item in request.events}
    linked_child_ids = {
        row.child_id
        for row in db.query(ChildDevice.child_id).filter(
            ChildDevice.device_id == device.id,
            ChildDevice.child_id.in_(child_ids)
        ).all()
    }
    if child_ids - linked_child_ids:
        raise HTTPException(
            status_code=403,
            detail="Thiết bị không thuộc quyền quản lý của hồ sơ trẻ này"
        )

    db.execute(text("BEGIN IMMEDIATE"))
    for child_id in child_ids:
        tag = device_purge_key_tag(db, device.id) if latest_purge(db, child_id) else None
        require_event_epoch(db, child_id, device.id, request.purge_epoch, tag)
    if any(item.type == "unlock_request" for item in request.events):
        raise HTTPException(422, "Unlock events must originate from a T08 child request")

    # 3. Tra cứu các client_event_id đã tồn tại của device này để chống trùng
    client_ids = [
        item.client_event_id
        for item in request.events
        if item.client_event_id is not None
    ]
    existing_map: dict[str, int] = {}
    if client_ids:
        existing_rows = db.query(Event.client_event_id, Event.id).filter(
            Event.device_id == device.id,
            Event.client_event_id.in_(set(client_ids))
        ).all()
        existing_map = {
            cid: eid for cid, eid in existing_rows if cid is not None
        }

    # 4. Chèn từng event mới (dùng savepoint để an toàn nếu có request song song trùng)
    inserted_events: list[Event] = []
    seen_in_batch: set[str] = set()
    event_ids: list[int] = []
    acked_ids: list[str] = []
    acked_set: set[str] = set()
    skipped = 0

    def _mark_acked(cid_val: str | None):
        if cid_val is not None and cid_val not in acked_set:
            acked_set.add(cid_val)
            acked_ids.append(cid_val)

    for item in request.events:
        cid = item.client_event_id
        already_recorded = remember_event(db, item, request.purge_epoch)
        if cid is not None:
            if cid in existing_map:
                skipped += 1
                event_ids.append(existing_map[cid])
                _mark_acked(cid)
                continue
            if cid in seen_in_batch or already_recorded:
                skipped += 1
                _mark_acked(cid)
                continue

        try:
            with db.begin_nested():
                event = Event(**item.model_dump())
                db.add(event)
                db.flush()
            inserted_events.append(event)
            event_ids.append(event.id)
            if cid is not None:
                seen_in_batch.add(cid)
                existing_map[cid] = event.id
                _mark_acked(cid)
        except IntegrityError:
            skipped += 1
            if cid is not None:
                existing = db.query(Event.id).filter(
                    Event.device_id == device.id,
                    Event.client_event_id == cid
                ).first()
                if existing is not None:
                    existing_map[cid] = existing[0]
                    event_ids.append(existing[0])
                else:
                    raise
                _mark_acked(cid)
            else:
                raise

    db.commit()

    return {
        "received": len(request.events),
        "inserted": len(inserted_events),
        "skipped": skipped,
        "acked_ids": acked_ids,
        "event_ids": event_ids,
        "purge_epoch": request.purge_epoch
    }


@app.post("/auth/logout")
def logout(
    response: Response,
    auth_session: AuthSession = Depends(verify_csrf),
    db: Session = Depends(get_db)
):
    # 1. Thu hồi session trên server
    auth_session.revoked_at = datetime.now(timezone.utc)

    db.commit()

    # 2. Xóa cookie trên trình duyệt
    response.delete_cookie(
        key="session_id",
        httponly=True,
        secure=is_cookie_secure(),
        samesite="lax",
        path="/"
    )

    return {
        "message": "Đăng xuất thành công"
    }


@app.get("/auth/totp/status", response_model=TotpStatusResponse)
def get_totp_status(current_parent: Parent = Depends(get_current_parent)):
    return {
        "totp_enabled": bool(current_parent.totp_enabled),
        "message": "TOTP đang bật" if current_parent.totp_enabled else "TOTP chưa được bật",
    }


@app.post("/auth/totp/setup", response_model=TotpSetupResponse)
def setup_totp(
    response: Response,
    http_request: Request,
    current_parent: Parent = Depends(get_current_parent),
    auth_session: AuthSession = Depends(verify_csrf),
    db: Session = Depends(get_db),
):
    if current_parent.totp_enabled:
        raise HTTPException(status_code=400, detail="TOTP đã được bật trước đó")

    secret = generate_totp_secret()
    current_parent.totp_secret = protect_totp_secret(secret, current_parent.id)
    current_parent.totp_enabled = False

    db.add(Audit(
        actor_id=current_parent.id,
        action="SETUP_TOTP",
        target_type="parent",
        target_id=str(current_parent.id),
        ip_address=http_request.client.host if http_request.client else None,
        before_value=json.dumps({"totp_enabled": False}),
        after_value=json.dumps({"totp_enabled": False, "secret_provisioned": True}),
    ))
    db.commit()
    response.headers["Cache-Control"] = "no-store"

    return {
        "secret": secret,
        "otpauth_uri": build_otpauth_uri(current_parent.username, secret),
        "totp_enabled": False,
    }


@app.post("/auth/totp/enable", response_model=TotpStatusResponse)
def enable_totp(
    body: TotpCodeRequest,
    http_request: Request,
    current_parent: Parent = Depends(get_current_parent),
    auth_session: AuthSession = Depends(verify_csrf),
    db: Session = Depends(get_db),
):
    if current_parent.totp_enabled:
        raise HTTPException(status_code=400, detail="TOTP đã được bật trước đó")
    if not current_parent.totp_secret:
        raise HTTPException(status_code=400, detail="Chưa khởi tạo cấu hình TOTP, hãy gọi /auth/totp/setup trước")

    secret = unprotect_totp_secret(current_parent.totp_secret, current_parent.id)
    if not verify_totp_code(secret, body.otp_code):
        raise HTTPException(status_code=401, detail="Mã OTP không chính xác hoặc đã hết hạn")

    current_parent.totp_enabled = True
    db.add(Audit(
        actor_id=current_parent.id,
        action="ENABLE_TOTP",
        target_type="parent",
        target_id=str(current_parent.id),
        ip_address=http_request.client.host if http_request.client else None,
        before_value=json.dumps({"totp_enabled": False}),
        after_value=json.dumps({"totp_enabled": True}),
    ))
    db.commit()

    return {
        "totp_enabled": True,
        "message": "Đã bật xác thực 2 bước (TOTP) thành công",
    }


@app.post("/auth/totp/disable", response_model=TotpStatusResponse)
def disable_totp(
    body: TotpCodeRequest,
    http_request: Request,
    current_parent: Parent = Depends(get_current_parent),
    auth_session: AuthSession = Depends(verify_csrf),
    db: Session = Depends(get_db),
):
    if not current_parent.totp_enabled or not current_parent.totp_secret:
        raise HTTPException(status_code=400, detail="Tài khoản chưa bật TOTP")

    secret = unprotect_totp_secret(current_parent.totp_secret, current_parent.id)
    if not verify_totp_code(secret, body.otp_code):
        raise HTTPException(status_code=401, detail="Mã OTP không chính xác hoặc đã hết hạn")

    current_parent.totp_enabled = False
    current_parent.totp_secret = None
    db.add(Audit(
        actor_id=current_parent.id,
        action="DISABLE_TOTP",
        target_type="parent",
        target_id=str(current_parent.id),
        ip_address=http_request.client.host if http_request.client else None,
        before_value=json.dumps({"totp_enabled": True}),
        after_value=json.dumps({"totp_enabled": False}),
    ))
    db.commit()

    return {
        "totp_enabled": False,
        "message": "Đã tắt xác thực 2 bước (TOTP)",
    }


ENROLLMENT_EXPIRE_MINUTES = 10


def generate_enrollment_code():
    alphabet = string.ascii_uppercase + string.digits

    return ''.join(
        secrets.choice(alphabet)
        for _ in range(8)
    )


@app.post(
    "/enrollment-codes",
    status_code=201
)
def create_enrollment_code(
    request: EnrollmentCodeRequest,

    current_parent: Parent = Depends(get_current_parent),

    auth_session: AuthSession = Depends(verify_csrf),

    db: Session = Depends(get_db)
):
    # 1. Kiểm tra Child có thuộc Parent đang đăng nhập không
    child = db.query(Child).filter(
        Child.id == request.child_id,
        Child.parent_id == current_parent.id
    ).first()

    if child is None:
        raise HTTPException(
            status_code=404,
            detail="Không tìm thấy trẻ hoặc bạn không có quyền truy cập"
        )

    # 2. Sinh mã ngẫu nhiên
    code = generate_enrollment_code()

    now = datetime.now(timezone.utc)

    expires_at = now + timedelta(
        minutes=ENROLLMENT_EXPIRE_MINUTES
    )

    # 3. Chỉ lưu hash của mã
    enrollment = EnrollmentCode(
        code_hash=hash_token(code),
        parent_id=current_parent.id,
        child_id=child.id,
        created_at=now,
        expires_at=expires_at
    )

    db.add(enrollment)
    db.commit()

    # 4. Trả mã plaintext cho Parent
    return {
        "enrollment_code": code,
        "expires_at": expires_at
    }


@app.post("/devices/enroll", status_code=201)
def enroll_device(
    request: DeviceCreate,
    http_request: Request,
    response: Response,
    db: Session = Depends(get_db)
):
    master = command_master()
    if master is not None and http_request.url.scheme != "https":
        if (http_request.client is None or http_request.client.host not in ("127.0.0.1", "::1")
                or http_request.url.hostname not in ("127.0.0.1", "::1")):
            raise HTTPException(403, "Command key enrollment requires HTTPS outside loopback")
    now = datetime.now(timezone.utc)

    # 1. Tìm Enrollment Code bằng hash
    code_hash = hash_token(request.enrollment_code)

    enrollment = db.query(EnrollmentCode).filter(
        EnrollmentCode.code_hash == code_hash
    ).first()

    if enrollment is None:
        raise HTTPException(
            status_code=400,
            detail="Enrollment Code không hợp lệ"
        )

    # 2. Kiểm tra mã đã sử dụng chưa
    if enrollment.used_at is not None:
        raise HTTPException(
            status_code=400,
            detail="Enrollment Code đã được sử dụng"
        )

    # 3. Kiểm tra thời hạn
    if ensure_utc(enrollment.expires_at) <= now:
        raise HTTPException(
            status_code=400,
            detail="Enrollment Code đã hết hạn"
        )

    try:
        # 4. Đánh dấu mã đã sử dụng bằng UPDATE có điều kiện
        # Chỉ một request có thể sử dụng thành công.
        updated = db.query(EnrollmentCode).filter(
            EnrollmentCode.id == enrollment.id,
            EnrollmentCode.used_at.is_(None)
        ).update(
            {"used_at": now},
            synchronize_session=False
        )

        if updated != 1:
            raise HTTPException(
                status_code=409,
                detail="Enrollment Code đã được sử dụng"
            )

        # 5. Tìm thiết bị theo fingerprint
        device = db.query(Device).filter(
            Device.fingerprint == request.fingerprint
        ).first()

        if device is None:
            device = Device(
                fingerprint=request.fingerprint,
                device_name=request.device_name,
                status="offline"
            )

            db.add(device)
            db.flush()

        else:
            # Không cho phép tự ý chuyển thiết bị
            # đã ghép với Child khác sang Child hiện tại.
            existing_links = db.query(ChildDevice).filter(
                ChildDevice.device_id == device.id
            ).all()

            if any(
                link.child_id != enrollment.child_id
                for link in existing_links
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Thiết bị đã được ghép với trẻ khác"
                )

            device.device_name = request.device_name

        # 6. Tạo liên kết ChildDevice nếu chưa tồn tại
        child_device = db.query(ChildDevice).filter(
            ChildDevice.child_id == enrollment.child_id,
            ChildDevice.device_id == device.id
        ).first()

        if child_device is None:
            child_device = ChildDevice(
                child_id=enrollment.child_id,
                device_id=device.id
            )

            db.add(child_device)

        # 7. Ghi nhận Parent Consent
        consent = ParentConsent(
            parent_id=enrollment.parent_id,
            child_id=enrollment.child_id,
            device_id=device.id,
            consented_at=now
        )

        db.add(consent)

        # 8. Sinh Token và Secret
        access_token = create_access_token(device.id)

        refresh_token = secrets.token_urlsafe(48)

        device_secret = secrets.token_urlsafe(32)

        # 8.2. Hash trước khi lưu vào database
        refresh_token_hash = hash_token(refresh_token)
        device_secret_hash = hash_token(device_secret)

        # 9. Lưu hash vào Database
        credential = db.query(DeviceCredential).filter(
            DeviceCredential.device_id == device.id
        ).first()

        if credential is None:
            credential = DeviceCredential(
                device_id=device.id,
                refresh_token_hash=hash_token(refresh_token),
                device_secret_hash=hash_token(device_secret),
                refresh_expires_at=now + timedelta(
                    days=REFRESH_TOKEN_EXPIRE_DAYS
                )
            )

            db.add(credential)

        else:
            # Cấp lại credential khi ghép lại thiết bị
            credential.refresh_token_hash = hash_token(
                refresh_token
            )

            credential.device_secret_hash = hash_token(
                device_secret
            )

            credential.refresh_expires_at = (
                now + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS)
            )

            credential.revoked_at = None

        # 10. Commit tất cả trong một transaction
        db.commit()

        enrollment_response = {
            "message": "Ghép thiết bị thành công",

            "device_id": device.id,

            "child_id": enrollment.child_id,

            "access_token": access_token,

            "token_type": "Bearer",

            "expires_in": ACCESS_TOKEN_EXPIRE_SECONDS,

            "refresh_token": refresh_token,

            "refresh_expires_in": (
                REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60
            ),

            "device_secret": device_secret
        }
        if master is not None:
            enrollment_response["command_key"] = derive_command_key(master, device.id, device_secret_hash).hex()
        response.headers["Cache-Control"] = "no-store"
        return enrollment_response

    except HTTPException:
        db.rollback()
        raise

    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Không thể hoàn tất quá trình ghép thiết bị"
        )


@app.post("/devices/refresh")
def refresh_device_token(
    request: DeviceRefreshRequest,
    db: Session = Depends(get_db)
):
    now = datetime.now(timezone.utc)

    # 1. Hash Refresh Token nhận được
    received_hash = hash_token(request.refresh_token)

    # 2. Tìm credential
    credential = db.query(DeviceCredential).filter(
        DeviceCredential.refresh_token_hash == received_hash
    ).first()

    if credential is None:
        raise HTTPException(
            status_code=401,
            detail="Refresh Token không hợp lệ"
        )

    # 3. Kiểm tra đã bị thu hồi chưa
    if credential.revoked_at is not None:
        raise HTTPException(
            status_code=401,
            detail="Refresh Token đã bị thu hồi"
        )

    # 4. Kiểm tra thời hạn
    if ensure_utc(credential.refresh_expires_at) <= now:
        raise HTTPException(
            status_code=401,
            detail="Refresh Token đã hết hạn"
        )

    # 5. Kiểm tra thiết bị
    device = db.query(Device).filter(
        Device.id == credential.device_id
    ).first()

    if device is None:
        raise HTTPException(
            status_code=401,
            detail="Thiết bị không tồn tại"
        )

    # 6. Sinh Access Token mới
    access_token = create_access_token(device.id)

    # 7. Xoay vòng Refresh Token
    new_refresh_token = secrets.token_urlsafe(48)

    credential.refresh_token_hash = hash_token(
        new_refresh_token
    )

    credential.refresh_expires_at = (
        now + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS)
    )

    db.commit()

    return {
        "access_token": access_token,
        "token_type": "Bearer",
        "expires_in": ACCESS_TOKEN_EXPIRE_SECONDS,
        "refresh_token": new_refresh_token,
        "refresh_expires_in": (
            REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60
        )
    }

@app.post("/devices/heartbeat", response_model=HeartbeatResponse)
def device_heartbeat(
    request: HeartbeatRequest,
    device: Device = Depends(get_current_device),
    db: Session = Depends(get_db)
):
    now = datetime.now(timezone.utc)
    db.execute(text("BEGIN IMMEDIATE"))

    # 1. Cập nhật trạng thái và thời điểm hoạt động gần nhất
    device.status = request.status
    device.last_seen = now

    # 2. Tìm liên kết thiết bị -> trẻ
    child_device = db.query(ChildDevice).filter(
        ChildDevice.device_id == device.id
    ).first()

    latest_version = 0
    if child_device is not None:
        policy = db.query(Policy).filter(
            Policy.child_id == child_device.child_id
        ).first()
        # Nếu trẻ đã có policy thì lấy version hiện tại, chưa có thì báo 1 để Agent chủ động tải về
        latest_version = policy.version if policy is not None else 1

    if child_device and policy and request.policy_version == latest_version:
        if request.budget_usage is not None and json.loads(policy.content).get("app_budgets"):
            db.merge(BudgetSnapshot(device_id=device.id, child_id=child_device.child_id,
                                    version=latest_version, observed_at=now,
                                    usage=request.budget_usage.model_dump_json(exclude_none=True)))
        else:
            db.query(BudgetSnapshot).filter_by(device_id=device.id).delete()
    purge_child_id = child_device.child_id if child_device is not None else None
    if request.purge_child_id is not None:
        paired = db.query(ChildDevice.id).filter_by(device_id=device.id, child_id=request.purge_child_id).first()
        if paired is None:
            raise HTTPException(403, "Activity purge scope is not paired with this device")
        purge_child_id = request.purge_child_id
    local_purge = (request.purge_child_id, request.purge_epoch) if request.purge_child_id is not None else None
    commands_out = claim_due_commands(db, device.id, now, local_purge=local_purge)
    epoch, acked_epoch = 0, 0
    if purge_child_id is not None and latest_purge(db, purge_child_id) is not None:
        epoch, acked_epoch = purge_state(db, purge_child_id, device.id, device_purge_key_tag(db, device.id))
    db.commit()

    return {
        "server_time": now,
        "latest_policy_version": latest_version,
        "needs_policy_update": latest_version > request.policy_version,
        "pending_commands": commands_out,
        "purge_child_id": purge_child_id,
        "purge_epoch": epoch,
        "purge_acked_epoch": acked_epoch,
    }

@app.get("/devices/policy", response_model=PolicyDetailResponse, response_model_exclude_unset=True)
def get_device_policy(
    device: Device = Depends(get_current_device),
    db: Session = Depends(get_db)
):
    # 1. Tìm xem thiết bị này đang gắn với trẻ nào
    child_device = db.query(ChildDevice).filter(
        ChildDevice.device_id == device.id
    ).first()

    if child_device is None:
        raise HTTPException(
            status_code=404,
            detail="Thiết bị chưa được gắn với hồ sơ trẻ nào"
        )

    # 2. Lấy hoặc khởi tạo Policy cho trẻ đó
    policy = get_or_create_child_policy(child_device.child_id, db)

    # 3. Trả về đúng format PolicyDetailResponse
    return {
        "policy_id": policy.policy_id,
        "child_id": policy.child_id,
        "version": policy.version,
        "content": json.loads(policy.content),
        "signature": policy.signature
    }

@app.post("/devices/{device_id}/revoke")
async def revoke_device(
    device_id: int,
    http_request: Request,
    current_parent: Parent = Depends(get_current_parent),
    auth_session: AuthSession = Depends(verify_csrf),
    db: Session = Depends(get_db)
):
    # 1. Kiểm tra IDOR: device này có thuộc về một đứa con của current_parent không
    ownership = (
        db.query(ChildDevice)
        .join(Child, Child.id == ChildDevice.child_id)
        .filter(
            ChildDevice.device_id == device_id,
            Child.parent_id == current_parent.id
        )
        .first()
    )

    if ownership is None:
        raise HTTPException(
            status_code=404,
            detail="Không tìm thấy thiết bị hoặc bạn không có quyền truy cập"
        )

    # 2. Tìm credential và thu hồi
    credential = db.query(DeviceCredential).filter(
        DeviceCredential.device_id == device_id
    ).first()

    device = db.query(Device).filter(Device.id == device_id).first()

    if credential is None or device is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy thông tin thiết bị")

    if credential.revoked_at is not None:
        await ws_manager.close_device(device_id)
        return {"message": "Thiết bị đã được thu hồi trước đó"}

    now = datetime.now(timezone.utc)
    credential.revoked_at = now
    device.status = "offline"

    # 3. Ghi Audit Log
    audit_entry = Audit(
        actor_id=current_parent.id,
        action="REVOKE_DEVICE",
        target_type="device",
        target_id=str(device_id),
        ip_address=http_request.client.host if http_request.client else None,
        before_value="active",
        after_value="revoked"
    )
    db.add(audit_entry)
    db.commit()

    ws_closed = await ws_manager.close_device(device_id)

    return {
        "message": "Đã thu hồi quyền thiết bị thành công",
        "device_id": device_id,
        "ws_closed": ws_closed,
    }

class DeviceConnectionManager:
    def __init__(self):
        # Lưu kết nối WebSocket hiện tại của từng device_id
        self.active_devices: dict[int, WebSocket] = {}

    async def connect(self, device_id: int, websocket: WebSocket):
        await websocket.accept()
        # Nếu thiết bị reconnect trước khi socket cũ kịp đóng, đóng socket cũ để tránh rò rỉ
        old_ws = self.active_devices.get(device_id)
        if old_ws is not None and old_ws is not websocket:
            try:
                await old_ws.close(code=1000)
            except Exception:
                pass
        self.active_devices[device_id] = websocket

    def disconnect(self, device_id: int, websocket: WebSocket):
        # Chỉ xóa nếu đúng websocket hiện tại (tránh xóa nhầm kết nối mới vừa reconnect)
        if self.active_devices.get(device_id) is websocket:
            self.active_devices.pop(device_id, None)

    async def send_to_device(self, device_id: int, message: dict) -> bool:
        ws = self.active_devices.get(device_id)
        if ws is None:
            return False
        try:
            await ws.send_json(message)
            return True
        except Exception:
            self.disconnect(device_id, ws)
            return False

    async def close_device(
        self,
        device_id: int,
        code: int = 1008,
        reason: str = "Device revoked",
    ) -> bool:
        ws = self.active_devices.get(device_id)
        if ws is None:
            return False
        self.disconnect(device_id, ws)
        try:
            await ws.close(code=code, reason=reason)
        except Exception:
            pass
        return True


ws_manager = DeviceConnectionManager()

def authenticate_device_ws(websocket: WebSocket) -> int | None:
    # Ưu tiên lấy token từ query ?token=... hoặc header Authorization: Bearer ...
    token = websocket.query_params.get("token")
    if not token:
        auth_header = websocket.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()

    if not token:
        return None

    try:
        device_id = verify_access_token(token)
    except HTTPException:
        return None

    with SessionLocal() as db:
        device = db.query(Device).filter(Device.id == device_id).first()
        credential = db.query(DeviceCredential).filter(
            DeviceCredential.device_id == device_id
        ).first()
        if device is None or credential is None or credential.revoked_at is not None:
            return None

    return device_id


async def dispatch_device_commands(device_id: int) -> None:
    if device_id not in ws_manager.active_devices:
        return
    with SessionLocal() as db:
        db.execute(text("BEGIN IMMEDIATE"))
        messages = claim_due_commands(db, device_id, datetime.now(timezone.utc))
        db.commit()
    for message in messages:
        if not await ws_manager.send_to_device(device_id, message):
            break


@app.websocket("/ws/device")
async def device_websocket(websocket: WebSocket):
    device_id = authenticate_device_ws(websocket)
    if device_id is None:
        await websocket.close(code=1008)  # Policy Violation (chưa xác thực / token hết hạn)
        return

    await ws_manager.connect(device_id, websocket)

    try:
        while ws_manager.active_devices.get(device_id) is websocket:
            await dispatch_device_commands(device_id)
            try:
                raw = await asyncio.wait_for(websocket.receive_text(), timeout=1.0)
            except TimeoutError:
                continue
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                await websocket.send_json({"type": "error", "detail": "Invalid JSON"})
                continue
            if not isinstance(msg, dict):
                await websocket.send_json({"type": "error", "detail": "Expected a JSON object"})
                continue

            msg_type = msg.get("type")

            if msg_type == "ping":
                await websocket.send_json({
                    "type": "pong",
                    "server_time": datetime.now(timezone.utc).isoformat()
                })

            elif msg_type in ("ack", "nack"):
                try:
                    with SessionLocal() as db:
                        confirmation = record_command_result(db, device_id, msg)
                except HTTPException as error:
                    confirmation = {"type": "error", "detail": error.detail}
                await websocket.send_json(confirmation)

    except WebSocketDisconnect:
        pass
    finally:
        ws_manager.disconnect(device_id, websocket)


@app.post("/devices/commands/result")
def report_device_command_result(
    result: dict, device: Device = Depends(get_current_device), db: Session = Depends(get_db),
):
    return record_command_result(db, device.id, result)


async def push_device_command(
    db: Session,
    device_id: int,
    issued_by: int,
    command_type: str,
    payload_dict: dict
) -> DeviceCommand:
    cmd = queue_command(db, device_id, issued_by, command_type, payload_dict)
    db.commit()
    await dispatch_device_commands(device_id)
    db.refresh(cmd)
    return cmd

@app.post("/devices/{device_id}/commands", response_model=DeviceCommandResponse)
async def send_device_command(
    device_id: int,
    body: DeviceCommandCreate,
    http_request: Request,
    current_parent: Parent = Depends(get_current_parent),
    auth_session: AuthSession = Depends(verify_csrf),
    db: Session = Depends(get_db)
):
    # 1. Kiểm tra IDOR: device phải thuộc con của current_parent
    ownership = (
        db.query(ChildDevice)
        .join(Child, Child.id == ChildDevice.child_id)
        .filter(
            ChildDevice.device_id == device_id,
            Child.parent_id == current_parent.id
        )
        .first()
    )
    if ownership is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy thiết bị hoặc bạn không có quyền")

    device = db.query(Device).filter(Device.id == device_id).first()
    if device is None:
        raise HTTPException(status_code=404, detail="Thiết bị không tồn tại")

    payload_dict = {"minutes": body.minutes} if body.command_type == "add_time" else {}

    # 2. Ghi Audit trước khi commit lệnh
    audit_entry = Audit(
        actor_id=current_parent.id,
        action=f"DEVICE_COMMAND_{body.command_type.upper()}",
        target_type="device",
        target_id=str(device_id),
        ip_address=http_request.client.host if http_request.client else None,
        before_value=json.dumps({"device_status": device.status}),
        after_value=json.dumps({"command_type": body.command_type, "payload": payload_dict})
    )
    db.add(audit_entry)

    # 3. Lưu DeviceCommand và đẩy qua WebSocket (nếu online)
    return await push_device_command(
        db=db,
        device_id=device_id,
        issued_by=current_parent.id,
        command_type=body.command_type,
        payload_dict=payload_dict
    )

@app.post("/devices/requests", response_model=ChildRequestResponse, status_code=201)
def create_child_request(
    body: ChildRequestCreate,
    device: Device = Depends(get_current_device),
    db: Session = Depends(get_db),
    request_key: str | None = Header(
        default=None, alias="Idempotency-Key",
        pattern=r"^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$", max_length=36,
    ),
):
    try:
        # Serialize the idempotency check, rate limit, and writes on SQLite.
        db.execute(text("BEGIN IMMEDIATE"))
        request = _create_child_request(db, device.id, body, request_key)
        db.commit()
        return request
    except OperationalError as exc:
        db.rollback()
        raise HTTPException(503, "Child request storage unavailable", headers={"Retry-After": "5"}) from exc
    except Exception:
        db.rollback()
        raise


def _create_child_request(
    db: Session, device_id: int, body: ChildRequestCreate, request_key: str | None,
) -> ChildRequest:
    child_device = db.query(ChildDevice).filter(
        ChildDevice.device_id == device_id
    ).first()
    if child_device is None:
        raise HTTPException(status_code=404, detail="Thiết bị chưa được gắn với trẻ nào")

    child_id = child_device.child_id
    fields = {
        "requested_minutes": body.requested_minutes if body.request_type == "extra_time" else None,
        "target": body.target if body.request_type == "unblock_mistake" else None,
        "reason": body.reason,
    }
    payload_hash = hash_token(json.dumps(
        {"child_id": child_id, "request_type": body.request_type, **fields},
        sort_keys=True, separators=(",", ":"),
    ))
    if request_key is not None:
        receipt = db.get(ChildRequestReceipt, (device_id, request_key))
        if receipt is not None:
            original = db.get(ChildRequest, receipt.request_id)
            if receipt.payload_hash != payload_hash or original is None:
                raise HTTPException(409, "Request key already used")
            return original

    now = datetime.now(timezone.utc)
    if body.request_type == "extra_time":
        recent = db.query(ChildRequest.id).filter(
            ChildRequest.device_id == device_id,
            ChildRequest.request_type == "extra_time",
            ChildRequest.created_at > now - timedelta(minutes=1),
        ).limit(10).count()
        if recent >= 10:
            raise HTTPException(429, "Too many time requests", headers={"Retry-After": "60"})

    req = ChildRequest(
        child_id=child_id,
        device_id=device_id,
        request_type=body.request_type,
        **fields,
        status="pending",
        created_at=now,
    )
    db.add(req)
    db.flush()
    if request_key is not None:
        db.add(ChildRequestReceipt(
            device_id=device_id, request_key=request_key, request_id=req.id, payload_hash=payload_hash,
        ))
    if body.request_type == "extra_time":
        policy_id = db.query(Policy.policy_id).filter(Policy.child_id == child_id).scalar()
        db.add(Event(
            ts=now, device_id=device_id, child_id=child_id, type="unlock_request",
            subject="quota_daily", duration_sec=0, policy_id=policy_id,
        ))
    return req


def paginate_query(query, page: int, limit: int, item_schema=None) -> dict:
    """Chuẩn hóa phân trang (items, total, page, limit, total_pages)."""
    total = query.count()
    total_pages = (total + limit - 1) // limit if total > 0 else 0
    offset = (page - 1) * limit
    rows = query.offset(offset).limit(limit).all()
    items = (
        [item_schema.model_validate(row, from_attributes=True) for row in rows]
        if item_schema is not None
        else rows
    )
    return {
        "items": items,
        "total": total,
        "page": page,
        "limit": limit,
        "total_pages": total_pages,
    }


def fetch_child_policy_audits(
    child_id: int,
    db: Session,
    page: int = 1,
    limit: int = 20,
) -> dict:
    """Lấy lịch sử thay đổi Policy của trẻ (dùng chung cho Parent và Child-view)."""
    query = db.query(Audit).filter(
        Audit.target_type == "child_policy",
        Audit.target_id == str(child_id)
    ).order_by(
        Audit.created_at.desc(),
        Audit.id.desc()
    )
    return paginate_query(query, page=page, limit=limit, item_schema=AuditLogItem)


@app.get("/children/{child_id}/reports", response_model=ChildReportResponse)
def get_child_reports_for_parent(
    child_id: int,
    period: Literal["day", "week"] = Query(default="day"),
    target_date: date | None = Query(default=None, alias="date"),
    tz: str = Query(default=DEFAULT_TIMEZONE, alias="timezone"),
    current_parent: Parent = Depends(get_current_parent),
    db: Session = Depends(get_db)
):
    child = db.query(Child).filter(
        Child.id == child_id,
        Child.parent_id == current_parent.id
    ).first()
    if child is None:
        raise HTTPException(
            status_code=404,
            detail="Không tìm thấy trẻ hoặc bạn không có quyền truy cập"
        )

    try:
        return build_child_report(
            db=db,
            child_id=child_id,
            period=period,
            target_date=target_date,
            tz_name=tz,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.get("/devices/reports", response_model=ChildReportResponse)
def get_device_reports_for_child(
    period: Literal["day", "week"] = Query(default="day"),
    target_date: date | None = Query(default=None, alias="date"),
    tz: str = Query(default=DEFAULT_TIMEZONE, alias="timezone"),
    device: Device = Depends(get_current_device),
    db: Session = Depends(get_db)
):
    child_device = db.query(ChildDevice).filter(
        ChildDevice.device_id == device.id
    ).first()
    if child_device is None:
        raise HTTPException(
            status_code=404,
            detail="Thiết bị chưa được gắn với hồ sơ trẻ nào"
        )

    try:
        return build_child_report(
            db=db,
            child_id=child_device.child_id,
            period=period,
            target_date=target_date,
            tz_name=tz,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.get("/devices/audits", response_model=PaginatedResponse[AuditLogItem])
def get_device_audits_for_child(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    device: Device = Depends(get_current_device),
    db: Session = Depends(get_db)
):
    child_device = db.query(ChildDevice).filter(
        ChildDevice.device_id == device.id
    ).first()
    if child_device is None:
        raise HTTPException(
            status_code=404,
            detail="Thiết bị chưa được gắn với hồ sơ trẻ nào"
        )

    return fetch_child_policy_audits(child_device.child_id, db, page=page, limit=limit)


@app.get("/devices/requests", response_model=PaginatedResponse[ChildRequestResponse])
def list_device_requests(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    device: Device = Depends(get_current_device),
    db: Session = Depends(get_db)
):
    query = (
        db.query(ChildRequest)
        .filter(ChildRequest.device_id == device.id)
        .order_by(ChildRequest.created_at.desc(), ChildRequest.id.desc())
    )
    return paginate_query(query, page=page, limit=limit, item_schema=ChildRequestResponse)

@app.get("/children/{child_id}/requests", response_model=PaginatedResponse[ChildRequestResponse])
def list_child_requests_for_parent(
    child_id: int,
    status_filter: str | None = None,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    current_parent: Parent = Depends(get_current_parent),
    db: Session = Depends(get_db)
):
    child = db.query(Child).filter(
        Child.id == child_id,
        Child.parent_id == current_parent.id
    ).first()
    if child is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy trẻ hoặc bạn không có quyền")

    query = db.query(ChildRequest).filter(ChildRequest.child_id == child_id)
    if status_filter is not None:
        query = query.filter(ChildRequest.status == status_filter)

    query = query.order_by(ChildRequest.created_at.desc(), ChildRequest.id.desc())
    return paginate_query(query, page=page, limit=limit, item_schema=ChildRequestResponse)


@app.post("/requests/{request_id}/review", response_model=ChildRequestResponse)
async def review_child_request(
    request_id: int,
    body: ChildRequestReview,
    http_request: Request,
    current_parent: Parent = Depends(get_current_parent),
    auth_session: AuthSession = Depends(verify_csrf),
    db: Session = Depends(get_db)
):
    req = (
        db.query(ChildRequest)
        .join(Child, Child.id == ChildRequest.child_id)
        .filter(
            ChildRequest.id == request_id,
            Child.parent_id == current_parent.id
        )
        .first()
    )
    if req is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy yêu cầu hoặc bạn không có quyền")

    if req.status != "pending":
        raise HTTPException(status_code=400, detail="Yêu cầu này đã được xử lý trước đó")

    now = datetime.now(timezone.utc)
    before_val = json.dumps({"status": req.status})

    req.status = "approved" if body.decision == "approve" else "rejected"
    req.reviewed_by = current_parent.id
    req.review_note = body.review_note
    req.reviewed_at = now

    granted_minutes = None
    if req.status == "approved" and req.request_type == "extra_time":
        granted_minutes = body.granted_minutes or req.requested_minutes or 15

    after_val = json.dumps({
        "status": req.status,
        "granted_minutes": granted_minutes,
        "review_note": req.review_note
    }, ensure_ascii=False)

    db.add(Audit(
        actor_id=current_parent.id,
        action="APPROVE_CHILD_REQUEST" if req.status == "approved" else "REJECT_CHILD_REQUEST",
        target_type="child_request",
        target_id=str(req.id),
        ip_address=http_request.client.host if http_request.client else None,
        before_value=before_val,
        after_value=after_val
    ))
    # Nếu duyệt xin thêm giờ -> đẩy ngay lệnh add_time xuống thiết bị qua WebSocket
    if granted_minutes is not None:
        await push_device_command(
            db=db,
            device_id=req.device_id,
            issued_by=current_parent.id,
            command_type="add_time",
            payload_dict={"minutes": granted_minutes, "request_id": req.id}
        )
    else:
        db.commit()
    db.refresh(req)

    return req


@app.get("/children/{child_id}/events", response_model=PaginatedResponse[EventResponse])
def list_child_events_for_parent(
    child_id: int,
    event_type: str | None = None,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    current_parent: Parent = Depends(get_current_parent),
    db: Session = Depends(get_db)
):
    child = db.query(Child).filter(
        Child.id == child_id,
        Child.parent_id == current_parent.id
    ).first()
    if child is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy trẻ hoặc bạn không có quyền")

    query = db.query(Event).filter(Event.child_id == child_id)
    if event_type is not None:
        query = query.filter(Event.type == event_type)

    query = query.order_by(Event.ts.desc(), Event.id.desc())
    return paginate_query(query, page=page, limit=limit, item_schema=EventResponse)


@app.get("/devices/events", response_model=PaginatedResponse[EventResponse])
def list_device_events_for_child(
    event_type: str | None = None,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    device: Device = Depends(get_current_device),
    db: Session = Depends(get_db)
):
    child_device = db.query(ChildDevice).filter(
        ChildDevice.device_id == device.id
    ).first()
    if child_device is None:
        raise HTTPException(status_code=404, detail="Thiết bị chưa được gắn với hồ sơ trẻ nào")

    query = db.query(Event).filter(Event.child_id == child_device.child_id)
    if event_type is not None:
        query = query.filter(Event.type == event_type)

    query = query.order_by(Event.ts.desc(), Event.id.desc())
    return paginate_query(query, page=page, limit=limit, item_schema=EventResponse)


@app.delete("/children/{child_id}/data", status_code=202)
def purge_child_data(
    child_id: int,
    http_request: Request,
    request_key: str | None = Header(default=None, alias="Idempotency-Key", pattern=r"^[0-9a-fA-F-]{36}$"),
    current_parent: Parent = Depends(get_current_parent),
    auth_session: AuthSession = Depends(verify_csrf),
    db: Session = Depends(get_db),
):
    # Activity scope agreed for integration. ChildRequest is preserved.
    try:
        job, deleted_events = request_activity_purge(
            db, child_id, current_parent.id, request_key or str(uuid4()),
        )
        if deleted_events is not None:
            db.query(BudgetSnapshot).filter_by(child_id=child_id).delete()
            db.add(Audit(
                actor_id=current_parent.id, action="PURGE_CHILD_DATA",
                target_type="child", target_id=str(child_id),
                ip_address=http_request.client.host if http_request.client else None,
                before_value=json.dumps({"events": deleted_events}),
                after_value=json.dumps({"events": 0, "deleted_events": deleted_events}),
            ))
        result = activity_purge_progress(db, job)
        db.commit()
        return {**result, "deleted_events": deleted_events or 0, "deleted_requests": 0}
    except OperationalError as exc:
        db.rollback()
        raise HTTPException(503, "Activity purge storage unavailable", headers={"Retry-After": "5"}) from exc


def activity_purge_progress(db: Session, job: ActivityPurge) -> dict:
    pending = []
    for device_id in paired_device_ids(db, job.child_id):
        target = db.get(ActivityPurgeDevice, (job.child_id, device_id))
        if target is None or target.acked_epoch < job.purge_epoch:
            pending.append(device_id)
    return {
        "child_id": job.child_id,
        "purge_epoch": job.purge_epoch,
        "pending_device_ids": pending,
        "status": "pending" if pending else "complete",
    }


@app.get("/children/{child_id}/purges/ui", include_in_schema=False)
def activity_purge_page(child_id: int):
    return FileResponse(
        Path(__file__).resolve().parent / "templates" / "activity_purge.html",
        media_type="text/html",
        headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY"},
    )


@app.get("/children/{child_id}/purges/{purge_epoch}", summary="Trạng thái xóa dữ liệu hoạt động")
def get_activity_purge_progress(
    child_id: int,
    purge_epoch: int,
    current_parent: Parent = Depends(get_current_parent),
    db: Session = Depends(get_db),
):
    require_owned_child(db, child_id, current_parent.id)
    if not 1 <= purge_epoch <= MAX_COMMAND_ID:
        raise HTTPException(404, "Activity purge not found")
    job = db.get(ActivityPurge, (child_id, purge_epoch))
    if job is None:
        raise HTTPException(404, "Activity purge not found")
    return activity_purge_progress(db, job)



@app.get("/family", include_in_schema=False)
def family_dashboard(request: Request):
    # Same origin as login and policy APIs, no credentials in query strings.
    from dashboard.dashboard_app import home
    page = home(request, tab="family")
    page.headers["Cache-Control"] = "no-store"
    page.headers["X-Frame-Options"] = "DENY"
    return page


@app.get("/family/devices")
def family_devices(parent: Parent = Depends(get_current_parent), db: Session = Depends(get_db)):
    pairs = (db.query(Child, Device).join(ChildDevice, ChildDevice.child_id == Child.id)
             .join(Device, Device.id == ChildDevice.device_id).filter(Child.parent_id == parent.id))
    return {"items": [{"child_id": child.id, "child": child.display_name, "device_id": device.id,
                       "device": device.device_name} for child, device in pairs]}


def require_reward_pair(db, parent_id, child_id, device_id):
    require_owned_child(db, child_id, parent_id)
    if not db.query(ChildDevice).filter_by(child_id=child_id, device_id=device_id).first():
        raise HTTPException(404, "Thiết bị không thuộc hồ sơ này")


def reward_state(task, delivery):
    if task.command_id is None:
        return "submitted" if task.completed_at else "pending"
    if delivery and delivery.outcome == "acked":
        return "acked"
    if not delivery or delivery.outcome or ensure_utc(delivery.expires_at) <= datetime.now(timezone.utc):
        return "failed"
    return "approved"


def reward_rows(db, child_id, device_id):
    rows = (db.query(RewardTask, DeviceCommandDelivery)
            .outerjoin(DeviceCommandDelivery, RewardTask.command_id == DeviceCommandDelivery.command_id)
            .filter(RewardTask.child_id == child_id, RewardTask.device_id == device_id)
            .order_by(RewardTask.command_id.isnot(None), RewardTask.created_at.desc()).limit(50))
    return [{"id": t.id, "title": t.title, "reward_min": t.reward_min,
             "status": reward_state(t, delivery)} for t, delivery in rows]


@app.get("/children/{child_id}/devices/{device_id}/rewards")
def parent_rewards(child_id: int, device_id: int, parent: Parent = Depends(get_current_parent),
                   db: Session = Depends(get_db)):
    require_reward_pair(db, parent.id, child_id, device_id)
    snap = db.query(BudgetSnapshot).filter_by(child_id=child_id, device_id=device_id).first()
    return {"reward_tasks": reward_rows(db, child_id, device_id),
            "snapshot": None if not snap else {"version": snap.version, "usage": json.loads(snap.usage),
                                                "observed_at": ensure_utc(snap.observed_at)}}


@app.post("/children/{child_id}/devices/{device_id}/rewards", status_code=201)
def assign_reward(child_id: int, device_id: int, body: RewardCreate,
                  parent: Parent = Depends(get_current_parent), csrf: AuthSession = Depends(verify_csrf),
                  db: Session = Depends(get_db)):
    db.execute(text("BEGIN IMMEDIATE"))
    require_reward_pair(db, parent.id, child_id, device_id)
    if db.query(RewardTask).filter_by(child_id=child_id, device_id=device_id, command_id=None).count() >= 50:
        raise HTTPException(409, "Đã có 50 nhiệm vụ chưa duyệt")
    task_id = uuid4().hex
    db.add(RewardTask(id=task_id, child_id=child_id, device_id=device_id, title=body.title,
                      reward_min=body.reward_min, created_at=datetime.now(timezone.utc)))
    db.add(Audit(actor_id=parent.id, action="ASSIGN_REWARD", target_type="reward_task", target_id=task_id,
                 after_value=json.dumps({"device_id": device_id, "minutes": body.reward_min})))
    db.commit()
    return {"id": task_id}


@app.get("/devices/rewards")
def device_rewards(device: Device = Depends(get_current_device), db: Session = Depends(get_db)):
    pair = db.query(ChildDevice).filter_by(device_id=device.id).first()
    if not pair:
        raise HTTPException(404, "Thiết bị chưa ghép đôi")
    return {"reward_tasks": reward_rows(db, pair.child_id, device.id)}


@app.post("/devices/rewards/{task_id}/complete")
def complete_reward(task_id: str, device: Device = Depends(get_current_device), db: Session = Depends(get_db)):
    db.execute(text("BEGIN IMMEDIATE"))
    pair = db.query(ChildDevice).filter_by(device_id=device.id).first()
    task = db.get(RewardTask, task_id)
    if not task or not pair or task.device_id != device.id or task.child_id != pair.child_id:
        raise HTTPException(404, "Không tìm thấy nhiệm vụ")
    if not task.completed_at:
        task.completed_at = datetime.now(timezone.utc)
        db.commit()
    return {"id": task_id}


@app.post("/children/{child_id}/devices/{device_id}/rewards/{task_id}/approve")
async def approve_reward(child_id: int, device_id: int, task_id: str,
                         parent: Parent = Depends(get_current_parent), csrf: AuthSession = Depends(verify_csrf),
                         db: Session = Depends(get_db)):
    # The task, command, delivery and audit either commit together or roll back together.
    db.execute(text("BEGIN IMMEDIATE"))
    require_reward_pair(db, parent.id, child_id, device_id)
    task = db.query(RewardTask).filter_by(id=task_id, child_id=child_id, device_id=device_id).first()
    if not task:
        raise HTTPException(404, "Không tìm thấy nhiệm vụ")
    if not task.completed_at:
        raise HTTPException(409, "Trẻ chưa báo hoàn thành")
    if task.command_id is not None:
        return {"command_id": task.command_id}
    cmd = queue_command(db, device_id, parent.id, "add_time",
                        {"minutes": task.reward_min, "reward_id": task.id})
    task.command_id = command_id = cmd.id
    db.add(Audit(actor_id=parent.id, action="APPROVE_REWARD", target_type="reward_task", target_id=task.id,
                 after_value=json.dumps({"command_id": command_id, "minutes": task.reward_min})))
    db.commit()
    await dispatch_device_commands(device_id)
    return {"command_id": command_id}
