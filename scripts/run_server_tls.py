import argparse
import os
from pathlib import Path
import ssl
import sys

import uvicorn

ROOT_DIR = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT_DIR / "server" / "ogk_server"
DEFAULT_CERT_DIR = ROOT_DIR / "server" / "certs"


def build_tls_uvicorn_config(
    host: str = "0.0.0.0",
    port: int = 8443,
    certfile: Path | None = None,
    keyfile: Path | None = None,
) -> uvicorn.Config:
    """Tạo cấu hình Uvicorn bật HTTPS/WSS và ép tối thiểu TLSv1_2."""
    cert_path = certfile or (DEFAULT_CERT_DIR / "server.crt")
    key_path = keyfile or (DEFAULT_CERT_DIR / "server.key")

    if not cert_path.exists() or not key_path.exists():
        raise FileNotFoundError(
            f"Không tìm thấy chứng chỉ TLS ({cert_path}, {key_path}). "
            "Hãy chạy scripts/generate_lab_tls_cert.py trước."
        )

    for path_str in (str(ROOT_DIR), str(SERVER_DIR)):
        if path_str not in sys.path:
            sys.path.insert(0, path_str)

    # Bật COOKIE_SECURE mặc định khi chạy qua HTTPS nếu người dùng chưa đặt
    os.environ.setdefault("COOKIE_SECURE", "true")

    config = uvicorn.Config(
        "main:app",
        host=host,
        port=port,
        ssl_keyfile=str(key_path),
        ssl_certfile=str(cert_path),
        ssl_version=ssl.PROTOCOL_TLS_SERVER,
    )
    config.load()
    if config.ssl is not None:
        config.ssl.minimum_version = ssl.TLSVersion.TLSv1_2
    return config


def main():
    parser = argparse.ArgumentParser(
        description="Chạy OGK Server với Uvicorn TLS 1.2+ (https:// và wss://)."
    )
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8443)
    parser.add_argument(
        "--certfile",
        type=Path,
        default=DEFAULT_CERT_DIR / "server.crt",
    )
    parser.add_argument(
        "--keyfile",
        type=Path,
        default=DEFAULT_CERT_DIR / "server.key",
    )
    args = parser.parse_args()

    config = build_tls_uvicorn_config(
        host=args.host,
        port=args.port,
        certfile=args.certfile,
        keyfile=args.keyfile,
    )
    server = uvicorn.Server(config)
    server.run()


if __name__ == "__main__":
    main()
