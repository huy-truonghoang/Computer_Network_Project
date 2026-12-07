from fastapi import (
    FastAPI, Depends, HTTPException, Response, Cookie, Header, Request, 
    WebSocket, WebSocketDisconnect
)
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
security_bearer = HTTPBearer(auto_error=False)
from sqlalchemy.orm import Session
from argon2 import PasswordHasher

from command_delivery import (
    claim_due_commands, command_master, derive_command_key, queue_command, record_command_result,
)
from database import Base, engine, SessionLocal
from models import (
    Parent, Child, Event, AuthSession, Device, ChildDevice, ParentConsent, 
    DeviceCredential, EnrollmentCode, Policy, Audit, ChildRequest, DeviceCommand
)
from schemas import ( 
    ParentCreate, ChildCreate, EventCreate, ParentLogin, EnrollmentCodeResponse,
    DeviceCreate, DeviceRefreshRequest, EnrollmentCodeRequest, PolicyDetailResponse,
    AuditLogItem, PolicyUpdateRequest, HeartbeatResponse, HeartbeatRequest,
    DeviceCommandCreate, DeviceCommandResponse,
    ChildRequestCreate, ChildRequestReview, ChildRequestResponse
)

import asyncio
from datetime import datetime, timezone, timedelta
from argon2.exceptions import VerifyMismatchError

import secrets
import hashlib
import hmac
import string
import json
import base64
import os
import secrets

password_hasher = PasswordHasher()
MAX_FAILED_ATTEMPTS = 5
LOCK_DURATION_MINUTES = 15

SESSION_EXPIRE_SECONDS = 12 * 60 * 60

ACCESS_TOKEN_EXPIRE_SECONDS = 15 * 60

REFRESH_TOKEN_EXPIRE_DAYS = 30


app = FastAPI(
    title="OGK Server",
    version="0.1.0"
)

Base.metadata.create_all(bind=engine)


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

POLICY_HMAC_SECRET = os.environ.get("POLICY_HMAC_SECRET", "ogk-default-policy-hmac-secret-2026")

def canonicalize_json(data: dict) -> str:
    """Chuẩn hóa JSON: sắp xếp key và bỏ khoảng trắng thừa"""
    return json.dumps(data, sort_keys=True, separators=(',', ':'))

