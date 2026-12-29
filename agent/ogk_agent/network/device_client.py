"""T05 device enrollment and authenticated requests on Windows."""

import argparse
from getpass import getpass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import socket
from tempfile import NamedTemporaryFile
import threading
from typing import TypedDict
from urllib.error import HTTPError
from urllib.parse import urlsplit
from uuid import uuid4

import pywintypes
import win32crypt

from agent.ogk_agent.network.http_client import request_json
from agent.ogk_agent.policy.server_policy import adapt_server_policy


PAIRING_FILE = "device-pairing.dpapi"
NO_DPAPI_UI = 1


class _RequestOptions(TypedDict, total=False):
    expected_status: int
    idempotency_key: str
    timeout: float


def server_origin(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname
    if (not host or parts.username is not None or parts.query or parts.fragment
            or parts.path not in ("", "/")):
        raise ValueError("Expected a Server origin, such as https://server.example")
    if parts.scheme != "https" and not (
        parts.scheme == "http" and host in {"127.0.0.1", "::1"}
    ):
        raise ValueError("Server requires HTTPS except on loopback")
    port = parts.port
    address = f"[{host}]" if ":" in host else host
    if port is None or (parts.scheme, port) in {("http", 80), ("https", 443)}:
        return f"{parts.scheme}://{address}"
    return f"{parts.scheme}://{address}:{port}"


def _tokens(response: dict) -> dict:
    fields = ("access_token", "refresh_token")
    if response.get("token_type") != "Bearer" or any(
        not isinstance(response.get(name), str) or not response[name]
        for name in fields
    ):
        raise ValueError("Invalid T05 device credentials")
    return {name: response[name] for name in fields}


def _command_key(pairing: dict) -> bytes | None:
    if "command_key" not in pairing:
        return None
    encoded = pairing["command_key"]
    if not isinstance(encoded, str) or not re.fullmatch("[0-9a-f]{64}", encoded):
        raise ValueError("Invalid command key in enrollment")
    return bytes.fromhex(encoded)


def _save_pairing(path: Path, pairing: dict) -> None:
    try:
        encrypted = win32crypt.CryptProtectData(
            json.dumps(pairing).encode("utf-8"), "OpenGuard Kids device pairing",
            None, None, None, NO_DPAPI_UI,
        )
    except pywintypes.error:
        raise OSError("Unable to protect device credentials for this Windows account") from None
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=".pairing-", suffix=".dpapi", delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(encrypted)
            stream.close()
            tmp.replace(path)
        finally:
            stream.close()
            tmp.unlink(missing_ok=True)


class DeviceClient:
    def __init__(self, path: Path, pairing: dict, policy_key: bytes) -> None:
        self._path = path
        self._origin = server_origin(pairing["origin"])
        self.child_id = pairing["child_id"]
        self.device_id = pairing["device_id"]
        if any(type(value) is not int or value < 1 for value in (self.child_id, self.device_id)):
            raise ValueError("Invalid device or child ID in enrollment")
        if not policy_key:
            raise ValueError("Configure OGK_POLICY_HMAC_SECRET before starting an enrolled Agent")
        self._policy_key = policy_key
        self.command_key = _command_key(pairing)
        self._pairing = pairing
        self._save_pending = False
        self._lock = threading.Lock()

    def _flush_pending_locked(self) -> None:
        if self._save_pending:
            _save_pairing(self._path, self._pairing)
            self._save_pending = False

    def websocket_url(self, endpoint: str = "/ws/device") -> str:
        """Build the ws:// or wss:// URL matching this device's Server origin."""
        if not endpoint.startswith("/"):
            raise ValueError("WebSocket endpoint must start with '/'")
        scheme, rest = self._origin.split("://", 1)
        ws_scheme = {"http": "ws", "https": "wss"}.get(scheme)
        if ws_scheme is None:
            raise ValueError(f"Unsupported origin scheme for WebSocket: {scheme}")
        return f"{ws_scheme}://{rest}{endpoint}"

    def get_access_token(self) -> str:
        """Return the current access token thread-safely, persisting any pending rotation."""
        with self._lock:
            self._flush_pending_locked()
            return self._pairing["access_token"]

    def refresh_access_token(self, *, failed_token: str | None = None) -> str:
        """Rotate device tokens once across threads when the current access token is rejected."""
        with self._lock:
            self._flush_pending_locked()
            if failed_token is not None and self._pairing["access_token"] != failed_token:
                return self._pairing["access_token"]
            refreshed = request_json(
                self._origin + "/devices/refresh", "POST",
                {"refresh_token": self._pairing["refresh_token"]},
            )
            self._pairing.update(_tokens(refreshed))
            self._save_pending = True
            _save_pairing(self._path, self._pairing)
            self._save_pending = False
            return self._pairing["access_token"]

    @property
    def origin(self) -> str:
        return self._origin

    @property
    def server_hostname(self) -> str | None:
        return urlsplit(self._origin).hostname

    @property
    def storage_scope(self) -> str:
        origin_key = sha256(self._origin.encode("utf-8")).hexdigest()
        return f"{origin_key}-{self.device_id}-{self.child_id}"

    @classmethod
    def load(cls, data_dir: Path, policy_key: bytes):
        path = data_dir / PAIRING_FILE
        if not path.exists():
            return None
        try:
            _, raw = win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, NO_DPAPI_UI)
        except pywintypes.error:
            raise ValueError("Pairing belongs to a different Windows account or is damaged") from None
        pairing = json.loads(raw)
        if not isinstance(pairing, dict):
            raise ValueError("Invalid device pairing")
        _tokens({**pairing, "token_type": "Bearer"})
        return cls(path, pairing, policy_key)

    def verify_policy(self, policy: dict) -> dict:
        return adapt_server_policy(policy, child_id=self.child_id, hmac_key=self._policy_key)

    def request(self, endpoint: str, *, method: str = "GET", payload: dict | None = None,
                expected_status: int | None = None, idempotency_key: str | None = None,
                timeout: float | None = None) -> dict:
        url = self._origin + endpoint
        token = self.get_access_token()
        options: _RequestOptions = {}
        if expected_status is not None:
            options["expected_status"] = expected_status
        if idempotency_key is not None:
            options["idempotency_key"] = idempotency_key
        if timeout is not None:
            options["timeout"] = timeout
        try:
            return request_json(url, method, payload, token, **options)
        except HTTPError as exc:
            if exc.code != 401:
                raise
            exc.close()

        new_token = self.refresh_access_token(failed_token=token)
        return request_json(url, method, payload, new_token, **options)


