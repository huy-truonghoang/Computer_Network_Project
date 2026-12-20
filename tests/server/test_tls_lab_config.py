import ipaddress
import os
from pathlib import Path
import ssl
import sys

from cryptography import x509

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "scripts"))

os.environ.setdefault("DEVICE_JWT_SECRET", "test-device-jwt-secret-for-tls")
os.environ.setdefault("POLICY_HMAC_SECRET", "test-policy-hmac-secret-for-tls")

from generate_lab_tls_cert import generate_lab_tls_cert  # noqa: E402
from run_server_tls import build_tls_uvicorn_config  # noqa: E402


def test_generate_lab_tls_cert_and_uvicorn_tls12(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("COOKIE_SECURE", raising=False)

    cert_path, key_path = generate_lab_tls_cert(
        out_dir=tmp_path,
        lan_ips=["192.168.10.25"],
        dns_names=["ogk.local"],
    )
    assert cert_path.exists()
    assert key_path.exists()

    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    dns_names = set(san.get_values_for_type(x509.DNSName))
    ip_addrs = set(san.get_values_for_type(x509.IPAddress))

    assert "localhost" in dns_names
    assert "ogk.local" in dns_names
    assert ipaddress.ip_address("127.0.0.1") in ip_addrs
    assert ipaddress.ip_address("192.168.10.25") in ip_addrs

    config = build_tls_uvicorn_config(
        host="127.0.0.1",
        port=8443,
        certfile=cert_path,
        keyfile=key_path,
    )
    assert config.ssl is not None
    assert config.ssl.minimum_version == ssl.TLSVersion.TLSv1_2
    assert os.environ.get("COOKIE_SECURE") == "true"
