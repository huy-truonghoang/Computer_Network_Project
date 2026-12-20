import os
from pathlib import Path
import sys

from cryptography.exceptions import InvalidTag
import pytest

ROOT_DIR = Path(__file__).resolve().parents[2]
SERVER_DIR = ROOT_DIR / "server" / "ogk_server"
for _p in (str(ROOT_DIR), str(SERVER_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from main import sign_policy  # noqa: E402
from services.crypto_service import decrypt_aes_gcm, encrypt_aes_gcm  # noqa: E402


def test_policy_hmac_secret_required(monkeypatch):
    monkeypatch.delenv("POLICY_HMAC_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="POLICY_HMAC_SECRET"):
        sign_policy({"grace_period_sec": 60}, 1)

    monkeypatch.setenv("POLICY_HMAC_SECRET", "unit-test-policy-secret")
    sig = sign_policy({"grace_period_sec": 60}, 1)
    assert isinstance(sig, str) and len(sig) == 64


def test_aes_gcm_encrypt_decrypt_and_tamper_detection(monkeypatch):
    monkeypatch.delenv("SERVER_AES_GCM_KEY", raising=False)
    with pytest.raises(RuntimeError, match="SERVER_AES_GCM_KEY"):
        encrypt_aes_gcm("secret-data")

    # 32-byte key ở dạng hex (64 ký tự)
    monkeypatch.setenv("SERVER_AES_GCM_KEY", os.urandom(32).hex())
    token1 = encrypt_aes_gcm("du-lieu-nhay-cam", associated_data=b"ctx:1")
    token2 = encrypt_aes_gcm("du-lieu-nhay-cam", associated_data=b"ctx:1")

    # Nonce 12-byte ngẫu nhiên nên 2 lần mã hóa cho ra ciphertext khác nhau
    assert token1 != token2
    assert decrypt_aes_gcm(token1, associated_data=b"ctx:1") == "du-lieu-nhay-cam"

    # Sai AAD -> InvalidTag
    with pytest.raises(InvalidTag):
        decrypt_aes_gcm(token1, associated_data=b"ctx:2")

    # Sửa đổi 1 ký tự trong ciphertext -> InvalidTag
    tampered = token1[:-2] + ("A" if token1[-2] != "A" else "B") + token1[-1]
    with pytest.raises(InvalidTag):
        decrypt_aes_gcm(tampered, associated_data=b"ctx:1")
