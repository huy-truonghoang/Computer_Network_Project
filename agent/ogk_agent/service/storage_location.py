"""Provision and migrate a protected Windows Service data directory."""

import json
import os
import shutil
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import ntsecuritycon
import pywintypes
import win32file
import win32security
import win32service


SYSTEM_SID = "S-1-5-18"
ADMIN_SID = "S-1-5-32-544"
PROTECTED_SIDS = {SYSTEM_SID, ADMIN_SID}
SERVICE_NAME = "OpenGuardKidsAgent"
CONFIG_NAME = "service_config.json"


def program_data_dir() -> Path:
    parent = Path(os.environ.get("ProgramData") or r"C:\ProgramData")
    if not parent.is_absolute():
        raise ValueError("ProgramData must be an absolute path")
    return parent / "OpenGuardKids"


def _check_regular_path(path: Path) -> os.stat_result:
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"Refusing reparse point: {path}")
    if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise ValueError(f"Unsupported storage entry: {path}")
    if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
        raise ValueError(f"Refusing hard-linked storage file: {path}")
    return info


def _check_directory(path: Path) -> None:
    if not stat.S_ISDIR(_check_regular_path(path).st_mode):
        raise ValueError(f"Expected storage directory: {path}")


def _storage_security() -> pywintypes.SECURITY_ATTRIBUTES:
    attributes = pywintypes.SECURITY_ATTRIBUTES()
    attributes.SECURITY_DESCRIPTOR = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        "O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)", win32security.SDDL_REVISION_1,
    )
    return attributes


def _validate_acl(path: Path, *, directory: bool, inherited: bool = False) -> None:
    descriptor = win32security.GetNamedSecurityInfo(
        str(path), win32security.SE_FILE_OBJECT,
        win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION,
    )
    owner = win32security.ConvertSidToStringSid(descriptor.GetSecurityDescriptorOwner())
    flags, _ = descriptor.GetSecurityDescriptorControl()
    acl = descriptor.GetSecurityDescriptorDacl()
    # Directory ACEs propagate, while an inherited file ACE only carries INHERITED_ACE.
    ace_flags = (19 if inherited else 3) if directory else 16
    expected = {((0, ace_flags), ntsecuritycon.FILE_ALL_ACCESS, sid) for sid in PROTECTED_SIDS}
    # Require an explicit, protected ACL. Access is inherited by files and subdirectories.
    actual = set()
    if acl is not None and acl.GetAceCount() == len(expected):
        for index in range(acl.GetAceCount()):
            ace = acl.GetAce(index)
            if len(ace) == 3:
                actual.add((ace[0], ace[1], win32security.ConvertSidToStringSid(ace[2])))
    protection_ok = inherited or not directory or bool(flags & win32security.SE_DACL_PROTECTED)
    if owner not in PROTECTED_SIDS or not protection_ok or actual != expected:
        raise PermissionError(f"Unsafe storage ACL on {path}. Provision it with configure_t04.py as Administrator.")


def validate_managed_storage(path: Path) -> None:
    _check_directory(path.parent)
    _check_directory(path)
    _validate_acl(path, directory=True)


def validate_cache_tree(root: Path) -> None:
    """Verify each existing entry before opening logs, pairing, DNS backup or SQLite."""
    validate_managed_storage(root)
    for path, info in _manifest(root).items():
        _validate_acl(path, directory=stat.S_ISDIR(info.st_mode), inherited=True)


def validate_managed_config(path: Path) -> None:
    validate_managed_storage(path.parent)
    if not stat.S_ISREG(_check_regular_path(path).st_mode):
        raise ValueError(f"Expected a regular Service configuration file: {path}")
    _validate_acl(path, directory=False)


def _set_admin_owner(path: Path) -> None:
    win32security.SetNamedSecurityInfo(
        str(path), win32security.SE_FILE_OBJECT, win32security.OWNER_SECURITY_INFORMATION,
        win32security.ConvertStringSidToSid(ADMIN_SID), None, None, None,
    )


def protect_config_file(path: Path) -> None:
    _set_admin_owner(path)
    _validate_acl(path, directory=False)


