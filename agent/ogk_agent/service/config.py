"""Cấu hình Service cục bộ; không ghi token vào log."""

import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import win32security
from agent.ogk_agent.dns.runtime import parse_dns_settings


PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CONFIG = PROJECT_ROOT / "data" / "local" / "service_config.json"


def load_service_config(path: Path | None = None) -> dict:
    source = path or Path(os.environ.get("OGK_SERVICE_CONFIG", str(DEFAULT_CONFIG)))
    with source.open(encoding="utf-8-sig") as stream:
        config = json.load(stream)
    if not isinstance(config, dict):
        raise ValueError("Service config must be a JSON object")
    sid = config.get("allowed_user_sid")
    if not isinstance(sid, str) or not sid:
        raise ValueError("Set allowed_user_sid to the Windows account running Tray")
    config["allowed_user_sid"] = win32security.ConvertSidToStringSid(
        win32security.ConvertStringSidToSid(sid)
    )
    session = config.get("allowed_session_id")
    if session is not None and (type(session) is not int or not 1 <= session < 0xFFFFFFFF):
        raise ValueError("allowed_session_id must be a positive session ID or null")
    config["allowed_session_id"] = session
    folder = config.get("data_dir", "data/local/service")
    if not isinstance(folder, str) or not folder:
        raise ValueError("data_dir must be a directory path")
    folder = Path(folder)
    config["data_dir"] = folder if folder.is_absolute() else PROJECT_ROOT / folder
    for key in ("heartbeat_url", "policy_url"):
        value = config.get(key)
        if value is not None:
            if not isinstance(value, str):
                raise ValueError(f"{key} must be an HTTP(S) URL or null")
            parsed = urlsplit(value)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise ValueError(f"Invalid {key}")
        config[key] = value
    token = config.get("api_access_token")
    if token is not None and not isinstance(token, str):
        raise ValueError("api_access_token must be a string or null")
    config["dns"] = parse_dns_settings(config.get("dns"), PROJECT_ROOT)
    return config
