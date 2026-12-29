"""Cấu hình Service cục bộ; không ghi token vào log."""

import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import win32security
from agent.ogk_agent.dns.runtime import parse_dns_settings
from agent.ogk_agent.service.storage_location import (
    CONFIG_NAME, program_data_dir, validate_managed_config,
)


PROJECT_ROOT = Path(__file__).resolve().parents[3]
LEGACY_CONFIG = PROJECT_ROOT / "data" / "local" / CONFIG_NAME
LEGACY_DATA_DIR = PROJECT_ROOT / "data" / "local" / "service"


def service_config_path() -> Path:
    override = os.environ.get("OGK_SERVICE_CONFIG")
    return Path(override) if override else program_data_dir() / CONFIG_NAME


def load_service_config(path: Path | None = None) -> dict:
    source = (path or service_config_path()).absolute()
    managed = program_data_dir()
    uses_managed_config = source == managed / CONFIG_NAME
    if uses_managed_config:
        if not source.exists():
            raise FileNotFoundError(f"Service configuration not found at {source}. Run configure_t04.py as Administrator.")
        validate_managed_config(source)
    with source.open(encoding="utf-8-sig") as stream:
        config = json.load(stream)
    config = normalize_service_config(config)
    if uses_managed_config and config["data_dir"] != managed:
        raise ValueError("Use a separate config file to override the ProgramData data directory")
    return config


def normalize_service_config(config: object, *, default_data_dir: Path | None = None) -> dict:
    if not isinstance(config, dict):
        raise ValueError("Service config must be a JSON object")
    config = config.copy()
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
    folder = config.get("data_dir", str(default_data_dir or program_data_dir()))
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
    dns = config.get("dns")
    if isinstance(dns, dict) and "backup_dir" not in dns:
        dns = {**dns, "backup_dir": str(config["data_dir"] / "dns-runtime")}
    config["dns"] = parse_dns_settings(dns, PROJECT_ROOT)
    return config
