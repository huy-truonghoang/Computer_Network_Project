"""Opt-in Windows DNS lease. An independent stdin-EOF watchdog recovers parent crashes."""

import argparse
from contextlib import suppress
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import TextIO
from uuid import UUID, uuid4

import psutil


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts/configure_dns_windows.ps1"
logger = logging.getLogger(__name__)


def legacy_guid(folder: Path) -> str | None:
    # Only use backups from this machine, in the protected lease directory.
    identities = set()
    for path in folder.glob("dns-backup-*.json"):
        snapshot = json.loads(path.read_text(encoding="utf-8-sig"))
        if (snapshot.get("Version") != 1 or not snapshot.get("Families") or
                snapshot.get("Computer") != os.environ.get("COMPUTERNAME")):
            raise ValueError("Unrecognized DNS history; specify interface_guid")
        identities.add(str(UUID(snapshot["AdapterGuid"])))
    if len(identities) > 1:
        raise ValueError("Ambiguous DNS history; specify interface_guid")
    return next(iter(identities), None)


def _configure(action: str, adapter: int, backup: Path, guid: str | None = None) -> None:
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    arguments = [str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned",
                 "-File", str(SCRIPT),
                 "-Action", action, "-InterfaceIndex", str(adapter), "-BackupPath", str(backup)]
    if action == "Rollback":
        arguments.append("-OnlyIfOwned")
    elif guid:
        arguments.extend(["-AdapterGuid", guid])
    try:
        completed = subprocess.run(arguments, capture_output=True, text=True, errors="replace", timeout=35,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired as exc:
        logger.error("DNS %s timeout stdout=%r stderr=%r", action, exc.stdout, exc.stderr)
        raise
    if completed.returncode:
        logger.error("DNS %s index=%s guid=%s exit=%s stdout=%r stderr=%r", action, adapter, guid,
                     completed.returncode, completed.stdout, completed.stderr)
        raise OSError(f"Windows DNS {action} failed; backup retained at {backup}")
    logger.info("DNS %s %s", action, completed.stdout.strip())


def _record(folder: Path) -> dict | None:
    marker = folder / "active.json"
    if not marker.exists():
        return None
    data = json.loads(marker.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or data.get("version") != 1
            or type(data.get("adapter")) is not int or data["adapter"] < 0
            or (data["adapter"] == 0 and not data.get("interface_guid"))
            or not isinstance(data.get("lease_id"), str)
            or not isinstance(data.get("backup"), str)
            or type(data.get("parent_pid")) is not int
            or not isinstance(data.get("parent_started"), (int, float))):
        raise ValueError("Invalid Windows DNS lease marker")
    backup = Path(data["backup"]).resolve()
    if backup.parent != folder.resolve() or backup.suffix != ".json":
        raise ValueError("DNS backup must stay inside the configured backup directory")
    return data


def restore_lease(folder: Path, lease_id: str | None = None) -> None:
    record = _record(folder)
    if record is None or (lease_id is not None and record["lease_id"] != lease_id):
        return
    backup = Path(record["backup"])
    if backup.exists():
        _configure("Rollback", 0, backup)  # Restore by saved adapter GUID even after reindexing.
    (folder / "active.json").unlink(missing_ok=True)
    logger.info("Windows DNS lease restored; original backup retained")


def watch_lease(folder: Path, lease_id: str, stream: TextIO) -> int:
    # A clean parent explicitly cancels only AFTER successful rollback. A crash
    # closes the pipe (EOF) automatically, independently of Python finally blocks.
    if stream.readline().strip() == "cancel":
        return 0
    for attempt in range(3):
        try:
            restore_lease(folder, lease_id)
            return 0
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            logger.error("DNS crash rollback failed (%s), attempt=%s", type(error).__name__, attempt + 1)
            if attempt < 2:
                time.sleep(2.0)
    return 1


class WindowsDnsLease:
    def __init__(self, adapter: int, folder: Path, guid: str | None = None) -> None:
        self.guid = guid
        self.adapter = adapter
        self.folder = folder.resolve()
        self.lease_id = uuid4().hex
        self.backup = self.folder / f"dns-backup-{self.lease_id}.json"
        self._watchdog: subprocess.Popen[bytes] | None = None
        self._ready_thread: threading.Thread | None = None

    def healthy(self) -> bool:
        return self._watchdog is not None and self._watchdog.poll() is None

    def _apply_ready(self, guid):
        # PowerShell saves the original DNS before its first write. Never
        # overwrite a snapshot or retry a possibly partial Apply in place.
        for attempt in range(3):
            if not self.healthy():
                raise OSError("DNS watchdog stopped before Apply")
            try:
                if guid:
                    _configure("Apply", self.adapter, self.backup, guid)
                else:
                    _configure("Apply", self.adapter, self.backup)
                return
            except (subprocess.TimeoutExpired, OSError):
                if self.backup.exists() or attempt == 2:
                    raise  # start() invokes the guarded rollback
                logging.warning("DNS preflight failed before snapshot, retry %d", attempt + 1)
                time.sleep(2 ** attempt)

    def start(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        previous = _record(self.folder)
        if previous is not None:
            try:
                owner = psutil.Process(previous["parent_pid"])
                if abs(owner.create_time() - previous["parent_started"]) < 0.001 and owner.is_running():
                    raise RuntimeError("A running Agent owns this Windows DNS lease")
            except psutil.NoSuchProcess:
                pass
            restore_lease(self.folder)
        guid = self.guid or legacy_guid(self.folder)
        data = {"version": 1, "lease_id": self.lease_id, "adapter": self.adapter, "interface_guid": guid,
                "backup": str(self.backup), "parent_pid": os.getpid(),
                "parent_started": psutil.Process().create_time()}
        with (self.folder / "active.json").open("x", encoding="utf-8") as stream:
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            self._watchdog = subprocess.Popen(
                [sys.executable, "-m", "agent.ogk_agent.dns.windows_config", "--watchdog", str(self.folder),
                 "--lease-id", self.lease_id], cwd=ROOT, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
            )
            child = self._watchdog
            ready = threading.Event()
            def read_ready() -> None:
                if child.stdout is not None and child.stdout.readline() in (b"ready\n", b"ready\r\n"):
                    ready.set()
            self._ready_thread = threading.Thread(target=read_ready, name="dns-watchdog-ready", daemon=True)
            self._ready_thread.start()
            if not ready.wait(5) or not self.healthy():
                raise OSError("DNS watchdog did not become ready; DNS configuration was not changed")
            self._apply_ready(guid)
            if not self.healthy():
                raise OSError("DNS watchdog stopped unexpectedly")
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        restored = False
        try:
            restore_lease(self.folder, self.lease_id)
            restored = True
        finally:
            child, self._watchdog = self._watchdog, None
            if child is not None:
                if child.stdin is not None:
                    with suppress(OSError):
                        if restored:
                            child.stdin.write(b"cancel\n")
                            child.stdin.flush()
                        child.stdin.close()
                with suppress(subprocess.TimeoutExpired):
                    child.wait(timeout=4)
                if child.stdout is not None and (self._ready_thread is None or not self._ready_thread.is_alive()):
                    child.stdout.close()
                # A failed rollback leaves the marker and lets the watchdog retry.


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watchdog", type=Path, required=True)
    parser.add_argument("--lease-id", required=True)
    options = parser.parse_args()
    handler = RotatingFileHandler(options.watchdog / "dns-rollback.log", maxBytes=200_000, backupCount=2,
                                  encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    try:
        print("ready", flush=True)
        return watch_lease(options.watchdog, options.lease_id, sys.stdin)
    finally:
        handler.close()


if __name__ == "__main__":
    raise SystemExit(main())
