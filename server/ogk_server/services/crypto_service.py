import base64
import binascii
import os
from sqlalchemy import Text, text
from sqlalchemy.types import TypeDecorator

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

AES_GCM_KEY_SIZE = 32
AES_GCM_NONCE_SIZE = 12
AES_GCM_TAG_SIZE = 16


def get_aes_gcm_key() -> bytes:
    """Đọc khóa AES-256-GCM (32 byte) từ biến môi trường SERVER_AES_GCM_KEY."""
    raw = os.environ.get("SERVER_AES_GCM_KEY")
    if not raw:
        raise RuntimeError("SERVER_AES_GCM_KEY chưa được cấu hình")

    raw = raw.strip()

    # 1. Dạng hex 64 ký tự (32 byte)
    if len(raw) == 64:
        try:
            key = bytes.fromhex(raw)
            if len(key) == AES_GCM_KEY_SIZE:
                return key
        except ValueError:
            pass

    # 2. Dạng chuỗi UTF-8 đúng 32 byte
    raw_bytes = raw.encode("utf-8")
    if len(raw_bytes) == AES_GCM_KEY_SIZE:
        return raw_bytes

    # 3. Dạng base64 / urlsafe-base64 giải mã ra 32 byte
    for decoder in (base64.urlsafe_b64decode, base64.b64decode):
        try:
            padded = raw + "=" * (-len(raw) % 4)
            decoded = decoder(padded)
            if len(decoded) == AES_GCM_KEY_SIZE:
                return decoded
        except (binascii.Error, ValueError):
            continue

    raise ValueError("SERVER_AES_GCM_KEY phải giải mã ra đúng 32 byte (AES-256)")


def encrypt_aes_gcm(
    plaintext: str | bytes,
    associated_data: bytes | None = None,
) -> str:
    """Mã hóa dữ liệu bằng AES-256-GCM với nonce 12-byte ngẫu nhiên."""
    key = get_aes_gcm_key()
    nonce = os.urandom(AES_GCM_NONCE_SIZE)
    data = plaintext.encode("utf-8") if isinstance(plaintext, str) else plaintext
    ciphertext_with_tag = AESGCM(key).encrypt(nonce, data, associated_data)
    return base64.urlsafe_b64encode(nonce + ciphertext_with_tag).decode("utf-8")


def decrypt_aes_gcm(
    token: str,
    associated_data: bytes | None = None,
) -> str:
    """Giải mã và xác thực tag toàn vẹn GCM; ném InvalidTag nếu bị sửa đổi."""
    key = get_aes_gcm_key()
    try:
        padded = token + "=" * (-len(token) % 4)
        raw = base64.urlsafe_b64decode(padded)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Ciphertext AES-GCM không đúng định dạng base64") from exc

    if len(raw) < AES_GCM_NONCE_SIZE + AES_GCM_TAG_SIZE:
        raise ValueError("Ciphertext AES-GCM quá ngắn hoặc bị hỏng")

    nonce = raw[:AES_GCM_NONCE_SIZE]
    ciphertext_with_tag = raw[AES_GCM_NONCE_SIZE:]
    plaintext_bytes = AESGCM(key).decrypt(nonce, ciphertext_with_tag, associated_data)
    return plaintext_bytes.decode("utf-8")





class ProtectedText(TypeDecorator):
    """AES-GCM envelope. Bind the ciphertext to the column, never to UI input."""
    impl = Text
    cache_ok = True

    def __init__(self, scope):
        self.scope = scope
        super().__init__()

    def process_bind_param(self, value, dialect):
        return None if value is None else "ogk1:" + encrypt_aes_gcm(value, self.scope.encode())

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if not value.startswith("ogk1:"):
            raise ValueError("Legacy data needs startup migration")
        return decrypt_aes_gcm(value[5:], self.scope.encode())


def fingerprint_id(value):
    import hashlib
    return "sha256:" + hashlib.sha256(value.encode()).hexdigest()


def migrate_protected_fields(engine):
    """All-or-nothing migration of the existing SQLite file, before serving."""
    get_aes_gcm_key()
    with engine.begin() as db:
        db.exec_driver_sql("BEGIN IMMEDIATE")
        db.exec_driver_sql("CREATE TABLE IF NOT EXISTS key_check (id INTEGER PRIMARY KEY, token TEXT NOT NULL)")
        probe = db.scalar(text("SELECT token FROM key_check WHERE id=1"))
        if probe is None:
            db.execute(text("INSERT INTO key_check VALUES (1,:v)"),
                       {"v": encrypt_aes_gcm("OGK", b"key-check")})
        elif decrypt_aes_gcm(probe, b"key-check") != "OGK":
            raise RuntimeError("Wrong database encryption key")
        for table, column in (("children","display_name"), ("devices","device_name"),
                              ("child_requests","target"), ("child_requests","reason"),
                              ("child_requests","review_note"), ("reward_tasks","title")):
            scope = f"{table}.{column}".encode()
            rows = db.exec_driver_sql(f"SELECT id,{column} FROM {table} WHERE {column} IS NOT NULL").all()
            for row_id, value in rows:
                if value.startswith("ogk1:"):
                    decrypt_aes_gcm(value[5:], scope)
                    continue
                db.execute(text(f"UPDATE {table} SET {column}=:v WHERE id=:id"),
                           {"v": "ogk1:" + encrypt_aes_gcm(value, scope), "id": row_id})
        for row_id, value in db.exec_driver_sql("SELECT id,fingerprint FROM devices").all():
            if not (value.startswith("sha256:") and len(value)==71):
                db.execute(text("UPDATE devices SET fingerprint=:v WHERE id=:id"),
                           {"id":row_id,"v":fingerprint_id(value)})
