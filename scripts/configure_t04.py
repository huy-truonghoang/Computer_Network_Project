"""Prepare Windows Service storage or migrate a stopped legacy installation."""

import argparse
import json
from pathlib import Path
import sys
from uuid import uuid4

import win32security

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.ogk_agent.ipc.security import get_process_user_sid
from agent.ogk_agent.service.config import (
    LEGACY_CONFIG, LEGACY_DATA_DIR, load_service_config, normalize_service_config, service_config_path,
)
from agent.ogk_agent.service.storage_location import (
    ADMIN_SID, CONFIG_NAME, program_data_dir, protect_config_file, provision_managed_storage,
    validate_managed_storage,
)


def read_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object at {path}")
    return value


def write_config(path: Path, config: dict, *, replace: bool, managed: bool) -> None:
    if path.exists() and not replace:
        raise FileExistsError(f"Config already exists: {path}. Use --force to replace it.")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}-{uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(config, stream, ensure_ascii=False, indent=2)
        if managed:
            protect_config_file(temporary)
        if replace:
            temporary.replace(path)
        else:
            temporary.rename(path)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sid", help="Windows account SID of Tray")
    parser.add_argument("--config", type=Path, help="Override the config path for dev/test")
    parser.add_argument("--data-dir", type=Path, help="Override the Service data directory for dev/test")
    parser.add_argument("--migrate", action="store_true", help="Copy stopped legacy Service data into ProgramData")
    parser.add_argument("--force", action="store_true", help="Replace config, preserving existing storage")
    parser.add_argument("--check", action="store_true", help="Read and validate the current config")
    args = parser.parse_args()
    destination = program_data_dir()
    target = (args.config or service_config_path()).absolute()
    managed = target == destination / CONFIG_NAME
    if args.check:
        current = load_service_config(target)
        print("Config OK:", target)
        print("Data directory:", current["data_dir"])
        print("Tray account SID:", current["allowed_user_sid"])
        return
    if args.migrate and (not managed or args.data_dir is not None or args.force):
        parser.error("--migrate requires the default ProgramData config and a new destination")
    if managed and args.data_dir is not None:
        parser.error("Use --config with --data-dir for a dev/test override")
    if managed and not win32security.CheckTokenMembership(
        None, win32security.ConvertStringSidToSid(ADMIN_SID),
    ):
        parser.error("Open PowerShell as Administrator to configure ProgramData storage")

    external_dns = None
    if args.migrate:
        raw = read_json(LEGACY_CONFIG)
        old = normalize_service_config(raw, default_data_dir=LEGACY_DATA_DIR)
        legacy = old["data_dir"]
        if not legacy.is_dir():
            raise FileNotFoundError(f"Legacy data directory not found: {legacy}")
        dns = old["dns"]
        if dns.backup_dir is not None:
            backup = dns.backup_dir
            if backup.is_relative_to(legacy.resolve()):
                relative = backup.relative_to(legacy.resolve())
                new_backup = destination / relative
            else:
                new_backup = destination / "dns-runtime"
                external_dns = backup if backup.exists() else None
            raw["dns"] = {**raw["dns"], "backup_dir": str(new_backup)}
    else:
        legacy = None
        if managed and not destination.exists() and (LEGACY_CONFIG.exists() or LEGACY_DATA_DIR.exists()):
            parser.error("Legacy installation found. Stop the Agent and use --migrate to preserve its data.")
        raw = read_json(ROOT / "scripts" / "service-config.example.json")
    if args.sid or not args.migrate:
        raw["allowed_user_sid"] = args.sid or get_process_user_sid()
    raw["data_dir"] = str(destination if managed else args.data_dir or LEGACY_DATA_DIR)
    checked = normalize_service_config(raw)
    if managed and not destination.exists():
        provision_managed_storage(destination, raw, legacy=legacy, external_dns_backup=external_dns)
    else:
        if args.migrate:
            parser.error(f"Destination already exists: {destination}. Legacy data was kept.")
        if managed:
            validate_managed_storage(destination)
        write_config(target, raw, replace=args.force, managed=managed)
    print("Config:", target)
    print("Data directory:", checked["data_dir"])
    print("Tray account SID:", checked["allowed_user_sid"])
    if legacy is not None:
        print("Original data retained at:", legacy)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as error:
        sys.exit(str(error))
