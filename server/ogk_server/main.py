from fastapi import (
    FastAPI, Depends, HTTPException, Response, Cookie, Header, Request, Query,
    BackgroundTasks, WebSocket, WebSocketDisconnect
)
from fastapi.responses import FileResponse, JSONResponse
from pathlib import Path
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
security_bearer = HTTPBearer(auto_error=False)
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session
from argon2 import PasswordHasher
import logging
import time
import threading
from collections import OrderedDict
from services.crypto_service import fingerprint_id, migrate_protected_fields
from models import AccountSecurity
from services import totp_service as otp

from command_delivery import (
    claim_due_commands, command_master, derive_command_key, device_purge_key_tag, queue_command, record_command_result,
)
from api.profile_erasure import describe_jobs, erase_profile, reserve_identity, tickets, token_digest
from pydantic import BaseModel, Field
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
    ActivityPurge, ActivityPurgeDevice, RewardTask, RewardEvidence, DetectedApp,
    DeviceCommandDelivery, BudgetSnapshot
)
from schemas import (
    ParentCreate, ChildCreate, EventTransport, EventBatchRequest, EventBatchResponse,
    EventResponse, PaginatedResponse,
    ParentLogin, EnrollmentCodeResponse,
    DeviceCreate, DeviceRefreshRequest, EnrollmentCodeRequest, PolicyDetailResponse,
    AuditLogItem, PolicyUpdateRequest, HeartbeatResponse, HeartbeatRequest,
    DeviceCommandCreate, DeviceCommandResponse,
    ChildRequestCreate, ChildRequestReview, ChildRequestResponse,
    ChildReportResponse, RewardCreate, RewardCompleteRequest,
    DetectedAppBatchRequest, DetectedAppResponse
)
from services.rate_limiter import SlidingWindowRateLimiter
from services.report_service import DEFAULT_TIMEZONE, build_child_report
from services.retention_service import DEFAULT_RETENTION_DAYS, purge_expired_activity_data

import asyncio
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone, timedelta
from typing import Literal
from argon2.exceptions import VerifyMismatchError

from uuid import UUID, uuid4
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
            logging.exception("Activity retention failed")


def _install_win_proactor_reset_filter(loop: asyncio.AbstractEventLoop):
    """BUG-04: Demote only benign WinError 10054 peer-reset noise during Proactor socket cleanup."""
    previous = loop.get_exception_handler()

    def _handler(target_loop: asyncio.AbstractEventLoop, context: dict) -> None:
        exc = context.get("exception")
        message = str(context.get("message") or "")
        transport = context.get("transport")
        if (
            isinstance(exc, ConnectionResetError)
            and getattr(exc, "winerror", None) == 10054
            and (
                "_ProactorBasePipeTransport" in repr(type(transport))
                or "connection_lost" in message
                or "call_connection_lost" in message
            )
        ):
            logging.getLogger("uvicorn.error").debug(
                "Client reset socket during cleanup (WinError 10054): %s", message or exc
            )
            return
        if previous is not None:
            previous(target_loop, context)
        else:
            target_loop.default_exception_handler(context)

    loop.set_exception_handler(_handler)
    return previous


@asynccontextmanager
async def lifespan(_app: FastAPI):
    policy_signing_key()
    migrate_protected_fields(engine)
    _run_retention_purge_once()

    loop = asyncio.get_running_loop()
    previous_handler = _install_win_proactor_reset_filter(loop)
    retention_task = asyncio.create_task(_daily_retention_loop())
    try:
        yield
    finally:
        retention_task.cancel()
        try:
            await retention_task
        except asyncio.CancelledError:
            pass
        loop.set_exception_handler(previous_handler)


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


AUTH_RATE_LIMIT_PATHS = {"/auth/login", "/devices/enroll", "/devices/refresh", "/auth/totp/setup", "/auth/totp/confirm", "/auth/totp/disable"}
AUTH_RATE_LIMIT_MAX_REQUESTS = int(os.environ.get("AUTH_RATE_LIMIT_MAX_REQUESTS", "20"))
AUTH_RATE_LIMIT_WINDOW_SECONDS = int(os.environ.get("AUTH_RATE_LIMIT_WINDOW_SECONDS", "60"))
auth_rate_limiter = SlidingWindowRateLimiter(
    max_requests=AUTH_RATE_LIMIT_MAX_REQUESTS,
    window_seconds=AUTH_RATE_LIMIT_WINDOW_SECONDS,
)


def is_cookie_secure(http_request: Request | None = None) -> bool:
    """Bật cờ Secure khi chạy HTTPS hoặc khi cấu hình COOKIE_SECURE=true/1."""
    if os.environ.get("COOKIE_SECURE", "").strip().lower() in {"1", "true", "yes", "on"}:
        return True
    return http_request is not None and http_request.url.scheme == "https"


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
    if os.getenv("OGK_REQUIRE_TLS") == "1" and request.url.scheme != "https":
        return JSONResponse(status_code=400, content={"detail":"HTTPS required"})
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
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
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


def ensure_reward_evidence_schema():
    """BUG-02: Migrate legacy single-PK reward_evidence(task_id PK) to multi-file reward_evidence(id PK) without data loss."""
    with engine.begin() as conn:
        columns = conn.execute(text("PRAGMA table_info(reward_evidence)")).fetchall()
        if not columns:
            return
        column_names = {row[1] for row in columns}
        if "id" in column_names:
            return
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            conn.exec_driver_sql("""
                CREATE TABLE reward_evidence_new (
                    id VARCHAR(32) NOT NULL PRIMARY KEY,
                    task_id VARCHAR(32) NOT NULL REFERENCES reward_tasks(id) ON DELETE CASCADE,
                    child_id INTEGER NOT NULL REFERENCES children(id) ON DELETE CASCADE,
                    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
                    original_filename TEXT NOT NULL,
                    stored_name VARCHAR(80) NOT NULL UNIQUE,
                    content_type VARCHAR(64) NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    sha256 VARCHAR(64) NOT NULL,
                    created_at DATETIME NOT NULL
                )
            """)
            old_rows = conn.exec_driver_sql(
                "SELECT task_id, child_id, device_id, original_filename, stored_name, "
                "content_type, size_bytes, sha256, created_at FROM reward_evidence"
            ).fetchall()
            for r in old_rows:
                conn.exec_driver_sql(
                    "INSERT INTO reward_evidence_new "
                    "(id, task_id, child_id, device_id, original_filename, stored_name, content_type, size_bytes, sha256, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (uuid4().hex, *r),
                )
            conn.exec_driver_sql("DROP TABLE reward_evidence")
            conn.exec_driver_sql("ALTER TABLE reward_evidence_new RENAME TO reward_evidence")
            conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_reward_evidence_task_id ON reward_evidence (task_id)")
            conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_reward_evidence_child_id ON reward_evidence (child_id)")
            conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_reward_evidence_device_id ON reward_evidence (device_id)")
        finally:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")


ensure_reward_evidence_schema()


