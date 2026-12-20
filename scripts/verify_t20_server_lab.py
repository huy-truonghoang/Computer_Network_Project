"""End-to-end T20 verification against a live TLS 1.2+ OGK Server (no repo DB touched)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import http.cookiejar
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import sys
import tempfile
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPCookieProcessor, HTTPSHandler, Request, build_opener
from uuid import uuid4

import uvicorn
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect as ws_connect

ROOT_DIR = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT_DIR / "server" / "ogk_server"
SCRIPTS_DIR = ROOT_DIR / "scripts"
for _p in (str(ROOT_DIR), str(SERVER_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from agent.ogk_agent.network.http_client import request_json  # noqa: E402
from agent.ogk_agent.network.tls import PinnedContext  # noqa: E402
from agent.ogk_agent.policy.expiry import PolicyConfirmation, PolicyExpiry, VALIDITY_SECONDS  # noqa: E402
from agent.ogk_agent.policy.server_policy import adapt_server_policy  # noqa: E402
from contracts.command_protocol import verify_command  # noqa: E402
from generate_lab_tls_cert import compute_cert_sha256, generate_lab_tls_cert  # noqa: E402
from run_server_tls import build_tls_uvicorn_config  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_until(predicate, timeout: float = 10.0, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class _HttpsClient:
    """Minimal stdlib HTTPS client supporting cookies and pinned TLS."""

    def __init__(self, base_url: str, ssl_ctx: ssl.SSLContext) -> None:
        self.base_url = base_url.rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        self.opener = build_opener(HTTPCookieProcessor(self.jar), HTTPSHandler(context=ssl_ctx))

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict | None = None,
        headers: dict[str, str] | None = None,
        raw_cookie: str | None = None,
    ) -> tuple[int, dict | str, dict[str, str]]:
        req_headers = {"Accept": "application/json", **(headers or {})}
        data = None
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            req_headers["Content-Type"] = "application/json"
        if raw_cookie is not None:
            req_headers["Cookie"] = raw_cookie
        req = Request(self.base_url + path, data=data, headers=req_headers, method=method)
        try:
            with self.opener.open(req, timeout=5) as resp:
                body_bytes = resp.read()
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                set_cookies = resp.headers.get_all("Set-Cookie") or []
                if set_cookies:
                    resp_headers["set-cookie"] = "\n".join(set_cookies)
                text = body_bytes.decode("utf-8") if body_bytes else ""
                try:
                    return resp.status, json.loads(text), resp_headers
                except json.JSONDecodeError:
                    return resp.status, text, resp_headers
        except HTTPError as err:
            body_bytes = err.read()
            resp_headers = {k.lower(): v for k, v in err.headers.items()} if err.headers else {}
            text = body_bytes.decode("utf-8") if body_bytes else ""
            err.close()
            try:
                return err.code, json.loads(text), resp_headers
            except json.JSONDecodeError:
                return err.code, text, resp_headers


def _extract_session_cookie(set_cookie_header: str) -> str:
    for line in set_cookie_header.splitlines():
        part = line.split(";", 1)[0].strip()
        if part.startswith("session_id="):
            return part
    raise AssertionError(f"session_id cookie not found in Set-Cookie: {set_cookie_header!r}")


def run_verification() -> int:
    old_cwd = Path.cwd()
    tmpdir = tempfile.TemporaryDirectory(prefix="ogk-t20-lab-")
    uv_server = None
    uv_thread = None
    results: list[tuple[str, bool, str]] = []

    def record(name: str, detail: str) -> None:
        results.append((name, True, detail))
        print(f"[PASS] {name}: {detail}", flush=True)

    try:
        lab_root = Path(tmpdir.name)
        cert_dir = lab_root / "certs"
        cert_path, key_path = generate_lab_tls_cert(out_dir=cert_dir, lan_ips=[])
        cert_pin = compute_cert_sha256(cert_path)
        assert len(cert_pin) == 64

        policy_secret = secrets.token_urlsafe(32)
        jwt_secret = secrets.token_urlsafe(32)
        cmd_master = secrets.token_hex(32)

        os.environ["DEVICE_JWT_SECRET"] = jwt_secret
        os.environ["POLICY_HMAC_SECRET"] = policy_secret
        os.environ["COMMAND_HMAC_MASTER_KEY"] = cmd_master
        os.environ.pop("SERVER_AES_GCM_KEY", None)
        os.environ["RATE_LIMIT_MAX_REQUESTS"] = "500"
        os.environ["AUTH_RATE_LIMIT_MAX_REQUESTS"] = "500"
        os.environ["OGK_TLS_CA_FILE"] = str(cert_path)
        os.environ["OGK_CERT_SHA256"] = cert_pin
        os.environ.pop("COOKIE_SECURE", None)

        os.chdir(lab_root)
        port = _free_port()
        origin = f"https://127.0.0.1:{port}"
        ws_url = f"wss://127.0.0.1:{port}/ws/device"

        config = build_tls_uvicorn_config(
            host="127.0.0.1",
            port=port,
            certfile=cert_path,
            keyfile=key_path,
        )
        assert config.ssl is not None and config.ssl.minimum_version == ssl.TLSVersion.TLSv1_2
        assert os.environ.get("COOKIE_SECURE") == "true"

        import database  # noqa: E402
        import main as server_main  # noqa: E402
        import models  # noqa: E402
        from services.retention_service import purge_expired_activity_data  # noqa: E402
        from services.totp_service import generate_totp_code  # noqa: E402

        uv_server = uvicorn.Server(config)
        uv_thread = threading.Thread(target=uv_server.run, daemon=True)
        uv_thread.start()
        if not _wait_until(lambda: bool(uv_server.started), timeout=10.0):
            raise RuntimeError("TLS Uvicorn server failed to start within 10s")

        # --- Check 1: F5.04 TLS 1.2+ & Agent Cert Pinning ---
        os.environ["OGK_CERT_SHA256"] = "0" * 64
        try:
            request_json(f"{origin}/health")
            raise AssertionError("Expected wrong pin HTTPS request to fail")
        except URLError as exc:
            assert isinstance(exc.reason, ssl.SSLCertVerificationError)
            assert "pin mismatch" in str(exc.reason)

        wrong_pin_ctx = PinnedContext()
        try:
            with ws_connect(ws_url, ssl=wrong_pin_ctx, open_timeout=5):
                raise AssertionError("Expected wrong pin WSS handshake to fail")
        except ssl.SSLCertVerificationError as exc:
            assert "pin mismatch" in str(exc)

        os.environ["OGK_CERT_SHA256"] = cert_pin
        health = request_json(f"{origin}/health")
        assert health == {"status": "healthy"}, f"Unexpected health payload: {health}"

        good_ctx = PinnedContext()
        with socket.create_connection(("127.0.0.1", port), timeout=5) as raw_sock:
            with good_ctx.wrap_socket(raw_sock, server_hostname="127.0.0.1") as tls_sock:
                tls_version = tls_sock.version()
        assert tls_version in ("TLSv1.2", "TLSv1.3"), f"Unexpected TLS version: {tls_version}"
        record(
            "Check 1 (F5.04 TLS 1.2+ & Pinning)",
            f"wrong pin rejected on HTTPS/WSS; accepted negotiated {tls_version}",
        )

        # --- Check 2: F5.01, F5.02, F5.03, F5.07 Parent Auth, Cookie Secure, CSRF, TOTP, Lockout, Logout, IDOR ---
        parent_a_client = _HttpsClient(origin, good_ctx)
        user_a = f"parent_a_{secrets.token_hex(4)}"
        pass_a = "StrongPass123!"

        st, _, _ = parent_a_client.request("POST", "/parents", json_body={"username": user_a, "password": "short"})
        assert st == 422, f"Expected 422 for short password, got {st}"

        st, body_pa, _ = parent_a_client.request("POST", "/parents", json_body={"username": user_a, "password": pass_a})
        assert st == 201
        parent_a_id = body_pa["id"]

        with database.SessionLocal() as db:
            p_row = db.get(models.Parent, parent_a_id)
            assert p_row is not None and p_row.password_hash.startswith("$argon2id$")

        st, login_a, login_headers = parent_a_client.request(
            "POST", "/auth/login", json_body={"username": user_a, "password": pass_a}
        )
        assert st == 200
        set_cookie_raw = login_headers.get("set-cookie", "").lower()
        assert "httponly" in set_cookie_raw
        assert "secure" in set_cookie_raw
        assert "samesite=lax" in set_cookie_raw
        csrf_a = {"X-CSRF-Token": login_a["csrf_token"]}
        cookie_a_str = _extract_session_cookie(login_headers["set-cookie"])

        st, _, _ = parent_a_client.request(
            "POST", f"/parents/{parent_a_id}/children", json_body={"display_name": "Should Fail"}
        )
        assert st == 403

        st, child_a, _ = parent_a_client.request(
            "POST", f"/parents/{parent_a_id}/children", headers=csrf_a, json_body={"display_name": "Kid A"}
        )
        assert st == 201
        child_a_id = child_a["id"]

        # TOTP 2FA lifecycle
        st, totp_setup, _ = parent_a_client.request("POST", "/auth/totp/setup", headers=csrf_a)
        assert st == 200
        totp_secret = totp_setup["secret"]
        wrong_otp = "000000" if generate_totp_code(totp_secret) != "000000" else "999999"

        st, _, _ = parent_a_client.request(
            "POST", "/auth/totp/enable", headers=csrf_a, json_body={"otp_code": wrong_otp}
        )
        assert st == 401

        st, totp_on, _ = parent_a_client.request(
            "POST", "/auth/totp/enable", headers=csrf_a, json_body={"otp_code": generate_totp_code(totp_secret)}
        )
        assert st == 200 and totp_on["totp_enabled"] is True

        totp_login_client = _HttpsClient(origin, good_ctx)
        st, _, _ = totp_login_client.request("POST", "/auth/login", json_body={"username": user_a, "password": pass_a})
        assert st == 401
        st, _, _ = totp_login_client.request(
            "POST", "/auth/login", json_body={"username": user_a, "password": pass_a, "otp_code": wrong_otp}
        )
        assert st == 401
        st, login_totp_ok, _ = totp_login_client.request(
            "POST",
            "/auth/login",
            json_body={"username": user_a, "password": pass_a, "otp_code": generate_totp_code(totp_secret)},
        )
        assert st == 200 and login_totp_ok["totp_enabled"] is True
        st, totp_off, _ = totp_login_client.request(
            "POST",
            "/auth/totp/disable",
            headers={"X-CSRF-Token": login_totp_ok["csrf_token"]},
            json_body={"otp_code": generate_totp_code(totp_secret)},
        )
        assert st == 200 and totp_off["totp_enabled"] is False

        # Lockout after 5 failed attempts
        lock_user = f"parent_lock_{secrets.token_hex(4)}"
        lock_client = _HttpsClient(origin, good_ctx)
        st, _, _ = lock_client.request("POST", "/parents", json_body={"username": lock_user, "password": pass_a})
        assert st == 201
        for attempt in range(4):
            st, _, _ = lock_client.request(
                "POST", "/auth/login", json_body={"username": lock_user, "password": "WrongPassword123!"}
            )
            assert st == 401, f"Expected 401 on attempt {attempt + 1}, got {st}"
        st, _, _ = lock_client.request(
            "POST", "/auth/login", json_body={"username": lock_user, "password": "WrongPassword123!"}
        )
        assert st == 403, f"Expected 403 on 5th failed login, got {st}"

        # Logout invalidates old cookie
        logout_client = _HttpsClient(origin, good_ctx)
        st, _, _ = logout_client.request(
            "POST", "/auth/logout", headers=csrf_a, raw_cookie=cookie_a_str
        )
        assert st == 200
        st, _, _ = logout_client.request(
            "GET", f"/children/{child_a_id}/reports", raw_cookie=cookie_a_str
        )
        assert st == 401

        # Fresh login for Parent A for remaining checks
        st, login_a, _ = parent_a_client.request(
            "POST", "/auth/login", json_body={"username": user_a, "password": pass_a}
        )
        assert st == 200
        csrf_a = {"X-CSRF-Token": login_a["csrf_token"]}

        # --- Check 3: F4.02, F4.06, F5.05, F1.07 Enrollment, Policy HMAC + AppBudget, Refresh Rotation ---
        st, code_resp, _ = parent_a_client.request(
            "POST", "/enrollment-codes", headers=csrf_a, json_body={"child_id": child_a_id}
        )
        assert st == 201 and len(code_resp["enrollment_code"]) == 8

        enrolled = request_json(
            f"{origin}/devices/enroll",
            method="POST",
            payload={
                "enrollment_code": code_resp["enrollment_code"],
                "device_name": "T20-Lab-PC",
                "fingerprint": f"fp-{secrets.token_hex(8)}",
            },
        )
        device_id = enrolled["device_id"]
        access_token = enrolled["access_token"]
        refresh_token = enrolled["refresh_token"]
        device_secret = enrolled["device_secret"]
        command_key = bytes.fromhex(enrolled["command_key"])

        with database.SessionLocal() as db:
            cred = db.query(models.DeviceCredential).filter_by(device_id=device_id).first()
            assert cred is not None
            assert len(cred.device_secret_hash) == 64
            assert device_secret not in cred.device_secret_hash

        # Parent B IDOR checks against Child A and Device A
        parent_b_client = _HttpsClient(origin, good_ctx)
        user_b = f"parent_b_{secrets.token_hex(4)}"
        st, _, _ = parent_b_client.request("POST", "/parents", json_body={"username": user_b, "password": pass_a})
        assert st == 201
        st, login_b, _ = parent_b_client.request("POST", "/auth/login", json_body={"username": user_b, "password": pass_a})
        assert st == 200
        csrf_b = {"X-CSRF-Token": login_b["csrf_token"]}

        st, _, _ = parent_b_client.request("GET", f"/children/{child_a_id}/reports")
        assert st == 404
        st, _, _ = parent_b_client.request(
            "POST", f"/devices/{device_id}/commands", headers=csrf_b, json_body={"command_type": "lock"}
        )
        assert st == 404
        st, _, _ = parent_b_client.request(
            "DELETE",
            f"/children/{child_a_id}/data",
            headers={**csrf_b, "Idempotency-Key": str(uuid4())},
        )
        assert st == 404
        record(
            "Check 2 (F5.01/F5.02/F5.03/F5.07 Auth/TOTP/CSRF/Lockout/IDOR)",
            "Argon2id, Secure HttpOnly SameSite=Lax, CSRF 403, TOTP 2FA, 5-fail 403, logout 401, IDOR 404",
        )

        # Ensure initial policy exists, then update with app_budgets
        initial_policy = request_json(f"{origin}/devices/policy", access_token=access_token)
        assert initial_policy["version"] >= 1

        st, updated_pol, _ = parent_a_client.request(
            "PUT",
            f"/children/{child_a_id}/policy",
            headers=csrf_a,
            json_body={
                "content": {
                    "daily_quota_minutes": {"weekday": 90, "weekend": 120},
                    "schedule": [[1] * 48 for _ in range(7)],
                    "grace_period_sec": 60,
                    "app_budgets": [
                        {"group_id": "study", "limit_minutes": 120, "apps": [{"process_name": "code.exe"}]},
                        {"group_id": "game", "limit_minutes": 45, "apps": [{"process_name": "game.exe"}]},
                    ],
                }
            },
        )
        assert st == 200
        fetched_pol = request_json(f"{origin}/devices/policy", access_token=access_token)
        adapted = adapt_server_policy(fetched_pol, child_id=child_a_id, hmac_key=policy_secret.encode("utf-8"))
        assert adapted["version"] == updated_pol["version"]
        assert len(fetched_pol["content"]["app_budgets"]) == 2

        # Expired access token -> 401 -> refresh rotation -> old refresh 401
        old_exp = server_main.ACCESS_TOKEN_EXPIRE_SECONDS
        try:
            server_main.ACCESS_TOKEN_EXPIRE_SECONDS = -1
            expired_access = server_main.create_access_token(device_id)
        finally:
            server_main.ACCESS_TOKEN_EXPIRE_SECONDS = old_exp

        st, _, _ = parent_a_client.request(
            "POST",
            "/devices/heartbeat",
            headers={"Authorization": f"Bearer {expired_access}"},
            json_body={"status": "online", "quota_used_sec": 0, "policy_version": updated_pol["version"]},
        )
        assert st == 401

        refreshed = request_json(
            f"{origin}/devices/refresh",
            method="POST",
            payload={"refresh_token": refresh_token},
        )
        old_refresh = refresh_token
        access_token = refreshed["access_token"]
        refresh_token = refreshed["refresh_token"]

        st, _, _ = parent_a_client.request(
            "POST", "/devices/refresh", json_body={"refresh_token": old_refresh}
        )
        assert st == 401

        hb_ok = request_json(
            f"{origin}/devices/heartbeat",
            method="POST",
            access_token=access_token,
            payload={"status": "online", "quota_used_sec": 0, "policy_version": updated_pol["version"]},
        )
        assert hb_ok["needs_policy_update"] is False
        record(
            "Check 3 (F4.02/F4.06/F5.05/F1.07 Enroll/Policy/Refresh)",
            "secret hashed, app_budgets HMAC verified, expired access refreshed, old refresh rejected",
        )

        # --- Check 4: Live WSS <5s, Offline Fallback, Batch Idempotency, Reports/Audits, Reward 1x, Retention, Purge, Revoke ---
        latencies_ms: list[float] = []
        ws_headers = {"Authorization": f"Bearer {access_token}"}
        with ws_connect(ws_url, ssl=good_ctx, additional_headers=ws_headers, open_timeout=5) as ws:
            for cmd_body in (
                {"command_type": "lock"},
                {"command_type": "unlock"},
                {"command_type": "add_time", "minutes": 15},
            ):
                t0 = time.perf_counter()
                st, cmd_resp, _ = parent_a_client.request(
                    "POST", f"/devices/{device_id}/commands", headers=csrf_a, json_body=cmd_body
                )
                assert st == 200
                msg = json.loads(ws.recv(timeout=5))
                latency = (time.perf_counter() - t0) * 1000.0
                latencies_ms.append(latency)
                assert latency < 5000.0
                fields, _, _ = verify_command(msg, command_key, device_id)
                assert fields["command_id"] == cmd_resp["id"]
                assert fields["command_type"] == cmd_body["command_type"]
                ws.send(json.dumps({"type": "ack", "command_id": cmd_resp["id"]}))
                ack_ok = json.loads(ws.recv(timeout=5))
                assert ack_ok == {"type": "ack_ok", "command_id": cmd_resp["id"]}

        # Offline fallback via heartbeat + HTTP command result
        st, offline_cmd, _ = parent_a_client.request(
            "POST", f"/devices/{device_id}/commands", headers=csrf_a, json_body={"command_type": "lock"}
        )
        assert st == 200
        hb_cmd = request_json(
            f"{origin}/devices/heartbeat",
            method="POST",
            access_token=access_token,
            payload={"status": "online", "quota_used_sec": 0, "policy_version": updated_pol["version"]},
        )
        assert len(hb_cmd["pending_commands"]) == 1
        env = hb_cmd["pending_commands"][0]
        verify_command(env, command_key, device_id)
        assert env["command_id"] == offline_cmd["id"]
        ack_http = request_json(
            f"{origin}/devices/commands/result",
            method="POST",
            access_token=access_token,
            payload={"type": "ack", "command_id": offline_cmd["id"]},
        )
        assert ack_http == {"type": "ack_ok", "command_id": offline_cmd["id"]}

        # Offline event batch idempotency
        now_utc = datetime.now(timezone.utc)
        batch_payload = {
            "purge_epoch": 0,
            "events": [
                {
                    "ts": now_utc.isoformat(),
                    "device_id": device_id,
                    "child_id": child_a_id,
                    "type": "app_stop",
                    "subject": "code.exe",
                    "duration_sec": 600,
                    "policy_id": updated_pol["policy_id"],
                    "client_event_id": str(uuid4()),
                },
                {
                    "ts": now_utc.isoformat(),
                    "device_id": device_id,
                    "child_id": child_a_id,
                    "type": "blocked_domain",
                    "subject": "bad.example",
                    "duration_sec": 0,
                    "policy_id": updated_pol["policy_id"],
                    "client_event_id": str(uuid4()),
                },
            ],
        }
        b1 = request_json(
            f"{origin}/events/batch", method="POST", access_token=access_token, payload=batch_payload
        )
        b2 = request_json(
            f"{origin}/events/batch", method="POST", access_token=access_token, payload=batch_payload
        )
        assert b1["inserted"] == 2 and b1["skipped"] == 0
        assert b2["inserted"] == 0 and b2["skipped"] == 2

        # Reports & Audits parity between Parent and Child
        st, p_rep, _ = parent_a_client.request("GET", f"/children/{child_a_id}/reports?period=day&timezone=Asia/Ho_Chi_Minh")
        assert st == 200
        c_rep = request_json(f"{origin}/devices/reports?period=day&timezone=Asia/Ho_Chi_Minh", access_token=access_token)
        assert p_rep == c_rep and p_rep["total_duration_sec"] == 600

        st, p_aud, _ = parent_a_client.request("GET", f"/children/{child_a_id}/audits")
        assert st == 200
        c_aud = request_json(f"{origin}/devices/audits", access_token=access_token)
        assert p_aud == c_aud and p_aud["total"] >= 1

        # Idempotent Reward Task
        st, rew, _ = parent_a_client.request(
            "POST",
            f"/children/{child_a_id}/devices/{device_id}/rewards",
            headers=csrf_a,
            json_body={"title": "Finish math", "reward_min": 15},
        )
        assert st == 201
        reward_id = rew["id"]
        request_json(f"{origin}/devices/rewards/{reward_id}/complete", method="POST", access_token=access_token)
        st, app1, _ = parent_a_client.request(
            "POST",
            f"/children/{child_a_id}/devices/{device_id}/rewards/{reward_id}/approve",
            headers=csrf_a,
        )
        st2, app2, _ = parent_a_client.request(
            "POST",
            f"/children/{child_a_id}/devices/{device_id}/rewards/{reward_id}/approve",
            headers=csrf_a,
        )
        assert st == 200 and st2 == 200 and app1["command_id"] == app2["command_id"]
        with database.SessionLocal() as db:
            add_cmds = db.query(models.DeviceCommand).filter_by(device_id=device_id, command_type="add_time").all()
            matching = [c for c in add_cmds if json.loads(c.payload).get("reward_id") == reward_id]
            assert len(matching) == 1
        # Deliver reward command via heartbeat, verify signature, and ACK so later heartbeat only shows purge_events
        hb_rew = request_json(
            f"{origin}/devices/heartbeat",
            method="POST",
            access_token=access_token,
            payload={"status": "online", "quota_used_sec": 0, "policy_version": updated_pol["version"]},
        )
        rew_cmds = [c for c in hb_rew["pending_commands"] if c["command_id"] == app1["command_id"]]
        assert len(rew_cmds) == 1
        verify_command(rew_cmds[0], command_key, device_id)
        request_json(
            f"{origin}/devices/commands/result",
            method="POST",
            access_token=access_token,
            payload={"type": "ack", "command_id": app1["command_id"]},
        )

        # Retention 90 days
        old_ts = now_utc - timedelta(days=95)
        with database.SessionLocal() as db:
            db.add(models.Event(ts=old_ts, device_id=device_id, child_id=child_a_id, type="app_start", subject="old.exe", duration_sec=5))
            db.commit()
            ret = purge_expired_activity_data(db, retention_days=90, now=now_utc)
            assert ret["deleted_events"] == 1
            assert db.query(models.Event).filter_by(child_id=child_a_id).count() == 2

        # Activity Purge -> 202, server events deleted, offline heartbeat receives purge_events
        st, purge_resp, _ = parent_a_client.request(
            "DELETE",
            f"/children/{child_a_id}/data",
            headers={**csrf_a, "Idempotency-Key": str(uuid4())},
        )
        assert st == 202 and purge_resp["purge_epoch"] == 1
        with database.SessionLocal() as db:
            assert db.query(models.Event).filter_by(child_id=child_a_id).count() == 0
        hb_purge = request_json(
            f"{origin}/devices/heartbeat",
            method="POST",
            access_token=access_token,
            payload={"status": "online", "quota_used_sec": 0, "policy_version": updated_pol["version"]},
        )
        purge_cmds = [c for c in hb_purge["pending_commands"] if c["command_type"] == "purge_events"]
        assert len(purge_cmds) == 1
        assert purge_cmds[0]["payload"] == {"child_id": child_a_id, "purge_epoch": 1}

        # Revoke closes live WSS immediately with 1008
        with ws_connect(ws_url, ssl=good_ctx, additional_headers=ws_headers, open_timeout=5) as ws:
            st, rev_resp, _ = parent_a_client.request(
                "POST", f"/devices/{device_id}/revoke", headers=csrf_a
            )
            assert st == 200 and rev_resp["ws_closed"] is True
            try:
                ws.recv(timeout=5)
                raise AssertionError("Expected revoked WebSocket to close")
            except ConnectionClosed as exc:
                assert exc.rcvd is not None and exc.rcvd.code == 1008

        st, _, _ = parent_a_client.request("POST", "/devices/refresh", json_body={"refresh_token": refresh_token})
        assert st == 401
        st, _, _ = parent_a_client.request(
            "POST",
            "/devices/heartbeat",
            headers={"Authorization": f"Bearer {access_token}"},
            json_body={"status": "online", "quota_used_sec": 0, "policy_version": updated_pol["version"]},
        )
        assert st == 401

        max_lat = max(latencies_ms)
        avg_lat = sum(latencies_ms) / len(latencies_ms)
        record(
            "Check 4 (T08/T11/T17 Live WSS/Offline/Batch/Reports/Reward/Retention/Purge/Revoke)",
            f"WSS 3 cmds avg={avg_lat:.1f}ms max={max_lat:.1f}ms (<5000ms); revoke closed WSS 1008",
        )

        # --- Check 5: F4.08 Policy Expiry Fail-Closed ---
        exp_unconfirmed = PolicyExpiry(None, wall=1_000.0, monotonic=10.0)
        assert exp_unconfirmed.observe(wall=1_000.0, monotonic=10.0) == "policy_unconfirmed"

        exp_old = PolicyExpiry(PolicyConfirmation(confirmed_at=1_000.0, observed_until=1_000.0), wall=1_000.0, monotonic=10.0)
        assert exp_old.observe(wall=1_000.0 + VALIDITY_SECONDS, monotonic=10.0) == "policy_expired"

        exp_rollback = PolicyExpiry(PolicyConfirmation(confirmed_at=20_000.0, observed_until=20_000.0), wall=20_000.0, monotonic=10.0)
        assert exp_rollback.observe(wall=20_000.0 - 10_800.0, monotonic=11.0) == "policy_clock_rollback"
        record(
            "Check 5 (F4.08 PolicyExpiry Fail-Closed)",
            "policy_unconfirmed, policy_expired (+7d), policy_clock_rollback (-3h) all enforced",
        )

        print(f"\nALL T20 SERVER LAB CHECKS PASSED ({len(results)}/5)", flush=True)
        return 0
    finally:
        if uv_server is not None:
            uv_server.should_exit = True
        if uv_thread is not None:
            uv_thread.join(timeout=5)
        os.chdir(old_cwd)
        if "database" in sys.modules:
            sys.modules["database"].engine.dispose()
        tmpdir.cleanup()


if __name__ == "__main__":
    raise SystemExit(run_verification())
