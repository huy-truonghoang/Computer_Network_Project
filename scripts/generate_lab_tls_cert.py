import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
from pathlib import Path
import shutil
import socket
import ssl
import subprocess


def detect_lan_ips() -> list[str]:
    """Tự động phát hiện IP LAN IPv4 của máy hiện tại."""
    ips: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addr = info[4][0]
            if not addr.startswith("127."):
                ips.add(addr)
    except OSError:
        pass

    # Fallback bằng UDP connect giả lập (không gửi gói tin)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            addr = sock.getsockname()[0]
            if not addr.startswith("127."):
                ips.add(addr)
    except OSError:
        pass

    return sorted(ips)


def compute_cert_sha256(cert_path: Path) -> str:
    """Tính mã băm SHA-256 (64 ký tự hex) trên DER cert lá cho OGK_CERT_SHA256."""
    pem_text = cert_path.read_text(encoding="utf-8")
    der_bytes = ssl.PEM_cert_to_DER_cert(pem_text)
    return hashlib.sha256(der_bytes).hexdigest()


def _normalize_san_values(
    lan_ips: list[str] | None,
    dns_names: list[str] | None,
) -> tuple[list[str], list[str]]:
    clean_dns: list[str] = []
    seen_dns: set[str] = set()
    for name in ["localhost", *(dns_names or [])]:
        clean = name.strip()
        if clean and clean not in seen_dns:
            seen_dns.add(clean)
            clean_dns.append(clean)

    clean_ips: list[str] = []
    seen_ips: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    all_ips = ["127.0.0.1", "::1", *(lan_ips if lan_ips is not None else detect_lan_ips())]
    for raw_ip in all_ips:
        clean_ip = raw_ip.strip()
        if not clean_ip:
            continue
        ip_obj = ipaddress.ip_address(clean_ip)
        if ip_obj not in seen_ips:
            seen_ips.add(ip_obj)
            clean_ips.append(str(ip_obj))

    return clean_dns, clean_ips


def _find_openssl() -> str | None:
    found = shutil.which("openssl")
    if found:
        return found
    msys_openssl = Path(r"C:\msys64\ucrt64\bin\openssl.exe")
    if msys_openssl.exists():
        return str(msys_openssl)
    return None


def _generate_with_cryptography(
    cert_path: Path,
    key_path: Path,
    dns_list: list[str],
    ip_list: list[str],
    days_valid: int,
) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    private_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    )

    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "VN"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "OpenGuard Kids Lab"),
            x509.NameAttribute(NameOID.COMMON_NAME, "ogk-lab-server"),
        ]
    )

    san_entries: list[x509.GeneralName] = [x509.DNSName(name) for name in dns_list]
    san_entries.extend(x509.IPAddress(ipaddress.ip_address(addr)) for addr in ip_list)

    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=days_valid))
        .add_extension(
            # Self-signed CA dùng trực tiếp qua OGK_TLS_CA_FILE cần CA:TRUE + keyCertSign
            # để tương thích OpenSSL 3.x / Python 3.13+ VERIFY_X509_STRICT.
            x509.BasicConstraints(ca=True, path_length=0),
            critical=True,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_encipherment=True,
                content_commitment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .add_extension(
            x509.SubjectAlternativeName(san_entries),
            critical=False,
        )
        .sign(private_key, hashes.SHA256())
    )

    key_path.write_bytes(
        private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def _generate_with_openssl(
    openssl_bin: str,
    cert_path: Path,
    key_path: Path,
    dns_list: list[str],
    ip_list: list[str],
    days_valid: int,
) -> None:
    san_items = [f"DNS:{name}" for name in dns_list] + [f"IP:{addr}" for addr in ip_list]
    san_ext = ",".join(san_items)
    cmd = [
        openssl_bin,
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-sha256",
        "-days",
        str(days_valid),
        "-subj",
        "/C=VN/O=OpenGuard Kids Lab/CN=ogk-lab-server",
        "-addext",
        "basicConstraints=critical,CA:TRUE,pathlen:0",
        "-addext",
        "keyUsage=critical,digitalSignature,keyEncipherment,keyCertSign",
        "-addext",
        "extendedKeyUsage=serverAuth",
        "-addext",
        f"subjectAltName={san_ext}",
        "-keyout",
        str(key_path),
        "-out",
        str(cert_path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)


def generate_lab_tls_cert(
    out_dir: Path,
    lan_ips: list[str] | None = None,
    dns_names: list[str] | None = None,
    days_valid: int = 365,
) -> tuple[Path, Path]:
    """Tạo cặp chứng chỉ TLS lab (server.crt, server.key) có SAN cho localhost, 127.0.0.1 và IP LAN."""
    out_dir.mkdir(parents=True, exist_ok=True)
    cert_path = out_dir / "server.crt"
    key_path = out_dir / "server.key"

    dns_list, ip_list = _normalize_san_values(lan_ips=lan_ips, dns_names=dns_names)

    try:
        _generate_with_cryptography(
            cert_path=cert_path,
            key_path=key_path,
            dns_list=dns_list,
            ip_list=ip_list,
            days_valid=days_valid,
        )
    except ImportError:
        openssl_bin = _find_openssl()
        if not openssl_bin:
            raise RuntimeError(
                "Cần cài gói 'cryptography' hoặc có OpenSSL CLI trong PATH "
                "(hoặc C:\\msys64\\ucrt64\\bin\\openssl.exe) để tạo chứng chỉ TLS lab."
            )
        _generate_with_openssl(
            openssl_bin=openssl_bin,
            cert_path=cert_path,
            key_path=key_path,
            dns_list=dns_list,
            ip_list=ip_list,
            days_valid=days_valid,
        )

    return cert_path, key_path


def main():
    parser = argparse.ArgumentParser(
        description="Tạo chứng chỉ TLS lab tự ký có SAN cho localhost, 127.0.0.1 và IP LAN."
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "server" / "certs",
        help="Thư mục lưu server.crt và server.key (mặc định: server/certs)",
    )
    parser.add_argument(
        "--lan-ip",
        action="append",
        dest="lan_ips",
        default=None,
        help="IP LAN bổ sung vào SAN (có thể truyền nhiều lần; mặc định tự phát hiện)",
    )
    parser.add_argument(
        "--dns",
        action="append",
        dest="dns_names",
        default=None,
        help="Tên miền nội bộ bổ sung vào SAN (mặc định luôn có localhost)",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=365,
        help="Số ngày hiệu lực của chứng chỉ (mặc định: 365)",
    )
    args = parser.parse_args()

    lan_ips = args.lan_ips if args.lan_ips is not None else detect_lan_ips()
    cert_path, key_path = generate_lab_tls_cert(
        out_dir=args.out_dir,
        lan_ips=lan_ips,
        dns_names=args.dns_names,
        days_valid=args.days,
    )
    cert_pin = compute_cert_sha256(cert_path)
    print("Da tao chung chi TLS lab:")
    print(f"  - Cert           : {cert_path}")
    print(f"  - Key            : {key_path}")
    print(f"  - SAN IPs        : 127.0.0.1, ::1{', ' + ', '.join(lan_ips) if lan_ips else ''}")
    print(f"  - OGK_CERT_SHA256: {cert_pin}")


if __name__ == "__main__":
    main()