def require_service_stopped() -> None:
    manager = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
    try:
        try:
            service = win32service.OpenService(manager, SERVICE_NAME, win32service.SERVICE_QUERY_STATUS)
        except pywintypes.error as error:
            if error.winerror == 1060:  # ERROR_SERVICE_DOES_NOT_EXIST
                return
            raise
        try:
            if win32service.QueryServiceStatus(service)[1] != win32service.SERVICE_STOPPED:
                raise RuntimeError(f"Stop {SERVICE_NAME} before migrating its storage.")
        finally:
            win32service.CloseServiceHandle(service)
    finally:
        win32service.CloseServiceHandle(manager)


def _manifest(source: Path) -> dict[Path, os.stat_result]:
    result = {}
    for entry in source.iterdir():
        info = _check_regular_path(entry)
        result[entry] = info
        if stat.S_ISDIR(info.st_mode):
            result.update(_manifest(entry))
    return result


def copy_legacy_storage(source: Path, destination: Path) -> None:
    """Copy stopped Agent state and recover SQLite journals in the staging directory."""
    _check_directory(source)
    _check_directory(destination)
    source_path, destination_path = source.resolve(), destination.resolve()
    if source_path.is_relative_to(destination_path) or destination_path.is_relative_to(source_path):
        raise ValueError("Legacy and new storage directories must be separate")
    before = _manifest(source)
    if any(path.name == "active.json" for path in before):
        raise RuntimeError("Restore the active DNS lease before migrating Agent storage")
    databases = {path for path, info in before.items() if path.suffix == ".db" and stat.S_ISREG(info.st_mode)}
    for path, info in before.items():
        target = destination / path.relative_to(source)
        if stat.S_ISDIR(info.st_mode):
            target.mkdir(exist_ok=True)
        elif path.name.endswith((".db-wal", ".db-shm", ".db-journal")):
            db = path.with_name(path.name.rsplit("-", 1)[0])
            if db not in databases:
                raise ValueError(f"Orphan SQLite sidecar: {path}")
            if not path.name.endswith("-shm"):
                shutil.copyfile(path, target)
        else:
            # Inherit the protected destination ACL instead of copying source ACLs.
            shutil.copyfile(path, target)
    after = _manifest(source)
    def fingerprint(entries: dict[Path, os.stat_result]) -> dict:
        return {path: (info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode) for path, info in entries.items()}

    if fingerprint(before) != fingerprint(after):
        raise RuntimeError("Legacy storage changed during migration. Stop all Agent processes and retry.")
    for db in databases:
        replica = destination / db.relative_to(source)
        with closing(sqlite3.connect(replica)) as connection:
            check = connection.execute("PRAGMA quick_check").fetchall()
            if check != [("ok",)]:
                raise ValueError(f"SQLite integrity check failed for {db.relative_to(source)}")
            checkpoint = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if checkpoint is not None and checkpoint[0] != 0:
                raise RuntimeError(f"Could not checkpoint copied database {db.relative_to(source)}")


def provision_managed_storage(destination: Path, config: dict, *, legacy: Path | None = None,
                              external_dns_backup: Path | None = None) -> None:
    """Publish a fully prepared tree in one same-directory rename."""
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Storage already exists: {destination}")
    if legacy is not None:
        require_service_stopped()
    _check_directory(destination.parent)
    staging = destination.with_name(f".{destination.name}-{uuid4().hex}.staging")
    if legacy is not None and destination.resolve().is_relative_to(legacy.resolve()):
        raise ValueError("The ProgramData destination cannot be inside the legacy directory")
    win32file.CreateDirectory(str(staging), _storage_security())
    try:
        validate_managed_storage(staging)
        if legacy is not None:
            copy_legacy_storage(legacy, staging)
        if external_dns_backup is not None:
            target = staging / "dns-runtime"
            target.mkdir()
            copy_legacy_storage(external_dns_backup, target)
        # Staged data may include an old config. Use the validated destination config.
        config_path = staging / CONFIG_NAME
        config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
        protect_config_file(config_path)
        if legacy is not None or external_dns_backup is not None:
            # An elevated creator can be the individual owner even with an inherited DACL.
            for entry in _manifest(staging):
                if entry != config_path:
                    _set_admin_owner(entry)
            validate_cache_tree(staging)
        if legacy is not None:
            require_service_stopped()
        staging.rename(destination)
    finally:
        if staging.exists():
            _check_directory(staging)
            if staging.resolve().parent == destination.parent.resolve():
                shutil.rmtree(staging)