def enroll(data_dir: Path, origin: str, code: str, name: str, fingerprint: str) -> tuple[int, int]:
    path = data_dir / PAIRING_FILE
    origin = server_origin(origin)
    if not re.fullmatch("[A-Z0-9]{8}", code):
        raise ValueError("Expected an eight-character enrollment code")
    response = request_json(
        origin + "/devices/enroll", "POST",
        {"enrollment_code": code, "device_name": name, "fingerprint": fingerprint},
    )
    device_id = response.get("device_id")
    child_id = response.get("child_id")
    if any(type(value) is not int or value < 1 for value in (device_id, child_id)):
        raise ValueError("Enrollment response is missing device or child ID")
    pairing = dict(
        origin=origin, device_id=device_id, child_id=child_id, **_tokens(response)
    )
    if _command_key(response) is not None:
        pairing["command_key"] = response["command_key"]
    _save_pairing(path, pairing)
    return device_id, child_id


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Pair a T04 Agent with T05 while the Agent is stopped")
    parser.add_argument("--server", required=True)
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--device-name", default=socket.gethostname()[:100])
    parser.add_argument("--fingerprint", help="Reuse the original fingerprint to re-enroll this device")
    args = parser.parse_args()
    fingerprint_path = args.data_dir / "device-fingerprint"
    try:
        if args.fingerprint:
            fingerprint = args.fingerprint
        elif fingerprint_path.exists():
            fingerprint = fingerprint_path.read_text(encoding="utf-8").strip()
        else:
            fingerprint = uuid4().hex
            args.data_dir.mkdir(parents=True, exist_ok=True)
            fingerprint_path.write_text(fingerprint, encoding="utf-8")
        code = getpass("Enrollment code: ").strip().upper()
        device_id, child_id = enroll(args.data_dir, args.server, code, args.device_name, fingerprint)
        if args.fingerprint:
            fingerprint_path.write_text(fingerprint, encoding="utf-8")
    except HTTPError as exc:
        parser.exit(1, f"Enrollment rejected (HTTP {exc.code}).\n")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Enrollment failed ({type(exc).__name__}).\n")
    print(f"Enrollment succeeded for device {device_id}, child {child_id}.")