def sign_policy(content_dict: dict, version: int) -> str:
    """Ký HMAC-SHA256 trên chuỗi 'version:canonical_json'"""
    canonical_content = canonicalize_json(content_dict)
    payload_to_sign = f"{version}:{canonical_content}"
    
    return hmac.new(
        POLICY_HMAC_SECRET.encode("utf-8"),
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

    # 3. Lấy Policy hiện tại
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
        new_content_dict = request.content.model_dump()
        for rule in new_content_dict["app_rules"]:
            rule["set_by"] = f"parent:{current_parent.id}"
        for entries in new_content_dict["dns_rules"].values():
            for rule in entries:
                rule["set_by"] = f"parent:{current_parent.id}"

        new_content = canonicalize_json(new_content_dict)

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
    response_model=list[AuditLogItem]
)
def get_child_audits(
    child_id: int,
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

    # 2. Lấy lịch sử thay đổi Policy
    audits = db.query(Audit).filter(
        Audit.target_type == "child_policy",
        Audit.target_id == str(child_id)
    ).order_by(
        Audit.created_at.desc(),
        Audit.id.desc()
    ).all()

    # 3. Trả danh sách Audit Log
    return [
        AuditLogItem.model_validate(
            audit,
            from_attributes=True
        )
        for audit in audits
    ]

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
        # Đăng nhập thành công

        # 1. Reset trạng thái chống brute-force
        parent.failed_attempts = 0
        parent.locked_until = None

        # 2. Tạo session ID và CSRF token ngẫu nhiên
        session_id = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)

        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(
            seconds=SESSION_EXPIRE_SECONDS
        )

        # 3. Tạo bản ghi session
        auth_session = AuthSession(
            parent_id=parent.id,
            session_token_hash=hash_token(session_id),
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
            secure=False,
            samesite="lax",
            path="/"
        )

        # 6. Trả CSRF token cho frontend
        return {
            "message": "Đăng nhập thành công",
            "parent_id": parent.id,
            "username": parent.username,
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
    db: Session = Depends(get_db)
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

    event = Event(**request.model_dump())
    db.add(event)
    db.commit()
    db.refresh(event)

    return {
        "message": "Event received",
        "event_id": event.id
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
        secure=False,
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

<<<<<<< HEAD
    commands_out = claim_due_commands(db, device.id, now)
=======
    pending_cmds = (
        db.query(DeviceCommand)
        .filter(
            DeviceCommand.device_id == device.id,
            DeviceCommand.status == "pending"
        )
        .order_by(DeviceCommand.id.asc())
        .all()
    )
    commands_out = []
    for cmd in pending_cmds:
        commands_out.append({
            "command_id": cmd.id,
            "command_type": cmd.command_type,
            "payload": json.loads(cmd.payload or "{}"),
            "created_at": cmd.created_at.isoformat()
        })
        cmd.status = "delivered"
        cmd.delivered_at = now
>>>>>>> 1fecd98d67076a8dcb947e6e6cd103e48b614ecb
    db.commit()

    return {
        "server_time": now,
        "latest_policy_version": latest_version,
        "needs_policy_update": latest_version > request.policy_version,
        "pending_commands": commands_out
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
def revoke_device(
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

    return {
        "message": "Đã thu hồi quyền thiết bị thành công",
        "device_id": device_id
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


<<<<<<< HEAD
async def dispatch_device_commands(device_id: int) -> None:
    if device_id not in ws_manager.active_devices:
        return
    with SessionLocal() as db:
        messages = claim_due_commands(db, device_id, datetime.now(timezone.utc))
        db.commit()
    for message in messages:
        if not await ws_manager.send_to_device(device_id, message):
            break


=======
>>>>>>> 1fecd98d67076a8dcb947e6e6cd103e48b614ecb
@app.websocket("/ws/device")
async def device_websocket(websocket: WebSocket):
    device_id = authenticate_device_ws(websocket)
    if device_id is None:
        await websocket.close(code=1008)  # Policy Violation (chưa xác thực / token hết hạn)
        return

    await ws_manager.connect(device_id, websocket)

<<<<<<< HEAD
    try:
        while ws_manager.active_devices.get(device_id) is websocket:
            await dispatch_device_commands(device_id)
            try:
                raw = await asyncio.wait_for(websocket.receive_text(), timeout=1.0)
            except TimeoutError:
                continue
=======
    # 1. Đẩy ngay các lệnh đang pending (nếu phụ huynh gửi lúc thiết bị offline)
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        pending_cmds = (
            db.query(DeviceCommand)
            .filter(
                DeviceCommand.device_id == device_id,
                DeviceCommand.status == "pending"
            )
            .order_by(DeviceCommand.id.asc())
            .all()
        )
        for cmd in pending_cmds:
            sent = await ws_manager.send_to_device(device_id, {
                "type": "command",
                "command_id": cmd.id,
                "command_type": cmd.command_type,
                "payload": json.loads(cmd.payload or "{}"),
                "created_at": cmd.created_at.isoformat()
            })
            if sent:
                cmd.status = "delivered"
                cmd.delivered_at = now
        db.commit()

    # 2. Lắng nghe ping / ack từ thiết bị
    try:
        while True:
            raw = await websocket.receive_text()
>>>>>>> 1fecd98d67076a8dcb947e6e6cd103e48b614ecb
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                await websocket.send_json({"type": "error", "detail": "Invalid JSON"})
                continue
<<<<<<< HEAD
            if not isinstance(msg, dict):
                await websocket.send_json({"type": "error", "detail": "Expected a JSON object"})
                continue
=======
>>>>>>> 1fecd98d67076a8dcb947e6e6cd103e48b614ecb

            msg_type = msg.get("type")

            if msg_type == "ping":
                await websocket.send_json({
                    "type": "pong",
                    "server_time": datetime.now(timezone.utc).isoformat()
                })

<<<<<<< HEAD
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


=======
            elif msg_type == "ack":
                cmd_id = msg.get("command_id")
                if isinstance(cmd_id, int):
                    with SessionLocal() as db:
                        cmd = db.query(DeviceCommand).filter(
                            DeviceCommand.id == cmd_id,
                            DeviceCommand.device_id == device_id
                        ).first()
                        if cmd is not None and cmd.status != "acked":
                            cmd.status = "acked"
                            cmd.acked_at = datetime.now(timezone.utc)
                            db.commit()
                    await websocket.send_json({"type": "ack_ok", "command_id": cmd_id})

    except WebSocketDisconnect:
        ws_manager.disconnect(device_id, websocket)

>>>>>>> 1fecd98d67076a8dcb947e6e6cd103e48b614ecb
async def push_device_command(
    db: Session,
    device_id: int,
    issued_by: int,
    command_type: str,
    payload_dict: dict
) -> DeviceCommand:
<<<<<<< HEAD
    cmd = queue_command(db, device_id, issued_by, command_type, payload_dict)
    db.commit()
    await dispatch_device_commands(device_id)
    db.refresh(cmd)
=======
    cmd = DeviceCommand(
        device_id=device_id,
        issued_by=issued_by,
        command_type=command_type,
        payload=json.dumps(payload_dict, ensure_ascii=False),
        status="pending"
    )
    db.add(cmd)
    db.commit()
    db.refresh(cmd)

    # Nếu thiết bị đang online qua WebSocket -> đẩy ngay lập tức
    sent = await ws_manager.send_to_device(device_id, {
        "type": "command",
        "command_id": cmd.id,
        "command_type": cmd.command_type,
        "payload": payload_dict,
        "created_at": cmd.created_at.isoformat()
    })
    if sent:
        cmd.status = "delivered"
        cmd.delivered_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(cmd)

>>>>>>> 1fecd98d67076a8dcb947e6e6cd103e48b614ecb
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
    db: Session = Depends(get_db)
):
    child_device = db.query(ChildDevice).filter(
        ChildDevice.device_id == device.id
    ).first()
    if child_device is None:
        raise HTTPException(status_code=404, detail="Thiết bị chưa được gắn với trẻ nào")

    req = ChildRequest(
        child_id=child_device.child_id,
        device_id=device.id,
        request_type=body.request_type,
        requested_minutes=body.requested_minutes if body.request_type == "extra_time" else None,
        target=body.target if body.request_type == "unblock_mistake" else None,
        reason=body.reason,
        status="pending"
    )
    db.add(req)
    db.commit()
    db.refresh(req)
    return req


@app.get("/devices/requests", response_model=list[ChildRequestResponse])
def list_device_requests(
    device: Device = Depends(get_current_device),
    db: Session = Depends(get_db)
):
    return (
        db.query(ChildRequest)
        .filter(ChildRequest.device_id == device.id)
        .order_by(ChildRequest.created_at.desc(), ChildRequest.id.desc())
        .all()
    )

@app.get("/children/{child_id}/requests", response_model=list[ChildRequestResponse])
def list_child_requests_for_parent(
    child_id: int,
    status_filter: str | None = None,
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

    return query.order_by(ChildRequest.created_at.desc(), ChildRequest.id.desc()).all()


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
<<<<<<< HEAD
    # Nếu duyệt xin thêm giờ -> đẩy ngay lệnh add_time xuống thiết bị qua WebSocket
    if granted_minutes is not None:
=======
    db.commit()
    db.refresh(req)

    # Nếu duyệt xin thêm giờ -> đẩy ngay lệnh add_time xuống thiết bị qua WebSocket
    if req.status == "approved" and req.request_type == "extra_time":
>>>>>>> 1fecd98d67076a8dcb947e6e6cd103e48b614ecb
        await push_device_command(
            db=db,
            device_id=req.device_id,
            issued_by=current_parent.id,
            command_type="add_time",
            payload_dict={"minutes": granted_minutes, "request_id": req.id}
        )
<<<<<<< HEAD
    else:
        db.commit()
    db.refresh(req)
=======
>>>>>>> 1fecd98d67076a8dcb947e6e6cd103e48b614ecb

    return req

