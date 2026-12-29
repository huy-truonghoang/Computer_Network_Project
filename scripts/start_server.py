"""Launch the product HTTPS server against one explicit lab data directory."""
import argparse
from getpass import getpass
import hashlib
import os
from pathlib import Path
import re
import ssl
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "server/ogk_server")]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--store", type=Path, required=True)
    p.add_argument("--cert", type=Path, required=True)
    p.add_argument("--key", type=Path, required=True)
    p.add_argument("--host", required=True)
    p.add_argument("--port", type=int, default=8000)
    args = p.parse_args()
    cert, key = args.cert.resolve(strict=True), args.key.resolve(strict=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    pem = cert.read_text("ascii").split("-----END CERTIFICATE-----", 1)[0] + "-----END CERTIFICATE-----"
    print("Agent leaf SHA-256:", hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest(), flush=True)
    names = ("SERVER_AES_GCM_KEY", "DEVICE_JWT_SECRET", "POLICY_HMAC_SECRET", "COMMAND_HMAC_MASTER_KEY")
    for name in names:
        if not os.getenv(name):
            os.environ[name] = getpass(name + ": ")
        if not re.fullmatch(r"[0-9a-fA-F]{64}", os.environ[name]):
            p.error(name + " must contain 64 hex characters")
    if len({os.environ[n].lower() for n in names}) != len(names):
        p.error("Use four independent keys")
    os.environ["OGK_REQUIRE_TLS"] = "1"
    args.store.mkdir(exist_ok=True, parents=True)
    os.chdir(args.store)
    import uvicorn
    uvicorn.run("main:app", host=args.host, port=args.port, ssl_certfile=str(cert),
                ssl_keyfile=str(key), proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