migrate_activity_purge(engine)
with engine.begin() as conn:
    if "age" not in {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(children)")}:
        conn.exec_driver_sql("ALTER TABLE children ADD COLUMN age TEXT")
    if "erased" not in {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(child_requests)")}:
        conn.exec_driver_sql("ALTER TABLE child_requests ADD COLUMN erased INTEGER NOT NULL DEFAULT 0")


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

    account = db.get(AccountSecurity, parent.id)
    if account is not None and account.role not in ("parent", "admin"):
        raise HTTPException(403, "Parent role required")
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

def policy_signing_key() -> bytes:
    value = os.environ.get("POLICY_HMAC_SECRET", "")
    if not value.strip() or len(value.encode("utf-8")) < 32:
        raise RuntimeError("Configure POLICY_HMAC_SECRET with at least 32 UTF-8 bytes before starting Server")
    return value.encode("utf-8")


def canonicalize_json(data: dict) -> str:
    """Chuẩn hóa JSON: sắp xếp key và bỏ khoảng trắng thừa"""
    return json.dumps(data, sort_keys=True, separators=(',', ':'))

def sign_policy(content_dict: dict, version: int) -> str:
    """Ký HMAC-SHA256 trên chuỗi 'version:canonical_json'"""
    canonical_content = canonicalize_json(content_dict)
    payload_to_sign = f"{version}:{canonical_content}"
    
    return hmac.new(
        policy_signing_key(),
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

    if not db.query(ChildDevice).filter(ChildDevice.device_id == device.id).first():
        raise HTTPException(403, "Child-view requires an active pairing")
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
    db.execute(text("BEGIN IMMEDIATE"))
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
    background_tasks: BackgroundTasks,
    current_parent: Parent = Depends(get_current_parent),
    auth_session: AuthSession = Depends(verify_csrf),
    db: Session = Depends(get_db)
):
    return _save_policy(child_id, request, http_request, background_tasks, current_parent, db)


def _save_policy(child_id, request, http_request, background_tasks, current_parent, db, *, in_review=False):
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

    # A group approval already holds the write transaction.
    if not in_review:
        db.execute(text("BEGIN IMMEDIATE"))
    require_owned_child(db, child_id, current_parent.id)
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
        previous = json.loads(before_value)
        for field in ("daily_quota_overrides", "timezone"):
            if field not in request.content.model_fields_set:
                if field in previous:
                    new_content_dict[field] = previous[field]
                else:
                    new_content_dict.pop(field, None)
        from contracts.protected_apps import PROTECTED_NAMES
        protected_hashes = {row.sha256.lower() for row in db.query(DetectedApp).filter_by(child_id=child_id)
                            if row.sha256 and row.process_name.casefold() in PROTECTED_NAMES}
        selectors = [r for r in new_content_dict["app_rules"] if r.get("action") != "allow"]
        selectors.extend(app for budget in new_content_dict.get("app_budgets", []) for app in budget["apps"])
        for selector in selectors:
            if ((selector.get("process_name") or "").strip().casefold() in PROTECTED_NAMES
                    or (selector.get("sha256") or "").lower() in protected_hashes):
                raise HTTPException(422, "Không thể chặn hoặc đặt ngân sách cho thành phần hệ thống.")
        for rule in new_content_dict["app_rules"]:
            rule["set_by"] = f"parent:{current_parent.id}"
        for list_key in ("whitelist", "blacklist"):
            for rule in new_content_dict["dns_rules"].get(list_key, []):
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
        device_ids = tuple(db.scalars(select(ChildDevice.device_id).where(ChildDevice.child_id == child_id)))

        # 10. Lưu Policy và Audit trong cùng transaction
        db.commit()
        saved_at = time.monotonic()
        with _timing_lock:
            for target in device_ids:
                _policy_times[target, new_version] = saved_at
                if len(_policy_times) > 4096:
                    _policy_times.popitem(last=False)
        logging.getLogger("uvicorn.error").info("Policy saved version=%s targets=%s", new_version, len(device_ids))
        db.refresh(policy)
        background_tasks.add_task(notify_policy_changed, device_ids, new_version)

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

def derive_session_csrf(session_token_hash: str) -> str:
    """UX-05 / BUG-08: Deterministic session-bound CSRF token derived from server secret."""
    return hmac.new(
        policy_signing_key(),
        f"ogk-csrf-v1:{session_token_hash}".encode("ascii"),
        "sha256",
    ).hexdigest()


@app.get("/auth/session")
def get_auth_session(
    response: Response,
    auth_session: AuthSession = Depends(get_current_session),
    parent: Parent = Depends(get_current_parent),
    db: Session = Depends(get_db),
):
    """UX-05: Restore active parent session + CSRF token after browser F5/Ctrl+F5 reload."""
    response.headers["Cache-Control"] = "no-store"
    csrf_token = derive_session_csrf(auth_session.session_token_hash)
    expected_hash = hash_token(csrf_token)
    if not hmac.compare_digest(auth_session.csrf_token_hash, expected_hash):
        auth_session.csrf_token_hash = expected_hash
        db.commit()
    security = db.get(AccountSecurity, parent.id)
    return {
        "authenticated": True,
        "parent_id": parent.id,
        "username": parent.username,
        "totp_enabled": bool(security and security.secret),
        "csrf_token": csrf_token,
    }


@app.post("/auth/login")
def login(
    http_request: Request,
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
        security = db.get(AccountSecurity, parent.id)
        if security and security.secret:
            if not request.otp:
                raise HTTPException(401, "Cần mã Authenticator 6 chữ số")
            secret = otp.unprotect_totp_secret(security.secret, parent.id)
            step = int(time.time()) // 30
            matched = next((i for i in (step, step-1, step+1)
                            if otp.verify_totp_code(secret, request.otp, i*30, window=0)), None)
            if matched is None or db.query(AccountSecurity).filter(
                    AccountSecurity.parent_id == parent.id,
                    AccountSecurity.last_step < matched,
                    AccountSecurity.secret == security.secret
            ).update({"last_step": matched}, synchronize_session=False) != 1:
                raise VerifyMismatchError("Invalid or reused OTP")
        # Đăng nhập thành công

        # 1. Reset trạng thái chống brute-force
        parent.failed_attempts = 0
        parent.locked_until = None

        # 2. Tạo session ID và CSRF token gắn chặt với session
        session_id = secrets.token_urlsafe(32)
        session_token_hash = hash_token(session_id)
        csrf_token = derive_session_csrf(session_token_hash)

        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(
            seconds=SESSION_EXPIRE_SECONDS
        )

        # 3. Tạo bản ghi session
        auth_session = AuthSession(
            parent_id=parent.id,
            session_token_hash=session_token_hash,
            csrf_token_hash=hash_token(csrf_token),
            created_at=now,
            expires_at=expires_at
        )

        db.add(auth_session)

        # 4. Commit Parent và Session cùng nhau
        db.commit()

        # 5. Thiết lập cookie
        response.set_cookie(
            key="session_id",
            value=session_id,
            max_age=SESSION_EXPIRE_SECONDS,
            httponly=True,
            secure=is_cookie_secure(http_request),
            samesite="lax",
            path="/"
        )

        # 6. Trả CSRF token cho frontend
        return {
            "message": "Đăng nhập thành công",
            "parent_id": parent.id,
            "username": parent.username,
            "totp_enabled": bool(security and security.secret),
            "csrf_token": csrf_token
        }

        
    except VerifyMismatchError:

        parent.failed_attempts += 1

    # 7. Đạt giới hạn: khóa tài khoản 15 phút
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

    db.execute(text("BEGIN IMMEDIATE"))
    # 2. Tạo Child thuộc Parent đang đăng nhập
    child = Child(
        id=reserve_identity(db, Child),
        parent_id=current_parent.id,
        display_name=request.display_name, age=str(request.age) if request.age is not None else None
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
    request: EventTransport,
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

    db.execute(text("BEGIN IMMEDIATE"))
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

    db.execute(text("BEGIN IMMEDIATE"))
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
    http_request: Request,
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
        secure=is_cookie_secure(http_request),
        samesite="lax",
        path="/"
    )

    return {
        "message": "Đăng xuất thành công"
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
    db.execute(text("BEGIN IMMEDIATE"))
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

    db.execute(text("BEGIN IMMEDIATE"))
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
            Device.fingerprint == fingerprint_id(request.fingerprint)
        ).first()

        if device is None:
            device = Device(
                id=reserve_identity(db, Device),
                fingerprint=fingerprint_id(request.fingerprint),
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
    db.execute(text("BEGIN IMMEDIATE"))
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

    if not db.query(Device.id).filter_by(id=device.id).first():
        raise HTTPException(401, "Device no longer enrolled")
    # 1. Cập nhật trạng thái và thời điểm hoạt động gần nhất
    device.status = request.status
    device.last_seen = now
    record_device_telemetry(
        device.id,
        now=now,
        manual_locked=request.manual_locked,
        quota_used_sec=request.quota_used_sec,
        bonus_sec=request.bonus_sec,
        applied_policy_version=request.policy_version if request.policy_version > 0 else None,
    )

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
    db.execute(text("BEGIN IMMEDIATE"))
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
    db.execute(text("BEGIN IMMEDIATE"))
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
        "device_id": device_id, "ws_closed": ws_closed
    }

WS_IDLE_TIMEOUT_SECONDS = 30.0


class DeviceConnectionManager:
    def __init__(self):
        # Lưu kết nối WebSocket hiện tại của từng device_id
        self.active_devices: dict[int, WebSocket] = {}
        self.last_activity: dict[int, float] = {}
        self.last_activity_utc: dict[int, datetime] = {}

    async def connect(self, device_id: int, websocket: WebSocket):
        server_time = datetime.now(timezone.utc).isoformat()
        await websocket.accept(headers=[(b"x-ogk-server-time", server_time.encode("ascii"))])
        # Nếu thiết bị reconnect trước khi socket cũ kịp đóng, đóng socket cũ để tránh rò rỉ
        old_ws = self.active_devices.get(device_id)
        if old_ws is not None and old_ws is not websocket:
            try:
                await old_ws.close(code=1000)
            except Exception:
                pass
        self.active_devices[device_id] = websocket
        self.last_activity[device_id] = time.monotonic()
        self.last_activity_utc[device_id] = datetime.now(timezone.utc)

    def touch(self, device_id: int, websocket: WebSocket):
        if self.active_devices.get(device_id) is websocket:
            self.last_activity[device_id] = time.monotonic()
            self.last_activity_utc[device_id] = datetime.now(timezone.utc)

    def is_live(self, device_id: int) -> bool:
        if device_id not in self.active_devices:
            return False
        seen = self.last_activity.get(device_id)
        if seen is None:
            # Backwards-compat for unit tests injecting dummy sockets directly into active_devices.
            return True
        return (time.monotonic() - seen) <= WS_IDLE_TIMEOUT_SECONDS

    def disconnect(self, device_id: int, websocket: WebSocket):
        # Chỉ xóa nếu đúng websocket hiện tại (tránh xóa nhầm kết nối mới vừa reconnect)
        if self.active_devices.get(device_id) is websocket:
            self.active_devices.pop(device_id, None)
            self.last_activity.pop(device_id, None)
            self.last_activity_utc.pop(device_id, None)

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


# Single-process diagnostics only. Never use timing/telemetry as authorization or policy state.
_policy_times = OrderedDict()
_device_live: dict[int, dict] = {}
_timing_lock = threading.Lock()


def record_device_telemetry(
    device_id: int,
    *,
    now: datetime | None = None,
    applied_policy_version: int | None = None,
    policy_apply_ms: int | None = None,
    manual_locked: bool | None = None,
    quota_used_sec: int | None = None,
    bonus_sec: int | None = None,
) -> None:
    stamp = now or datetime.now(timezone.utc)
    with _timing_lock:
        entry = _device_live.setdefault(device_id, {
            "applied_policy_version": None,
            "policy_applied_at": None,
            "policy_apply_ms": None,
            "quota_used_sec": None,
            "bonus_sec": None,
            "telemetry_at": None,
            "telemetry_policy_version": None,
        })
        if applied_policy_version is not None:
            prev_ver = entry["applied_policy_version"]
            if prev_ver is None or applied_policy_version > prev_ver:
                entry["applied_policy_version"] = applied_policy_version
                entry["policy_applied_at"] = stamp
                if policy_apply_ms is not None:
                    entry["policy_apply_ms"] = policy_apply_ms
            elif applied_policy_version == prev_ver and policy_apply_ms is not None:
                entry["policy_apply_ms"] = policy_apply_ms
                entry["policy_applied_at"] = stamp
        if quota_used_sec is not None:
            entry["manual_locked"] = manual_locked
            entry["quota_used_sec"] = quota_used_sec
            entry["telemetry_at"] = stamp
            entry["telemetry_policy_version"] = applied_policy_version
        if bonus_sec is not None:
            entry["bonus_sec"] = bonus_sec


def get_device_telemetry(device_id: int) -> dict:
    with _timing_lock:
        entry = _device_live.get(device_id)
        return dict(entry) if entry is not None else {
            "applied_policy_version": None,
            "policy_applied_at": None,
            "policy_apply_ms": None,
            "quota_used_sec": None,
            "bonus_sec": None,
            "telemetry_at": None,
            "telemetry_policy_version": None,
        }


def policy_notice(websocket, version):
    notice = {"type": "policy_changed", "version": version}
    if websocket.headers.get("X-OGK-Apply-Timing") == "1":
        notice["measure_apply"] = True
    return notice


def measure_apply(device_id, version):
    if type(version) is not int:
        return
    with _timing_lock:
        saved = _policy_times.pop((device_id, version), None)
    latency = (time.monotonic() - saved) * 1000 if saved is not None else None
    record_device_telemetry(
        device_id,
        applied_policy_version=version,
        policy_apply_ms=round(latency) if latency is not None else None,
    )
    if latency is not None:
        logging.getLogger("uvicorn.error").info(
            "F4.04 device=%s version=%s save_to_receipt_ms=%.1f within_60s=%s",
            device_id, version, latency, latency <= 60000)


async def notify_policy_changed(device_ids: tuple[int, ...], version: int):
    for device_id in device_ids:
        websocket = ws_manager.active_devices.get(device_id)
        if websocket is not None and websocket.headers.get("X-OGK-Policy-Changed") == "1":
            await ws_manager.send_to_device(device_id, policy_notice(websocket, version))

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


async def dispatch_device_commands(device_id: int, *, immediate: bool = False) -> None:
    if device_id not in ws_manager.active_devices:
        return
    with SessionLocal() as db:
        db.execute(text("BEGIN IMMEDIATE"))
        messages = claim_due_commands(db, device_id, datetime.now(timezone.utc), immediate=immediate)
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
        # Flush any unacked commands queued before reconnect/reboot immediately.
        await dispatch_device_commands(device_id, immediate=True)
        first_iteration = True
        if websocket.headers.get("X-OGK-Policy-Changed") == "1":
            with SessionLocal() as db:
                version = db.scalar(select(Policy.version).join(
                    ChildDevice, ChildDevice.child_id == Policy.child_id,
                ).where(ChildDevice.device_id == device_id))
            if version is not None:
                await websocket.send_json(policy_notice(websocket, version))
        while ws_manager.active_devices.get(device_id) is websocket:
            if time.monotonic() - ws_manager.last_activity.get(device_id, 0.0) > WS_IDLE_TIMEOUT_SECONDS:
                logging.getLogger("uvicorn.error").info(
                    "WS idle timeout evicting stale socket device_id=%s", device_id,
                )
                try:
                    await websocket.close(code=1001, reason="Idle timeout")
                except Exception:
                    pass
                break
            with SessionLocal() as db:
                active = db.query(DeviceCredential.device_id).filter_by(device_id=device_id, revoked_at=None).first()
            if active is None:
                await websocket.close(code=1008)
                return
            if first_iteration:
                first_iteration = False
            else:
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

            ws_manager.touch(device_id, websocket)
            msg_type = msg.get("type")

            if msg_type == "ping":
                applied_ver = msg.get("applied_policy_version")
                if type(applied_ver) is int and applied_ver > 0:
                    record_device_telemetry(device_id, applied_policy_version=applied_ver)
                await websocket.send_json({
                    "type": "pong",
                    "server_time": datetime.now(timezone.utc).isoformat()
                })

            elif msg_type == "policy_applied" and websocket.headers.get("X-OGK-Apply-Timing") == "1":
                measure_apply(device_id, msg.get("version"))
            elif msg_type in ("ack", "nack"):
                try:
                    with SessionLocal() as db:
                        confirmation = record_command_result(db, device_id, msg)
                except HTTPException as error:
                    confirmation = {"type": "error", "detail": error.detail}
                await websocket.send_json(confirmation)

    except (WebSocketDisconnect, ConnectionResetError):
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
    db.execute(text("BEGIN IMMEDIATE"))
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
        "target": body.target,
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

    if body.request_type == "extra_time":
        existing_pending = db.query(ChildRequest.id).filter(
            ChildRequest.device_id == device_id,
            ChildRequest.request_type == "extra_time",
            ChildRequest.status == "pending",
            ChildRequest.erased == 0,
        ).first()
        if existing_pending is not None:
            raise HTTPException(
                status_code=409,
                detail={"code": "pending_time_request_exists", "message": "Phụ huynh chưa phê duyệt yêu cầu trước đó."},
            )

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
            subject=body.target or "quota_daily", duration_sec=0, policy_id=policy_id,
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


def child_display_timezone(db: Session, child_id: int) -> str:
    saved = db.query(Policy).filter_by(child_id=child_id).first()
    return json.loads(saved.content).get("timezone", DEFAULT_TIMEZONE) if saved else DEFAULT_TIMEZONE


@app.get("/children/{child_id}/reports", response_model=ChildReportResponse)
def get_child_reports_for_parent(
    child_id: int,
    period: Literal["day", "week"] = Query(default="day"),
    target_date: date | None = Query(default=None, alias="date"),
    tz: str | None = Query(default=None, alias="timezone"),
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
            tz_name=tz or child_display_timezone(db, child_id),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.get("/devices/reports", response_model=ChildReportResponse)
def get_device_reports_for_child(
    period: Literal["day", "week"] = Query(default="day"),
    target_date: date | None = Query(default=None, alias="date"),
    tz: str | None = Query(default=None, alias="timezone"),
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
            tz_name=tz or child_display_timezone(db, child_device.child_id),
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


from schemas import DeviceRequestsResponse


@app.get("/devices/requests", response_model=DeviceRequestsResponse)
def list_device_requests(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    device: Device = Depends(get_current_device),
    db: Session = Depends(get_db)
):
    query = (
        db.query(ChildRequest)
        .filter(ChildRequest.device_id == device.id, ChildRequest.erased == 0)
        .order_by(ChildRequest.created_at.desc(), ChildRequest.id.desc())
    )
    page_data = paginate_query(query, page=page, limit=limit, item_schema=ChildRequestResponse)
    pair = db.query(ChildDevice).filter_by(device_id=device.id).first()
    page_data["timezone"] = child_display_timezone(db, pair.child_id) if pair else DEFAULT_TIMEZONE
    page_data["has_pending_extra_time"] = (
        db.query(ChildRequest.id)
        .filter(
            ChildRequest.device_id == device.id,
            ChildRequest.request_type == "extra_time",
            ChildRequest.status == "pending",
            ChildRequest.erased == 0,
        )
        .first()
        is not None
    )
    return page_data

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

    query = db.query(ChildRequest).filter(ChildRequest.child_id == child_id, ChildRequest.erased == 0)
    if status_filter is not None:
        query = query.filter(ChildRequest.status == status_filter)

    query = query.order_by(ChildRequest.created_at.desc(), ChildRequest.id.desc())
    return paginate_query(query, page=page, limit=limit, item_schema=ChildRequestResponse)


_DNS_DATASET_CACHE: dict[str, dict] | None = None
_DNS_ALLOW_ACTIONS = frozenset({"allow", "quota_limited", "schedule_limited"})


def _load_dns_dataset() -> dict[str, dict]:
    global _DNS_DATASET_CACHE
    if _DNS_DATASET_CACHE is None:
        ds_path = Path(__file__).resolve().parents[2] / "data" / "classification" / "domains_classification.json"
        if ds_path.is_file():
            raw = json.loads(ds_path.read_text(encoding="utf-8"))
            _DNS_DATASET_CACHE = {
                str(item["domain"]).strip().lower().removesuffix("."): item
                for item in raw.get("items", [])
                if isinstance(item, dict) and item.get("domain")
            }
        else:
            _DNS_DATASET_CACHE = {}
    return _DNS_DATASET_CACHE


def _lookup_dns_dataset(domain: str) -> dict | None:
    dataset = _load_dns_dataset()
    candidate = domain.strip().lower().removesuffix(".")
    while candidate:
        hit = dataset.get(candidate)
        if hit is not None:
            return hit
        candidate = candidate.partition(".")[2]
    return None


def _normalize_unblock_domain(target: str) -> str | None:
    import re
    from urllib.parse import urlsplit
    text_val = target.strip()
    if not text_val:
        return None
    if "://" in text_val:
        parsed = urlsplit(text_val)
        text_val = parsed.hostname or ""
    else:
        text_val = text_val.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        if ":" in text_val and not text_val.startswith("["):
            text_val = text_val.split(":", 1)[0]
    text_val = text_val.strip().lower().removesuffix(".")
    if not text_val or "." not in text_val:
        return None
    try:
        ascii_dom = text_val.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    if len(ascii_dom) > 253 or not all(re.fullmatch(r"[a-z0-9_-]{1,63}", label) for label in ascii_dom.split(".")):
        return None
    return ascii_dom


def _apply_unblock_mistake_to_policy(db: Session, req: ChildRequest, parent_id: int) -> tuple[Policy, dict, bool]:
    """BUG-01: Update policy rules atomically when parent approves an unblock_mistake request."""
    import re
    policy = db.query(Policy).filter_by(child_id=req.child_id).first()
    if policy is None:
        raise HTTPException(404, "Policy của trẻ chưa tồn tại")
    content = json.loads(policy.content)
    raw_target = (req.target or "").strip()
    if not raw_target:
        return policy, content, False
    low_target = raw_target.casefold()
    is_sha = bool(re.fullmatch(r"[0-9a-f]{64}", low_target))
    is_exe = low_target.endswith(".exe")
    if is_exe or is_sha:
        app_rules = list(content.get("app_rules") or [])
        target_hashes: set[str] = {low_target} if is_sha else set()
        if is_exe:
            for row in db.query(DetectedApp).filter_by(device_id=req.device_id, child_id=req.child_id).all():
                if row.sha256 and row.process_name.casefold() == low_target:
                    target_hashes.add(row.sha256.lower())
        filtered = []
        changed = False
        for rule in app_rules:
            if (rule.get("action") or "block") != "block":
                filtered.append(rule)
                continue
            r_proc = (rule.get("process_name") or "").strip().casefold()
            r_sha = (rule.get("sha256") or "").strip().lower()
            if (is_exe and r_proc == low_target) or (r_sha and r_sha in target_hashes):
                changed = True
                continue
            filtered.append(rule)
        content["app_rules"] = filtered
        return policy, content, changed

    norm_domain = _normalize_unblock_domain(raw_target)
    if norm_domain is None:
        raise HTTPException(422, "Tên miền yêu cầu mở chặn không hợp lệ.")
    ds_hit = _lookup_dns_dataset(norm_domain)
    if ds_hit is not None and ds_hit.get("default_action_6_11") == "block_doh":
        raise HTTPException(409, "Không thể mở chặn điểm cuối DoH bảo vệ bộ lọc DNS.")

    dns_rules = dict(content.get("dns_rules") or {})
    whitelist = list(dns_rules.get("whitelist") or [])
    blacklist = list(dns_rules.get("blacklist") or [])
    remove_domains = {norm_domain}
    if norm_domain.startswith("www.") and norm_domain.count(".") >= 2:
        remove_domains.add(norm_domain[4:])

    new_blacklist = [r for r in blacklist if str(r.get("domain") or "").strip().lower().removesuffix(".") not in remove_domains]
    changed = len(new_blacklist) != len(blacklist)

    # Check if still blocked by a broader parent blacklist entry or by the default dataset.
    still_blacklisted = any(
        norm_domain == bd or norm_domain.endswith("." + bd)
        for r in new_blacklist
        if (bd := str(r.get("domain") or "").strip().lower().removesuffix("."))
    )
    still_dataset_blocked = ds_hit is not None and ds_hit.get("default_action_6_11") not in _DNS_ALLOW_ACTIONS
    already_whitelisted = any(
        norm_domain == wd or norm_domain.endswith("." + wd)
        for r in whitelist
        if (wd := str(r.get("domain") or "").strip().lower().removesuffix("."))
    )
    if (still_blacklisted or still_dataset_blocked) and not already_whitelisted:
        if len(whitelist) >= 256:
            raise HTTPException(409, "Danh sách cho phép đã đạt tối đa 256 mục.")
        whitelist.append({
            "domain": norm_domain,
            "rule_id": str(uuid4()),
            "set_by": f"parent:{parent_id}",
        })
        changed = True

    dns_rules["whitelist"] = whitelist
    dns_rules["blacklist"] = new_blacklist
    dns_rules.setdefault("safesearch", True)
    content["dns_rules"] = dns_rules
    return policy, content, changed


@app.post("/requests/{request_id}/review", response_model=ChildRequestResponse)
async def review_child_request(
    background_tasks: BackgroundTasks,
    request_id: int,
    body: ChildRequestReview,
    http_request: Request,
    current_parent: Parent = Depends(get_current_parent),
    auth_session: AuthSession = Depends(verify_csrf),
    db: Session = Depends(get_db)
):
    db.execute(text("BEGIN IMMEDIATE"))
    req = (
        db.query(ChildRequest)
        .join(Child, Child.id == ChildRequest.child_id)
        .filter(
            ChildRequest.id == request_id, ChildRequest.erased == 0,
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
        if req.target in ("budget_game", "budget_study") and "granted_minutes" not in body.model_fields_set:
            granted_minutes = req.requested_minutes or 15

    after_val = json.dumps({
        "status": req.status,
        "granted_minutes": granted_minutes,
        "has_review_note": bool(req.review_note)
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
    if granted_minutes is not None and req.target in ("budget_game", "budget_study"):
        if not body.confirm_daily_budget:
            raise HTTPException(409, "Cần xác nhận thay đổi ngân sách hằng ngày của nhóm.")
        policy = db.query(Policy).filter_by(child_id=req.child_id).first()
        content = json.loads(policy.content) if policy else {}
        group = next((g for g in content.get("app_budgets", []) if g["group_id"] == req.target[7:]), None)
        if not group or group["limit_minutes"] is None or group["limit_minutes"] + granted_minutes > 1440:
            raise HTTPException(409, "Nhóm đã thay đổi hoặc vượt giới hạn 1440 phút.")
        group["limit_minutes"] += granted_minutes
        _save_policy(req.child_id, PolicyUpdateRequest(content=content, expected_version=policy.version),
                     http_request, background_tasks, current_parent, db, in_review=True)
    elif req.status == "approved" and req.request_type == "unblock_mistake":
        policy, content, changed = _apply_unblock_mistake_to_policy(db, req, current_parent.id)
        if changed:
            _save_policy(req.child_id, PolicyUpdateRequest(content=content, expected_version=policy.version),
                         http_request, background_tasks, current_parent, db, in_review=True)
        else:
            db.commit()
    elif granted_minutes is not None:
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
    background_tasks: BackgroundTasks,
    include_requests: bool = False,
    request_key: str | None = Header(default=None, alias="Idempotency-Key", pattern=r"^[0-9a-fA-F-]{36}$"),
    current_parent: Parent = Depends(get_current_parent),
    auth_session: AuthSession = Depends(verify_csrf),
    db: Session = Depends(get_db),
):
    # Legacy clients erase activity only. Dashboard includes messages explicitly.
    evidence_files: list[str] = []
    try:
        erased = 0
        job, deleted_events = request_activity_purge(
            db, child_id, current_parent.id, request_key or str(uuid4()),
        )
        if deleted_events is not None:
            db.query(BudgetSnapshot).filter_by(child_id=child_id).delete()
            db.query(DetectedApp).filter_by(child_id=child_id).delete()
            if include_requests:
                from services.retention_service import erase_requests
                erased = erase_requests(db, ChildRequest.child_id == child_id, ChildRequest)
                evidence_files = list(db.scalars(
                    select(RewardEvidence.stored_name).where(RewardEvidence.child_id == child_id)
                ))
                db.query(RewardEvidence).filter_by(child_id=child_id).delete()
            db.add(Audit(
                actor_id=current_parent.id, action="PURGE_CHILD_DATA",
                target_type="child", target_id=str(child_id),
                ip_address=http_request.client.host if http_request.client else None,
                before_value=json.dumps({"events": deleted_events}),
                after_value=json.dumps({"events": 0, "deleted_events": deleted_events}),
            ))
        result = activity_purge_progress(db, job)
        pending_ids = list(result["pending_device_ids"])
        db.commit()
    except OperationalError as exc:
        db.rollback()
        raise HTTPException(503, "Activity purge storage unavailable", headers={"Retry-After": "5"}) from exc
    for stored_name in evidence_files:
        _remove_evidence_file(stored_name)
    for device_id in pending_ids:
        background_tasks.add_task(dispatch_device_commands, device_id, immediate=True)
    return {**result, "deleted_events": deleted_events or 0, "deleted_requests": erased}


def activity_purge_progress(db: Session, job: ActivityPurge) -> dict:
    pending = []
    pending_devices = []
    for device_id in paired_device_ids(db, job.child_id):
        target = db.get(ActivityPurgeDevice, (job.child_id, device_id))
        if target is None or target.acked_epoch < job.purge_epoch:
            pending.append(device_id)
            dev = db.get(Device, device_id)
            pending_devices.append({
                "id": device_id,
                "device_name": dev.device_name if dev is not None else f"Thiết bị #{device_id}",
            })
    return {
        "child_id": job.child_id,
        "purge_epoch": job.purge_epoch,
        "pending_device_ids": pending,
        "pending_devices": pending_devices,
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
def family_dashboard():
    return FileResponse(Path(__file__).resolve().parent / "templates/family.html", headers={
        "Cache-Control": "no-store",
        "X-Frame-Options": "DENY",
        "Content-Security-Policy": "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    })


@app.get("/family/assets/{name}", include_in_schema=False)
def family_assets(name: str):
    assets = {"family.js": "js/family.js", "family.css": "css/family.css"}
    if name not in assets:
        raise HTTPException(404)
    return FileResponse(Path(__file__).resolve().parent / "static" / assets[name],
                        media_type="text/javascript" if name.endswith(".js") else "text/css",
                        headers={"Cache-Control": "no-cache"})


class ProfileErasureToken(BaseModel):
    token: str = Field(pattern=r"^[0-9a-f]{64}$")


@app.delete("/children/{child_id}/profile", status_code=202)
def delete_child_profile(
    child_id: int,
    request_id: UUID = Header(alias="Idempotency-Key"),
    parent: Parent = Depends(get_current_parent),
    session: AuthSession = Depends(verify_csrf),
    db: Session = Depends(get_db),
):
    try:
        return erase_profile(db, child_id, parent.id, str(request_id))
    except OperationalError as exc:
        db.rollback()
        raise HTTPException(503, "Không thể xóa hồ sơ lúc này", headers={"Retry-After": "5"}) from exc


@app.get("/family/profile-erasures")
def list_profile_erasures(parent: Parent = Depends(get_current_parent), db: Session = Depends(get_db)):
    return {"items": describe_jobs(db, parent.id)}


@app.post("/devices/profile-erasure/check")
def check_profile_erasure(body: ProfileErasureToken, request: Request, db: Session = Depends(get_db)):
    if request.url.scheme != "https":
        raise HTTPException(400, "HTTPS required")
    pending = db.scalar(select(tickets.c.digest).where(tickets.c.digest == token_digest(body.token)))
    return {"erase": pending is not None}


@app.post("/devices/profile-erasure/ack")
def ack_profile_erasure(body: ProfileErasureToken, request: Request, db: Session = Depends(get_db)):
    if request.url.scheme != "https":
        raise HTTPException(400, "HTTPS required")
    db.execute(text("PRAGMA secure_delete = ON"))
    db.execute(tickets.delete().where(tickets.c.digest == token_digest(body.token)))
    db.commit()
    return {"accepted": True}


@app.get("/family/devices")
def family_devices(parent: Parent = Depends(get_current_parent), db: Session = Depends(get_db)):
    pairs = (db.query(Child, Device).join(ChildDevice, ChildDevice.child_id == Child.id)
             .join(Device, Device.id == ChildDevice.device_id)
             .join(DeviceCredential, DeviceCredential.device_id == Device.id)
             .filter(Child.parent_id == parent.id, DeviceCredential.revoked_at.is_(None)))
    children = db.query(Child).filter_by(parent_id=parent.id).order_by(Child.id)
    now_utc = datetime.now(timezone.utc)
    items = []
    for child, device in pairs:
        ws_live = ws_manager.is_live(device.id)
        last_seen_utc = ensure_utc(device.last_seen) if device.last_seen else None
        heartbeat_fresh = (
            last_seen_utc is not None
            and (now_utc - last_seen_utc).total_seconds() <= 90
        )
        ws_seen = ws_manager.last_activity_utc.get(device.id)
        live = get_device_telemetry(device.id)
        manual = live.get("manual_locked") if heartbeat_fresh else None
        latest = (db.query(DeviceCommand, DeviceCommandDelivery)
                  .outerjoin(DeviceCommandDelivery, DeviceCommandDelivery.command_id == DeviceCommand.id)
                  .filter(DeviceCommand.device_id == device.id, DeviceCommand.command_type.in_(("lock", "unlock")))
                  .order_by(DeviceCommand.id.desc()).first())
        pending = False
        if latest:
            cmd, delivery = latest
            outcome = (delivery.outcome if delivery else None) or cmd.status
            pending = outcome in ("pending", "delivered") and (
                delivery is None or ensure_utc(delivery.expires_at) > now_utc)
            if (outcome == "acked" and cmd.acked_at and heartbeat_fresh and
                    live["telemetry_at"] and ensure_utc(cmd.acked_at) >= ensure_utc(live["telemetry_at"])):
                manual = cmd.command_type == "lock"
        items.append({
            "manual_locked": manual, "manual_pending": pending,
            "child_id": child.id,
            "child": child.display_name,
            "device_id": device.id,
            "device": device.device_name,
            "age": child.age,
            "status": device.status,
            "last_seen": last_seen_utc,
            "connected": ws_live,
            "ws_connected": ws_live,
            "ws_last_activity": ws_seen,
            "agent_active": ws_live or heartbeat_fresh,
            "applied_policy_version": live["applied_policy_version"],
            "policy_applied_at": live["policy_applied_at"],
            "policy_apply_ms": live["policy_apply_ms"],
            "quota_used_sec": live["quota_used_sec"],
            "bonus_sec": live["bonus_sec"],
            "telemetry_at": live["telemetry_at"],
            "telemetry_policy_version": live["telemetry_policy_version"],
        })
    return {"children": [{"id": child.id, "name": child.display_name, "age": child.age} for child in children],
            "items": items}


@app.get("/family/commands/{command_id}")
def family_command(command_id: int, parent=Depends(get_current_parent), db: Session = Depends(get_db)):
    row = (db.query(DeviceCommand, DeviceCommandDelivery)
           .join(ChildDevice, ChildDevice.device_id == DeviceCommand.device_id)
           .join(Child, Child.id == ChildDevice.child_id)
           .outerjoin(DeviceCommandDelivery, DeviceCommandDelivery.command_id == DeviceCommand.id)
           .filter(Child.parent_id == parent.id, DeviceCommand.issued_by == parent.id,
                   DeviceCommand.id == command_id).first())
    if not row:
        raise HTTPException(404, "Không tìm thấy lệnh")
    cmd, delivery = row
    status = (delivery.outcome if delivery else None) or cmd.status
    if delivery and not delivery.outcome and ensure_utc(delivery.expires_at) <= datetime.now(timezone.utc):
        status = "expired"
    created = ensure_utc(cmd.created_at)
    delivered = ensure_utc(cmd.delivered_at) if cmd.delivered_at else None
    acked = ensure_utc(cmd.acked_at) if cmd.acked_at else None
    ack_ms = round((acked - created).total_seconds() * 1000) if acked is not None else None
    delivery_ms = round((delivered - created).total_seconds() * 1000) if delivered is not None else None
    exec_ms = round((acked - delivered).total_seconds() * 1000) if (acked is not None and delivered is not None) else None
    return {
        "id": cmd.id,
        "status": status,
        "ack_ms": ack_ms,
        "delivery_ms": delivery_ms,
        "exec_ms": exec_ms,
        "attempts": delivery.attempts if delivery else 0,
        "reason": delivery.reason if delivery else None,
    }


_MAX_EVIDENCE_BYTES = 5 * 1024 * 1024
_MAX_EVIDENCE_FILES = 5
_MAX_DETECTED_APPS_PER_DEVICE = 200


def evidence_storage_dir() -> Path:
    return Path("ogk_uploads/rewards").resolve()


def _remove_evidence_file(stored_name: str | None) -> None:
    if not stored_name:
        return
    try:
        root = evidence_storage_dir()
        candidate = (root / stored_name).resolve()
        if candidate.parent == root:
            candidate.unlink(missing_ok=True)
    except OSError:
        pass


def validate_evidence_bytes(raw: bytes, filename: str) -> tuple[str, str, str]:
    """FEAT-02: Validate content type by magic bytes only and sanitize display filename."""
    import re
    if not 1 <= len(raw) <= _MAX_EVIDENCE_BYTES:
        raise HTTPException(422, "Tệp minh chứng phải có dung lượng từ 1 byte đến 5 MB.")
    if raw.startswith(b"\xff\xd8\xff"):
        content_type, ext = "image/jpeg", ".jpg"
    elif raw.startswith(b"\x89PNG\r\n\x1a\n"):
        content_type, ext = "image/png", ".png"
    elif raw.startswith(b"%PDF-"):
        content_type, ext = "application/pdf", ".pdf"
    else:
        raise HTTPException(422, "Chỉ chấp nhận tệp JPG, PNG hoặc PDF hợp lệ.")
    base_name = filename.replace("\\", "/").split("/")[-1]
    clean_name = re.sub(r'[\x00-\x1f\x7f"<>|:*?]', "_", base_name).strip(" .")[:120]
    if not clean_name:
        clean_name = f"minh-chung{ext}"
    return content_type, ext, clean_name


@app.post("/devices/apps/detected")
def report_detected_apps(
    body: DetectedAppBatchRequest,
    device: Device = Depends(get_current_device),
    db: Session = Depends(get_db),
):
    """FEAT-01: Upsert minimal metadata of applications used on a child's device."""
    pair = db.query(ChildDevice).filter_by(device_id=device.id).first()
    if not pair:
        raise HTTPException(404, "Thiết bị chưa ghép đôi")
    now = datetime.now(timezone.utc)
    db.execute(text("BEGIN IMMEDIATE"))
    purge = latest_purge(db, pair.child_id)
    upserted = 0
    for item in body.apps:
        seen_at = ensure_utc(item.last_seen_at) if item.last_seen_at else now
        if purge is not None and seen_at <= ensure_utc(purge.created_at):
            # Ignore pre-Purge discovery batches delayed by offline/retry delivery.
            continue
        existing = (
            db.query(DetectedApp)
            .filter(
                DetectedApp.device_id == device.id,
                DetectedApp.process_name == item.process_name,
                DetectedApp.sha256 == item.sha256 if item.sha256 is not None else DetectedApp.sha256.is_(None),
            )
            .first()
        )
        if existing is not None:
            if item.sha256 is not None:
                db.query(DetectedApp).filter(
                    DetectedApp.device_id == device.id,
                    DetectedApp.process_name == item.process_name,
                    DetectedApp.sha256.is_(None),
                ).delete(synchronize_session=False)
            existing.display_name = item.display_name.strip()[:120]
            if seen_at > ensure_utc(existing.last_seen_at):
                existing.last_seen_at = seen_at
            upserted += 1
            continue
        if item.sha256 is None:
            # A delayed hash-pending upload must not recreate an older duplicate.
            verified = db.query(DetectedApp).filter(
                DetectedApp.device_id == device.id,
                DetectedApp.process_name == item.process_name,
                DetectedApp.sha256.is_not(None),
                DetectedApp.last_seen_at >= seen_at,
            ).first()
            if verified is not None:
                upserted += 1
                continue
        if item.sha256 is not None:
            # Upgrade any prior hash-pending row for the same process basename.
            pending = (
                db.query(DetectedApp)
                .filter(
                    DetectedApp.device_id == device.id,
                    DetectedApp.process_name == item.process_name,
                    DetectedApp.sha256.is_(None),
                )
                .first()
            )
            if pending is not None:
                pending.sha256 = item.sha256
                pending.display_name = item.display_name.strip()[:120]
                if seen_at > ensure_utc(pending.last_seen_at):
                    pending.last_seen_at = seen_at
                upserted += 1
                continue
        db.add(DetectedApp(
            child_id=pair.child_id,
            device_id=device.id,
            process_name=item.process_name,
            display_name=item.display_name.strip()[:120],
            sha256=item.sha256,
            first_seen_at=seen_at,
            last_seen_at=seen_at,
        ))
        upserted += 1
    db.flush()
    overflow = (
        db.query(DetectedApp.id)
        .filter_by(device_id=device.id)
        .order_by(DetectedApp.last_seen_at.desc(), DetectedApp.id.desc())
        .offset(_MAX_DETECTED_APPS_PER_DEVICE)
        .all()
    )
    if overflow:
        db.query(DetectedApp).filter(DetectedApp.id.in_([row[0] for row in overflow])).delete(synchronize_session=False)
    db.commit()
    return {"accepted": upserted}


@app.get("/children/{child_id}/detected-apps")
def list_detected_apps(
    child_id: int,
    device_id: int | None = None,
    parent: Parent = Depends(get_current_parent),
    db: Session = Depends(get_db),
):
    """FEAT-01: Parent-facing detected app list scoped strictly to the owned child profile."""
    require_owned_child(db, child_id, parent.id)
    query = (
        db.query(DetectedApp, Device)
        .join(Device, Device.id == DetectedApp.device_id)
        .filter(DetectedApp.child_id == child_id)
    )
    if device_id is not None:
        query = query.filter(DetectedApp.device_id == device_id)
    rows = query.order_by(DetectedApp.first_seen_at.asc(), DetectedApp.id.asc()).limit(200).all()
    items = []
    seen_names: set[str] = set()
    from contracts.app_names import APP_FRIENDLY_NAMES, friendly_app_name
    from contracts.protected_apps import BACKGROUND_HELPER_NAMES, PROTECTED_NAMES
    grouped: dict[tuple[int, str], list[tuple[DetectedApp, Device]]] = {}
    ungrouped: list[tuple[DetectedApp, Device]] = []
    for app_row, dev in rows:
        low_proc = app_row.process_name.casefold()
        if low_proc in PROTECTED_NAMES:
            continue
        if app_row.sha256:
            grouped.setdefault((dev.id, app_row.sha256.lower()), []).append((app_row, dev))
        else:
            ungrouped.append((app_row, dev))

    # UX-03: Merge rows sharing the exact same (device_id, sha256) generically.
    for (_, sha_low), entries in grouped.items():
        # Prefer earliest seen filename (tiebreak: known friendly name at same timestamp).
        entries_sorted = sorted(
            entries,
            key=lambda pair: (
                ensure_utc(pair[0].first_seen_at),
                0 if pair[0].process_name.casefold() in APP_FRIENDLY_NAMES else 1,
                pair[0].id,
            ),
        )
        canon_row, canon_dev = entries_sorted[0]
        canon_proc = canon_row.process_name
        canon_low = canon_proc.casefold()
        canon_display = friendly_app_name(canon_proc, canon_row.display_name)
        all_names: list[str] = []
        aliases: list[str] = []
        last_seen = max(ensure_utc(r.last_seen_at) for r, _ in entries)
        is_bg = canon_low in BACKGROUND_HELPER_NAMES
        for r, _ in entries_sorted:
            rl = r.process_name.casefold()
            seen_names.add(rl)
            if r.process_name not in all_names:
                all_names.append(r.process_name)
            if rl != canon_low and r.process_name not in aliases:
                aliases.append(r.process_name)
        items.append({
            "process_name": canon_proc,
            "display_name": canon_display,
            "sha256": sha_low,
            "is_background": is_bg,
            "aliases": aliases,
            "detected_filenames": all_names,
            "rename_detected": len(aliases) > 0,
            "last_seen_at": last_seen,
            "device_id": canon_dev.id,
            "device_name": canon_dev.device_name,
        })

    for app_row, dev in ungrouped:
        low_proc = app_row.process_name.casefold()
        seen_names.add(low_proc)
        items.append({
            "process_name": app_row.process_name,
            "display_name": friendly_app_name(app_row.process_name, app_row.display_name),
            "sha256": None,
            "is_background": low_proc in BACKGROUND_HELPER_NAMES,
            "aliases": [],
            "detected_filenames": [app_row.process_name],
            "rename_detected": False,
            "last_seen_at": ensure_utc(app_row.last_seen_at),
            "device_id": dev.id,
            "device_name": dev.device_name,
        })
    items.sort(key=lambda item: item["last_seen_at"], reverse=True)
    # Fallback entries from historical app lifecycle events (without fabricating SHA-256).
    ev_query = db.query(Event.subject, Event.ts, Event.device_id).filter(
        Event.child_id == child_id,
        Event.type.in_(("app_start", "app_stop")),
    )
    if device_id is not None:
        ev_query = ev_query.filter(Event.device_id == device_id)
    dev_names = {
        d.id: d.device_name
        for d in db.query(Device).join(ChildDevice, ChildDevice.device_id == Device.id)
        .filter(ChildDevice.child_id == child_id).all()
    }
    for subject, ts, dev_id in ev_query.order_by(Event.ts.desc()).limit(300).all():
        low = (subject or "").strip().casefold()
        if low in PROTECTED_NAMES or not low.endswith(".exe") or low in seen_names or len(items) >= 200:
            continue
        seen_names.add(low)
        items.append({
            "process_name": low,
            "display_name": friendly_app_name(low, None, fallback_stem=True),
            "sha256": None,
            "is_background": low in BACKGROUND_HELPER_NAMES,
            "aliases": [],
            "detected_filenames": [low],
            "rename_detected": False,
            "last_seen_at": ensure_utc(ts),
            "device_id": dev_id,
            "device_name": dev_names.get(dev_id),
        })
    # Discovery is erasable history; policy is authoritative configuration. Even
    # after Purge (or with an offline Agent), every current selector stays editable.
    saved_policy = db.query(Policy).filter_by(child_id=child_id).first()
    represented_hashes = {item["sha256"] for item in items if item["sha256"]}
    represented_names = {
        name.casefold() for item in items for name in item["detected_filenames"]
    }
    for rule in json.loads(saved_policy.content).get("app_rules", []) if saved_policy else []:
        digest = rule.get("sha256")
        pname = rule.get("process_name") or ""
        if digest:
            if digest in represented_hashes:
                continue
            represented_hashes.add(digest)
        else:
            if pname.casefold() in represented_names:
                continue
            represented_names.add(pname.casefold())
        items.append({
            "process_name": pname,
            "display_name": friendly_app_name(pname, None, fallback_stem=True) if pname
                            else "Ứng dụng SHA-256 " + digest[:12],
            "sha256": digest,
            "is_background": pname.casefold() in BACKGROUND_HELPER_NAMES,
            "aliases": [],
            "detected_filenames": [pname] if pname else [],
            "rename_detected": False,
            "last_seen_at": None,
            "device_id": device_id,
            "device_name": dev_names.get(device_id),
            "source": "policy",
        })
    return {"items": items}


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
    rows = (db.query(RewardTask, DeviceCommandDelivery, DeviceCommand.created_at)
            .outerjoin(DeviceCommandDelivery, RewardTask.command_id == DeviceCommandDelivery.command_id)
            .outerjoin(DeviceCommand, RewardTask.command_id == DeviceCommand.id)
            .filter(RewardTask.child_id == child_id, RewardTask.device_id == device_id)
            .order_by(RewardTask.command_id.isnot(None), RewardTask.created_at.desc()).limit(50).all())
    task_ids = [t.id for t, _, _ in rows]
    ev_by_task: dict[str, list[dict]] = {}
    if task_ids:
        ev_rows = (
            db.query(RewardEvidence)
            .filter(
                RewardEvidence.task_id.in_(task_ids),
                RewardEvidence.child_id == child_id,
                RewardEvidence.device_id == device_id,
            )
            .order_by(RewardEvidence.created_at.asc(), RewardEvidence.id.asc())
            .all()
        )
        for ev in ev_rows:
            ev_by_task.setdefault(ev.task_id, []).append({
                "id": ev.id,
                "filename": ev.original_filename,
                "content_type": ev.content_type,
                "size_bytes": ev.size_bytes,
            })
    return [{
        "id": t.id,
        "title": t.title,
        "reward_min": t.reward_min,
        "status": reward_state(t, delivery),
        "created_at": ensure_utc(t.created_at),
        "completed_at": ensure_utc(t.completed_at) if t.completed_at else None,
        "approved_at": ensure_utc(approved_at) if approved_at else None,
        "evidence": ev_by_task[t.id][0] if ev_by_task.get(t.id) else None,
        "evidences": ev_by_task.get(t.id, []),
    } for t, delivery, approved_at in rows]


@app.get("/children/{child_id}/devices/{device_id}/rewards")
def parent_rewards(child_id: int, device_id: int, parent: Parent = Depends(get_current_parent),
                   db: Session = Depends(get_db)):
    require_reward_pair(db, parent.id, child_id, device_id)
    snap = db.query(BudgetSnapshot).filter_by(child_id=child_id, device_id=device_id).first()
    return {"reward_tasks": reward_rows(db, child_id, device_id),
            "snapshot": None if not snap else {"version": snap.version, "usage": json.loads(snap.usage),
                                                "observed_at": ensure_utc(snap.observed_at)}}


@app.post("/children/{child_id}/devices/{device_id}/rewards", status_code=201)
def assign_reward(http_request: Request, child_id: int, device_id: int, body: RewardCreate,
                  parent: Parent = Depends(get_current_parent), csrf: AuthSession = Depends(verify_csrf),
                  db: Session = Depends(get_db)):
    db.execute(text("BEGIN IMMEDIATE"))
    require_reward_pair(db, parent.id, child_id, device_id)
    if db.query(RewardTask).filter_by(child_id=child_id, device_id=device_id, command_id=None).count() >= 50:
        raise HTTPException(409, "Đã có 50 nhiệm vụ chưa duyệt")
    task_id = uuid4().hex
    db.add(RewardTask(id=task_id, child_id=child_id, device_id=device_id, title=body.title,
                      reward_min=body.reward_min, created_at=datetime.now(timezone.utc)))
    db.add(Audit(actor_id=parent.id, action="ASSIGN_REWARD",
                 ip_address=http_request.client.host if http_request.client else None, before_value='{}',
                 target_type="reward_task", target_id=task_id,
                 after_value=json.dumps({"device_id": device_id, "minutes": body.reward_min})))
    db.commit()
    return {"id": task_id}


@app.get("/devices/rewards")
def device_rewards(device: Device = Depends(get_current_device), db: Session = Depends(get_db)):
    pair = db.query(ChildDevice).filter_by(device_id=device.id).first()
    if not pair:
        raise HTTPException(404, "Thiết bị chưa ghép đôi")
    return {"reward_tasks": reward_rows(db, pair.child_id, device.id),
            "timezone": child_display_timezone(db, pair.child_id)}


@app.post("/devices/rewards/{task_id}/complete")
def complete_reward(
    task_id: str,
    body: RewardCompleteRequest | None = None,
    device: Device = Depends(get_current_device),
    db: Session = Depends(get_db),
):
    import binascii
    uploads: list[RewardEvidenceUpload] = []
    if body is not None:
        if body.evidences is not None:
            uploads = list(body.evidences)
        elif body.evidence is not None:
            uploads = [body.evidence]
    if len(uploads) > _MAX_EVIDENCE_FILES:
        raise HTTPException(422, f"Mỗi nhiệm vụ chỉ được đính kèm tối đa {_MAX_EVIDENCE_FILES} tệp minh chứng.")

    validated_files: list[tuple[bytes, str, str, str]] = []
    for item in uploads:
        try:
            raw_bytes = base64.b64decode(item.content_base64, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(422, "Dữ liệu tệp minh chứng không hợp lệ.")
        content_type, ext, clean_name = validate_evidence_bytes(raw_bytes, item.filename)
        validated_files.append((raw_bytes, content_type, ext, clean_name))

    db.execute(text("BEGIN IMMEDIATE"))
    pair = db.query(ChildDevice).filter_by(device_id=device.id).first()
    task = db.get(RewardTask, task_id)
    if not task or not pair or task.device_id != device.id or task.child_id != pair.child_id:
        raise HTTPException(404, "Không tìm thấy nhiệm vụ")
    if task.command_id is not None:
        return {"id": task_id}
    if not task.completed_at:
        task.completed_at = datetime.now(timezone.utc)
    if validated_files:
        upload_dir = evidence_storage_dir()
        upload_dir.mkdir(parents=True, exist_ok=True)
        old_stored_names: list[str] = []
        written_paths: list[Path] = []
        tmp_paths: list[Path] = []
        try:
            existing_evs = db.query(RewardEvidence).filter_by(task_id=task.id).all()
            for old_ev in existing_evs:
                old_stored_names.append(old_ev.stored_name)
                db.delete(old_ev)
            db.flush()
            now_ev = datetime.now(timezone.utc)
            for idx_ev, (raw_bytes, content_type, ext, clean_name) in enumerate(validated_files):
                stored_name = f"{uuid4().hex}{ext}"
                stored_path = (upload_dir / stored_name).resolve()
                if stored_path.parent != upload_dir:
                    raise HTTPException(400, "Invalid storage path")
                tmp_path = stored_path.with_suffix(ext + ".tmp")
                tmp_paths.append(tmp_path)
                tmp_path.write_bytes(raw_bytes)
                tmp_path.replace(stored_path)
                written_paths.append(stored_path)
                db.add(RewardEvidence(
                    id=uuid4().hex,
                    task_id=task.id,
                    child_id=task.child_id,
                    device_id=task.device_id,
                    original_filename=clean_name,
                    stored_name=stored_name,
                    content_type=content_type,
                    size_bytes=len(raw_bytes),
                    sha256=hashlib.sha256(raw_bytes).hexdigest(),
                    created_at=now_ev + timedelta(microseconds=idx_ev),
                ))
            db.commit()
        except Exception:
            db.rollback()
            for tp in tmp_paths:
                tp.unlink(missing_ok=True)
            for wp in written_paths:
                wp.unlink(missing_ok=True)
            raise
        for old_name in old_stored_names:
            _remove_evidence_file(old_name)
    else:
        db.commit()
    return {"id": task_id, "evidence_count": len(validated_files)}


@app.get("/children/{child_id}/devices/{device_id}/rewards/{task_id}/evidence")
def get_reward_evidence(
    child_id: int,
    device_id: int,
    task_id: str,
    download: bool = False,
    evidence_id: str | None = None,
    parent: Parent = Depends(get_current_parent),
    db: Session = Depends(get_db),
):
    from urllib.parse import quote
    require_reward_pair(db, parent.id, child_id, device_id)
    ev_query = db.query(RewardEvidence).filter_by(task_id=task_id, child_id=child_id, device_id=device_id)
    if evidence_id:
        ev_query = ev_query.filter(RewardEvidence.id == evidence_id)
    ev = ev_query.order_by(RewardEvidence.created_at.asc(), RewardEvidence.id.asc()).first()
    if ev is None:
        raise HTTPException(404, "Nhiệm vụ này chưa có minh chứng đính kèm.")
    upload_dir = evidence_storage_dir()
    file_path = (upload_dir / ev.stored_name).resolve()
    if file_path.parent != upload_dir or not file_path.is_file():
        raise HTTPException(404, "Tệp minh chứng không còn tồn tại trên máy chủ.")
    disposition = "attachment" if (download or ev.content_type == "application/pdf") else "inline"
    safe_ascii = ev.original_filename.encode("ascii", "ignore").decode("ascii").replace('"', "_") or "minh-chung"
    headers = {
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Content-Disposition": f"{disposition}; filename=\"{safe_ascii}\"; filename*=UTF-8''{quote(ev.original_filename)}",
    }
    return FileResponse(file_path, media_type=ev.content_type, headers=headers)


@app.post("/children/{child_id}/devices/{device_id}/rewards/{task_id}/reject")
def reject_reward(
    http_request: Request,
    child_id: int,
    device_id: int,
    task_id: str,
    parent: Parent = Depends(get_current_parent),
    csrf: AuthSession = Depends(verify_csrf),
    db: Session = Depends(get_db),
):
    """FEAT-02: Reject a submitted reward task so the child can retry cleanly."""
    db.execute(text("BEGIN IMMEDIATE"))
    require_reward_pair(db, parent.id, child_id, device_id)
    task = db.query(RewardTask).filter_by(id=task_id, child_id=child_id, device_id=device_id).first()
    if not task:
        raise HTTPException(404, "Không tìm thấy nhiệm vụ")
    if task.command_id is not None:
        raise HTTPException(409, "Nhiệm vụ này đã được duyệt trước đó.")
    if not task.completed_at:
        raise HTTPException(409, "Trẻ chưa báo hoàn thành nhiệm vụ này.")
    evs = db.query(RewardEvidence).filter_by(task_id=task.id).all()
    old_files = [ev.stored_name for ev in evs]
    for ev in evs:
        db.delete(ev)
    task.completed_at = None
    db.add(Audit(
        actor_id=parent.id,
        action="REJECT_REWARD",
        ip_address=http_request.client.host if http_request.client else None,
        before_value='{"status":"submitted"}',
        target_type="reward_task",
        target_id=task.id,
        after_value='{"status":"pending"}',
    ))
    db.commit()
    for old_file in old_files:
        _remove_evidence_file(old_file)
    return {"id": task_id, "status": "pending"}


@app.post("/children/{child_id}/devices/{device_id}/rewards/{task_id}/approve")
async def approve_reward(http_request: Request, child_id: int, device_id: int, task_id: str,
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
    db.add(Audit(actor_id=parent.id, action="APPROVE_REWARD",
                 ip_address=http_request.client.host if http_request.client else None, before_value='{"status":"submitted"}',
                 target_type="reward_task", target_id=task.id,
                 after_value=json.dumps({"command_id": command_id, "minutes": task.reward_min})))
    db.commit()
    await dispatch_device_commands(device_id)
    return {"command_id": command_id}


def require_admin(parent=Depends(get_current_parent), db: Session = Depends(get_db)):
    account = db.get(AccountSecurity, parent.id)
    if account is None or account.role != "admin":
        raise HTTPException(403, "Administrator role required")
    return parent


@app.get("/admin/summary")
def admin_summary(admin=Depends(require_admin), db: Session = Depends(get_db)):
    # Administration is aggregate-only. Family data remains owner-scoped.
    return {"parents": db.query(Parent).count(), "devices": db.query(Device).count()}


@app.post("/auth/totp/setup")
def setup_totp(body: ParentLogin, response: Response, parent=Depends(get_current_parent),
               session=Depends(verify_csrf), db: Session = Depends(get_db)):
    import cv2
    if body.username != parent.username:
        raise HTTPException(403, "Tài khoản không khớp")
    try:
        password_hasher.verify(parent.password_hash, body.password)
    except VerifyMismatchError:
        raise HTTPException(403, "Mật khẩu không đúng")
    account = db.get(AccountSecurity, parent.id)
    if account and account.secret:
        raise HTTPException(409, "TOTP đã bật")
    if account is None:
        account = AccountSecurity(parent_id=parent.id)
        db.add(account)
    secret = otp.generate_totp_secret()
    account.pending = otp.protect_totp_secret(secret, parent.id)
    account.pending_until = int(time.time()) + 300
    uri = otp.build_otpauth_uri(parent.username, secret)
    image = cv2.QRCodeEncoder_create().encode(uri)
    image = cv2.copyMakeBorder(image, 4,4,4,4, cv2.BORDER_CONSTANT, value=255)
    ok, png = cv2.imencode(".png", cv2.resize(image, None, fx=5, fy=5, interpolation=cv2.INTER_NEAREST))
    if not ok:
        raise HTTPException(503, "QR unavailable")
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"qr": "data:image/png;base64," + base64.b64encode(png).decode()}


@app.post("/auth/totp/confirm")
def confirm_totp(http_request: Request, body: dict, parent=Depends(get_current_parent),
                 session=Depends(verify_csrf), db: Session = Depends(get_db)):
    account = db.get(AccountSecurity, parent.id)
    if not account or account.secret or not account.pending or account.pending_until < time.time():
        raise HTTPException(409, "Hãy tạo mã QR mới")
    secret = otp.unprotect_totp_secret(account.pending, parent.id)
    code = body.get("otp")
    step = int(time.time()) // 30
    if not isinstance(code,str) or not code.isascii() or not otp.verify_totp_code(secret, code, step*30, window=0):
        raise HTTPException(400, "OTP không hợp lệ")
    changed = db.query(AccountSecurity).filter(
        AccountSecurity.parent_id == parent.id, AccountSecurity.secret.is_(None),
        AccountSecurity.pending == account.pending
    ).update({"secret":account.pending, "pending":None, "pending_until":None, "last_step":step},
             synchronize_session=False)
    if changed != 1:
        raise HTTPException(409, "QR đã thay đổi")
    db.query(AuthSession).filter(AuthSession.parent_id == parent.id, AuthSession.id != session.id,
                                 AuthSession.revoked_at.is_(None)).update({"revoked_at":datetime.now(timezone.utc)})
    db.add(Audit(actor_id=parent.id, action="ENABLE_TOTP", target_type="parent",
                 target_id=str(parent.id), ip_address=http_request.client.host if http_request.client else None,
                 before_value="disabled", after_value="enabled"))
    db.commit()
    return {"enabled": True}


@app.get("/auth/totp/status")
def totp_status(parent=Depends(get_current_parent), db: Session = Depends(get_db)):
    account = db.get(AccountSecurity, parent.id)
    return {"totp_enabled": bool(account and account.secret)}


@app.post("/auth/totp/disable")
def disable_totp(body: ParentLogin, http_request: Request, parent=Depends(get_current_parent),
                 session=Depends(verify_csrf), db: Session = Depends(get_db)):
    if body.username != parent.username:
        raise HTTPException(403, "Tài khoản không khớp")
    account = db.get(AccountSecurity, parent.id)
    if not account or not account.secret:
        raise HTTPException(409, "Tài khoản chưa bật xác thực hai bước")
    try:
        password_hasher.verify(parent.password_hash, body.password)
    except VerifyMismatchError:
        raise HTTPException(403, "Mật khẩu không đúng")
    step = int(time.time()) // 30
    if (not isinstance(body.otp, str) or not body.otp.isascii()
            or not otp.verify_totp_code(otp.unprotect_totp_secret(account.secret, parent.id),
                                        body.otp, step*30, window=0)):
        raise HTTPException(403, "Mã xác thực không đúng")
    changed = db.query(AccountSecurity).filter(
        AccountSecurity.parent_id == parent.id, AccountSecurity.secret == account.secret,
        AccountSecurity.last_step < step
    ).update({"secret": None, "pending": None, "pending_until": None, "last_step": step}, synchronize_session=False)
    if changed != 1:
        raise HTTPException(409, "Hãy chờ mã xác thực mới")
    db.query(AuthSession).filter(AuthSession.parent_id == parent.id, AuthSession.id != session.id,
                                 AuthSession.revoked_at.is_(None)).update({"revoked_at":datetime.now(timezone.utc)})
    db.add(Audit(actor_id=parent.id, action="DISABLE_TOTP", target_type="parent", target_id=str(parent.id),
                 ip_address=http_request.client.host if http_request.client else None,
                 before_value="enabled", after_value="disabled"))
    db.commit()
    return {"totp_enabled": False}


@app.get("/children/{child_id}/quota-today")
def get_today_quota(child_id: int, current_parent: Parent = Depends(get_current_parent), db: Session = Depends(get_db)):
    from contracts.daily_quota import policy_timezone, DEFAULT_TIMEZONE
    wire = get_child_policy(child_id, current_parent, db)
    db.commit()
    content = wire["content"]
    zone = content.get("timezone", DEFAULT_TIMEZONE)
    today = datetime.now(policy_timezone(zone)).date()
    today_iso = today.isoformat()
    default = content["daily_quota_minutes"]["weekend" if today.weekday() >= 5 else "weekday"]
    overrides = content.get("daily_quota_overrides", {})
    override_minutes = overrides.get(today_iso)
    return {
        "date": today_iso,
        "timezone": zone,
        "version": wire["version"],
        "default_minutes": default,
        "override_minutes": override_minutes,
        "minutes": override_minutes if override_minutes is not None else default,
        "is_override": override_minutes is not None,
    }


from schemas import TodayQuotaUpdate

@app.put("/children/{child_id}/quota-today", response_model=PolicyDetailResponse, response_model_exclude_unset=True)
def set_today_quota(child_id: int, request: TodayQuotaUpdate, http_request: Request,
                    background_tasks: BackgroundTasks, current_parent: Parent = Depends(get_current_parent),
                    auth_session: AuthSession = Depends(verify_csrf), db: Session = Depends(get_db)):
    from contracts.daily_quota import policy_timezone, DEFAULT_TIMEZONE
    require_owned_child(db, child_id, current_parent.id)
    policy = db.query(Policy).filter(Policy.child_id == child_id).first()
    if policy is None:
        raise HTTPException(404, "Policy not found")
    content = json.loads(policy.content)
    zone = content.get("timezone", DEFAULT_TIMEZONE)
    today = datetime.now(policy_timezone(zone)).date().isoformat()
    overrides = {k: v for k, v in content.get("daily_quota_overrides", {}).items() if k >= today}
    if request.minutes is None:
        overrides.pop(today, None)
    else:
        overrides[today] = request.minutes
    content.update(timezone=zone, daily_quota_overrides=overrides)
    # Reuse ownership, CSRF, optimistic version, signature, audit and WS notification.
    return update_child_policy(child_id, PolicyUpdateRequest(expected_version=request.expected_version, content=content),
                               http_request, background_tasks, current_parent, auth_session, db)
