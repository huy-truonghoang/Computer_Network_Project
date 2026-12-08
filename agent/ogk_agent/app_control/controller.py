"""Poll user applications, match signed rules, and expose the latest enforcement event."""

from collections import OrderedDict
from collections.abc import Callable, Iterable
import hashlib
import logging
import os
from pathlib import Path
import sys
import threading
import time
from typing import TypedDict

import psutil

from contracts.app_rules import AppRule, parse_app_rules
from .windows_process import ProcessIdentity, process_image, terminate_verified


logger = logging.getLogger(__name__)
FileStamp = tuple[int, int, int, int, int]
PROTECTED_NAMES = {
    "system", "registry", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe",
    "lsass.exe", "services.exe", "svchost.exe", "dwm.exe", "fontdrvhost.exe",
    "conhost.exe", "explorer.exe", "ogk_agent.exe", "ogk_tray.exe",
}


class AppEvent(TypedDict):
    blocked_reason: str
    rule_id: str
    set_by: str
    pid: int
    process_name: str
    matched_by: str
    outcome: str
    observed_at: float


class AppStatus(TypedDict):
    state: str
    rule_count: int
    errors: int
    last_event: AppEvent | None


def file_stamp(path: Path) -> FileStamp:
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


class HashCache:
    def __init__(self, capacity: int = 256) -> None:
        self._capacity = capacity
        self._entries: OrderedDict[tuple[Path, FileStamp], str] = OrderedDict()

    def digest(self, path: Path) -> tuple[str, FileStamp]:
        path = path.resolve(strict=True)
        stamp = file_stamp(path)
        key = (path, stamp)
        if key in self._entries:
            self._entries.move_to_end(key)
            return self._entries[key], stamp
        if stamp[2] > 256 * 1024 * 1024:
            raise OSError("Executable exceeds the hashing size limit")
        hasher = hashlib.sha256()
        deadline = time.monotonic() + 2.0
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                if time.monotonic() > deadline:
                    raise OSError("Executable hashing deadline exceeded")
                hasher.update(chunk)
            opened = os.fstat(stream.fileno())
        # Python 3.12 Windows stat/fstat expose different st_ctime semantics.
        if ((opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns) != stamp[:4]
                or file_stamp(path) != stamp):
            raise OSError("Executable changed while hashing")
        digest = hasher.hexdigest()
        self._entries[key] = digest
        if len(self._entries) > self._capacity:
            self._entries.popitem(last=False)
        return digest, stamp


def find_app_rule(name: str, digest: str | None, rules: tuple[AppRule, ...]) -> AppRule | None:
    # Hash rules take priority globally. A name on a hash rule is only descriptive.
    for rule in rules:
        if rule.sha256 is not None and digest == rule.sha256:
            return rule
    for rule in rules:
        if rule.sha256 is None and rule.process_name == name.casefold():
            return rule
    return None


class AppController:
    def __init__(self, *, target_user: str | None = None,
                 target_session: int | None = None,
                 terminate: Callable[[ProcessIdentity], str] = terminate_verified) -> None:
        own = psutil.Process()
        self._target_user = (target_user or own.username()).casefold()
        self._target_session = target_session
        self._protected_pids = {own.pid, *(p.pid for p in own.parents())}
        self._protected_roots = (Path(os.environ.get("SystemRoot", r"C:\Windows")).resolve(),
                                 Path(__file__).resolve().parents[3])
        self._interpreter = Path(sys.executable).resolve()
        self._terminate = terminate
        self._rules: tuple[AppRule, ...] = ()
        self._cache = HashCache()
        self._lock = threading.Lock()
        self._last_event: AppEvent | None = None
        self._errors = 0

    def set_rules(self, raw: object) -> None:
        rules = parse_app_rules(raw)
        with self._lock:
            self._rules = rules

    def status(self) -> AppStatus:
        with self._lock:
            return {"state": "running", "rule_count": len(self._rules), "errors": self._errors,
                    "last_event": self._last_event.copy() if self._last_event else None}

    def _protected(self, process: psutil.Process, exe: Path, name: str) -> bool:
        if (process.pid <= 4 or process.pid in self._protected_pids or name.casefold() in PROTECTED_NAMES
                or exe == self._interpreter or any(exe.is_relative_to(root) for root in self._protected_roots)):
            return True
        if process.username().casefold() != self._target_user:
            return True
        # Service/system accounts are never application targets, even under SYSTEM.
        if self._target_user.startswith(("nt authority\\", "nt service\\", "window manager\\", "font driver host\\")):
            return True
        if self._target_session is not None:
            import win32ts
            if win32ts.ProcessIdToSessionId(process.pid) != self._target_session:
                return True
        return False

    def scan_once(self, processes: Iterable[psutil.Process] | None = None) -> None:
        with self._lock:
            rules = self._rules
        if not rules:
            return
        has_hash = any(rule.sha256 is not None for rule in rules)
        for process in processes if processes is not None else psutil.process_iter():
            try:
                if process.pid <= 4 or process.pid in self._protected_pids:
                    continue
                name = process.name()
                image = Path(process.exe())
                exe = image.resolve(strict=True) if image.is_absolute() else process_image(process.pid)
                if self._protected(process, exe, name):
                    continue
                identity = ProcessIdentity(process.pid, process.create_time(), exe)
                digest, stamp = self._cache.digest(exe) if has_hash else (None, file_stamp(exe))
                rule = find_app_rule(name, digest, rules)
                if rule is None:
                    continue
                # Rules can be removed during a long scan. Check again before action.
                with self._lock:
                    if self._rules != rules:
                        return
                    if not process.is_running() or file_stamp(exe) != stamp:
                        continue
                    try:
                        outcome = self._terminate(identity)
                    except (psutil.AccessDenied, PermissionError):
                        outcome = "access_denied"
                        self._errors += 1
                    self._last_event = {
                        "blocked_reason": "app_blacklist", "rule_id": rule.rule_id,
                        "set_by": rule.set_by, "pid": process.pid, "process_name": name,
                        "matched_by": "sha256" if rule.sha256 is not None else "process_name",
                        "outcome": outcome, "observed_at": time.time(),
                    }
                logger.info("App enforcement rule=%s pid=%s outcome=%s", rule.rule_id, process.pid, outcome)
            except psutil.NoSuchProcess:
                continue
            except (psutil.Error, OSError, ValueError) as error:
                with self._lock:
                    self._errors += 1
                logger.debug("App inspection skipped (%s)", type(error).__name__)
