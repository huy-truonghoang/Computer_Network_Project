from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import sys

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parents[2]
SERVER_DIR = ROOT_DIR / "server" / "ogk_server"
for p in (str(ROOT_DIR), str(SERVER_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ.setdefault("DEVICE_JWT_SECRET", "test-device-jwt-secret-for-t17")
os.environ.setdefault("POLICY_HMAC_SECRET", "test-policy-hmac-secret-for-t17")
os.environ.setdefault("COMMAND_HMAC_MASTER_KEY", "22" * 32)
os.environ.setdefault("SERVER_AES_GCM_KEY", "33" * 32)

from database import Base, SessionLocal, engine  # noqa: E402
from main import (  # noqa: E402
    app,
    auth_rate_limiter,
    create_access_token,
    get_or_create_child_policy,
    hash_token,
    rate_limiter,
)
from models import (  # noqa: E402
    Audit,
    Child,
    ChildDevice,
    Device,
    DeviceCommand,
    DeviceCredential,
    Parent,
)
from services.totp_service import generate_totp_code  # noqa: E402


def _create_parent_and_login(client: TestClient, username: str, password: str = "StrongPassword123!"):
    r_create = client.post("/parents", json={"username": username, "password": password})
    assert r_create.status_code == 201
    parent_id = r_create.json()["id"]

    r_login = client.post("/auth/login", json={"username": username, "password": password})
    assert r_login.status_code == 200
    csrf_token = r_login.json()["csrf_token"]
    return parent_id, csrf_token


def _seed_child_and_device(parent_id: int) -> tuple[int, int, str]:
    db = SessionLocal()
    try:
        child = Child(parent_id=parent_id, display_name=f"Kid-{secrets.token_hex(3)}")
        db.add(child)
        db.flush()

        device = Device(
            fingerprint=f"fp-t17-{secrets.token_hex(6)}",
            device_name="PC-T17",
            status="offline",
        )
        db.add(device)
        db.flush()

        db.add(ChildDevice(child_id=child.id, device_id=device.id))
        db.add(
            DeviceCredential(
                device_id=device.id,
                refresh_token_hash=hash_token(f"ref-t17-{device.id}"),
                device_secret_hash=hash_token(f"sec-t17-{device.id}"),
                refresh_expires_at=datetime.now(timezone.utc) + timedelta(days=30),
            )
        )
        db.commit()
        get_or_create_child_policy(child.id, db)
        return child.id, device.id, create_access_token(device.id)
    finally:
        db.close()


def test_app_budgets_schema_and_backward_compatibility():
    Base.metadata.create_all(bind=engine)
    rate_limiter.configure(max_requests=200, window_seconds=60)
    auth_rate_limiter.configure(max_requests=100, window_seconds=60)

    client = TestClient(app)
    parent_id, csrf_token = _create_parent_and_login(client, f"p_budget_{secrets.token_hex(4)}")
    child_id, _, device_token = _seed_child_and_device(parent_id)

    base_schedule = [[1] * 48 for _ in range(7)]

    # 1. Cập nhật policy cũ (không gửi app_budgets) vẫn thành công
    res_old = client.put(
        f"/children/{child_id}/policy",
        headers={"X-CSRF-Token": csrf_token},
        json={
            "content": {
                "daily_quota_minutes": {"weekday": 90, "weekend": 120},
                "schedule": base_schedule,
                "grace_period_sec": 60,
            }
        },
    )
    assert res_old.status_code == 200

    # 2. Cập nhật có app_budgets (study & game độc lập theo contracts/app_budget.py)
    res_budget = client.put(
        f"/children/{child_id}/policy",
        headers={"X-CSRF-Token": csrf_token},
        json={
            "content": {
                "daily_quota_minutes": {"weekday": 90, "weekend": 120},
                "schedule": base_schedule,
                "grace_period_sec": 60,
                "app_budgets": [
                    {"group_id": "study", "limit_minutes": 120, "apps": [{"process_name": "code.exe"}]},
                    {"group_id": "game", "limit_minutes": 45, "apps": [{"process_name": "game.exe"}]},
                ],
            }
        },
    )
    assert res_budget.status_code == 200
    assert len(res_budget.json()["content"]["app_budgets"]) == 2

    res_dev = client.get("/devices/policy", headers={"Authorization": f"Bearer {device_token}"})
    assert res_dev.status_code == 200
    assert res_dev.json()["content"]["app_budgets"][1]["group_id"] == "game"

    res_verify = client.get(f"/children/{child_id}/policy/verify")
    assert res_verify.status_code == 200
    assert res_verify.json()["is_valid"] is True

    # 3. Trùng group_id trong app_budgets -> 422
    res_dup = client.put(
        f"/children/{child_id}/policy",
        headers={"X-CSRF-Token": csrf_token},
        json={
            "content": {
                "daily_quota_minutes": {"weekday": 90, "weekend": 120},
                "schedule": base_schedule,
                "app_budgets": [
                    {"group_id": "game", "limit_minutes": 30, "apps": [{"process_name": "a.exe"}]},
                    {"group_id": "game", "limit_minutes": 60, "apps": [{"process_name": "b.exe"}]},
                ],
            }
        },
    )
    assert res_dup.status_code == 422


def test_reward_task_grants_time_exactly_once_and_prevents_idor():
    Base.metadata.create_all(bind=engine)
    rate_limiter.configure(max_requests=200, window_seconds=60)
    auth_rate_limiter.configure(max_requests=100, window_seconds=60)

    client_a = TestClient(app)
    parent_a_id, csrf_a = _create_parent_and_login(client_a, f"p_rew_a_{secrets.token_hex(4)}")
    child_a_id, device_a_id, token_a = _seed_child_and_device(parent_a_id)

    client_b = TestClient(app)
    _, csrf_b = _create_parent_and_login(client_b, f"p_rew_b_{secrets.token_hex(4)}")

    # 1. Phụ huynh A giao nhiệm vụ +20 phút
    r_assign = client_a.post(
        f"/children/{child_a_id}/devices/{device_a_id}/rewards",
        headers={"X-CSRF-Token": csrf_a},
        json={"title": "Hoàn thành bài tập Toán", "reward_min": 20},
    )
    assert r_assign.status_code == 201
    task_id = r_assign.json()["id"]

    # Duyệt khi trẻ chưa hoàn thành -> 409
    r_early = client_a.post(
        f"/children/{child_a_id}/devices/{device_a_id}/rewards/{task_id}/approve",
        headers={"X-CSRF-Token": csrf_a},
    )
    assert r_early.status_code == 409

    # 2. Trẻ xem và báo hoàn thành nhiệm vụ
    r_dev_list = client_a.get("/devices/rewards", headers={"Authorization": f"Bearer {token_a}"})
    assert r_dev_list.status_code == 200
    assert any(item["id"] == task_id and item["status"] == "pending" for item in r_dev_list.json()["reward_tasks"])

    r_complete = client_a.post(
        f"/devices/rewards/{task_id}/complete",
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert r_complete.status_code == 200

    # Parent B thử duyệt task của Parent A -> 404 (IDOR)
    r_idor = client_b.post(
        f"/children/{child_a_id}/devices/{device_a_id}/rewards/{task_id}/approve",
        headers={"X-CSRF-Token": csrf_b},
    )
    assert r_idor.status_code == 404

    # 3. Parent A duyệt thưởng -> phát đúng 1 lệnh add_time
    r_approve = client_a.post(
        f"/children/{child_a_id}/devices/{device_a_id}/rewards/{task_id}/approve",
        headers={"X-CSRF-Token": csrf_a},
    )
    assert r_approve.status_code == 200
    command_id = r_approve.json()["command_id"]

    # Duyệt lần 2 -> idempotent, trả lại đúng command_id cũ, không tạo lệnh mới
    r_dup = client_a.post(
        f"/children/{child_a_id}/devices/{device_a_id}/rewards/{task_id}/approve",
        headers={"X-CSRF-Token": csrf_a},
    )
    assert r_dup.status_code == 200
    assert r_dup.json()["command_id"] == command_id

    db = SessionLocal()
    try:
        cmds = (
            db.query(DeviceCommand)
            .filter(DeviceCommand.device_id == device_a_id, DeviceCommand.command_type == "add_time")
            .all()
        )
        matching = [c for c in cmds if json.loads(c.payload).get("reward_id") == task_id]
        assert len(matching) == 1
        assert json.loads(matching[0].payload)["minutes"] == 20

        audit = (
            db.query(Audit)
            .filter(Audit.action == "APPROVE_REWARD", Audit.target_id == str(task_id))
            .first()
        )
        assert audit is not None
    finally:
        db.close()


def test_totp_setup_login_validation_and_disable():
    Base.metadata.create_all(bind=engine)
    rate_limiter.configure(max_requests=200, window_seconds=60)
    auth_rate_limiter.configure(max_requests=100, window_seconds=60)

    username = f"p_totp_{secrets.token_hex(4)}"
    password = "StrongPassword123!"
    client = TestClient(app)
    parent_id, csrf_token = _create_parent_and_login(client, username, password)

    r_setup = client.post("/auth/totp/setup", headers={"X-CSRF-Token": csrf_token})
    assert r_setup.status_code == 200
    secret = r_setup.json()["secret"]
    assert r_setup.json()["totp_enabled"] is False
    assert r_setup.json()["otpauth_uri"].startswith("otpauth://totp/")

    # Nhập OTP sai khi kích hoạt -> 401
    r_bad_enable = client.post(
        "/auth/totp/enable",
        headers={"X-CSRF-Token": csrf_token},
        json={"otp_code": "000000" if generate_totp_code(secret) != "000000" else "999999"},
    )
    assert r_bad_enable.status_code == 401

    # Nhập OTP đúng -> bật thành công
    r_enable = client.post(
        "/auth/totp/enable",
        headers={"X-CSRF-Token": csrf_token},
        json={"otp_code": generate_totp_code(secret)},
    )
    assert r_enable.status_code == 200
    assert r_enable.json()["totp_enabled"] is True

    db = SessionLocal()
    try:
        parent_row = db.query(Parent).filter(Parent.id == parent_id).first()
        assert parent_row.totp_enabled is True
        assert parent_row.totp_secret.startswith("enc:")
        assert secret not in parent_row.totp_secret
    finally:
        db.close()

    login_client = TestClient(app)
    r_missing_otp = login_client.post("/auth/login", json={"username": username, "password": password})
    assert r_missing_otp.status_code == 401

    wrong_otp = "111111" if generate_totp_code(secret) != "111111" else "222222"
    r_wrong_otp = login_client.post(
        "/auth/login",
        json={"username": username, "password": password, "otp_code": wrong_otp},
    )
    assert r_wrong_otp.status_code == 401

    r_ok_login = login_client.post(
        "/auth/login",
        json={"username": username, "password": password, "otp_code": generate_totp_code(secret)},
    )
    assert r_ok_login.status_code == 200
    assert r_ok_login.json()["totp_enabled"] is True
    new_csrf = r_ok_login.json()["csrf_token"]

    r_disable = login_client.post(
        "/auth/totp/disable",
        headers={"X-CSRF-Token": new_csrf},
        json={"otp_code": generate_totp_code(secret)},
    )
    assert r_disable.status_code == 200
    assert r_disable.json()["totp_enabled"] is False

    r_plain_login = TestClient(app).post("/auth/login", json={"username": username, "password": password})
    assert r_plain_login.status_code == 200
