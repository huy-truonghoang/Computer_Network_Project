import base64
import hashlib
import hmac
import os
import secrets
import struct
import time
from urllib.parse import quote

TOTP_PERIOD_SECONDS = 30
TOTP_DIGITS = 6
TOTP_ISSUER = "OpenGuardKids"


def generate_totp_secret(num_bytes: int = 20) -> str:
    """Sinh khóa bí mật Base32 chuẩn RFC 4226/6238 (không kèm dấu '=')."""
    raw = secrets.token_bytes(num_bytes)
    return base64.b32encode(raw).decode("ascii").rstrip("=")


def _decode_base32_secret(secret: str) -> bytes:
    cleaned = secret.strip().replace(" ", "").upper()
    padding = "=" * (-len(cleaned) % 8)
    return base64.b32decode(cleaned + padding, casefold=True)


def build_otpauth_uri(username: str, secret: str, issuer: str = TOTP_ISSUER) -> str:
    """Tạo otpauth:// URI chuẩn để ứng dụng Authenticator quét mã QR."""
    label = quote(f"{issuer}:{username}", safe=":")
    issuer_q = quote(issuer, safe="")
    return (
        f"otpauth://totp/{label}"
        f"?secret={secret}&issuer={issuer_q}&algorithm=SHA1"
        f"&digits={TOTP_DIGITS}&period={TOTP_PERIOD_SECONDS}"
    )


def generate_totp_code(
    secret: str,
    for_time: int | None = None,
    period: int = TOTP_PERIOD_SECONDS,
    digits: int = TOTP_DIGITS,
) -> str:
    """Tính mã OTP 6 chữ số theo chuẩn TOTP RFC 6238 (HMAC-SHA1)."""
    timestamp = int(time.time()) if for_time is None else int(for_time)
    counter = timestamp // period
    key = _decode_base32_secret(secret)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    otp = binary % (10 ** digits)
    return f"{otp:0{digits}d}"


def verify_totp_code(
    secret: str,
    otp_code: str,
    for_time: int | None = None,
    window: int = 1,
    period: int = TOTP_PERIOD_SECONDS,
    digits: int = TOTP_DIGITS,
) -> bool:
    """Xác thực mã OTP (cho phép lệch +-window bước thời gian 30 giây)."""
    if not isinstance(otp_code, str) or len(otp_code) != digits or not otp_code.isdigit():
        return False

    timestamp = int(time.time()) if for_time is None else int(for_time)
    for offset_step in range(-window, window + 1):
        candidate = generate_totp_code(
            secret,
            for_time=timestamp + offset_step * period,
            period=period,
            digits=digits,
        )
        if hmac.compare_digest(candidate, otp_code):
            return True
    return False


def protect_totp_secret(secret: str, parent_id: int) -> str:
    """Mã hóa TOTP secret bằng AES-GCM nếu SERVER_AES_GCM_KEY đã cấu hình."""
    if os.environ.get("SERVER_AES_GCM_KEY"):
        from services.crypto_service import encrypt_aes_gcm

        aad = f"parent-totp:{parent_id}".encode("utf-8")
        return "enc:" + encrypt_aes_gcm(secret, associated_data=aad)
    raise RuntimeError("SERVER_AES_GCM_KEY required")


def unprotect_totp_secret(stored_value: str, parent_id: int) -> str:
    """Giải mã TOTP secret đã lưu trong database."""
    if stored_value.startswith("enc:"):
        from services.crypto_service import decrypt_aes_gcm

        aad = f"parent-totp:{parent_id}".encode("utf-8")
        return decrypt_aes_gcm(stored_value[4:], associated_data=aad)
    raise ValueError("Expected an encrypted TOTP secret")
