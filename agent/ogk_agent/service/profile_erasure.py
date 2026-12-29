"""Resume an authorized cleanup after shutdown or a lost acknowledgement."""
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError

import win32crypt

from agent.ogk_agent.network.device_client import DeviceClient, PAIRING_FILE, server_origin
from agent.ogk_agent.network.http_client import request_json
from agent.ogk_agent.service.storage_location import validate_cache_tree
from contracts.profile_erasure import cleanup_token

JOURNAL = "profile-erasure.dpapi"
SCOPE = re.compile(r"[0-9a-f]{64}-[1-9][0-9]*-[1-9][0-9]*")
TOKEN = re.compile(r"[0-9a-f]{64}")


def _destination(origin: str) -> str:
    result = server_origin(origin)
    if not result.startswith("https://"):
        raise ValueError("Profile erasure requires HTTPS")
    return result


def _save(folder: Path, state: dict) -> None:
    blob = win32crypt.CryptProtectData(
        json.dumps(state).encode("utf-8"), "OpenGuard Kids profile erasure", None, None, None, 1 | 4,
    )
    with NamedTemporaryFile(dir=folder, prefix=".erasure-", suffix=".dpapi", delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(blob)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        temporary.replace(folder / JOURNAL)
    finally:
        temporary.unlink(missing_ok=True)


def prepare_erasure(folder: Path, device: DeviceClient) -> bool:
    """Create the recovery journal only after the pinned backend requests cleanup."""
    if device.command_key is None or not device.origin.startswith("https://"):
        return False
    token = cleanup_token(device.command_key)
    try:
        response = request_json(device.origin + "/devices/profile-erasure/check", "POST", {"token": token})
    except HTTPError as error:
        error.close()
        # Older Servers have no erasure endpoint. Normal enforcement continues.
        if error.code == 404:
            return False
        raise
    if response.get("erase") is not True:
        return False
    _save(folder, {"origin": device.origin, "token": token, "scope": device.storage_scope})
    return True


def finish_erasure(folder: Path, *, restore_dns) -> None:
    """Call after all Agent writers have exited and Windows has released the log."""
    validate_cache_tree(folder)
    _erase_validated_storage(folder, restore_dns=restore_dns)


def _erase_validated_storage(folder: Path, *, restore_dns) -> None:
    journal = folder / JOURNAL
    state = json.loads(win32crypt.CryptUnprotectData(journal.read_bytes(), None, None, None, 1)[1])
    origin = _destination(state["origin"])
    token = state["token"]
    if not TOKEN.fullmatch(token):
        raise ValueError("Invalid erasure token")
    scope = state.get("scope")
    if scope is not None:
        if not SCOPE.fullmatch(scope):
            raise ValueError("Invalid enrollment scope")
        restore_dns()
        # A single installed Agent has one owner. All its old enrolled scopes
        # are private product storage and must also disappear on retirement.
        enrolled = folder / "enrolled"
        if enrolled.exists():
            shutil.rmtree(enrolled)
        for name in (PAIRING_FILE, "device-fingerprint", "policy.dpapi",
                     "agent.log", "agent.log.1", "agent.log.2", "agent.log.3"):
            (folder / name).unlink(missing_ok=True)
        for pattern in (".pairing-*.dpapi", ".erasure-*.dpapi"):
            for leftover in folder.glob(pattern):
                leftover.unlink()
        _save(folder, {"origin": origin, "token": token})
    result = request_json(origin + "/devices/profile-erasure/ack", "POST", {"token": token})
    if result.get("accepted") is not True:
        raise ValueError("Invalid erasure acknowledgement")
    journal.unlink(missing_ok=True)
