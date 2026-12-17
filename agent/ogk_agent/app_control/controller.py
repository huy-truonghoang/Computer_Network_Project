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
from typing import Literal, TypedDict

import psutil
import pywintypes
import win32ts
from contracts.app_budget import group_of

from contracts.app_rules import AppRule, parse_app_rules
from .windows_process import ProcessIdentity, process_image, terminate_verified


logger = logging.getLogger(__name__)
FileStamp = tuple[int, int, int, int, int]
ProcessKey = tuple[int, float]
LifecycleKind = Literal["app_start", "app_stop"]
LifecycleSink = Callable[[LifecycleKind, ProcessKey, str, int, str | None], bool]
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
                  terminate: Callable[[ProcessIdentity], str] = terminate_verified,
                 on_blocked: Callable[[AppEvent, float, str | None, int], None] | None = None,
                 on_lifecycle: LifecycleSink | None = None) -> None:
        own = psutil.Process()
        self._target_user = (target_user or own.username()).casefold()
        self._target_session = target_session
        self._budget_session = target_session
        self._protected_pids = {own.pid, *(p.pid for p in own.parents())}
        self._protected_roots = (Path(os.environ.get("SystemRoot", r"C:\Windows")).resolve(),
                                 Path(__file__).resolve().parents[3])
        self._interpreter = Path(sys.executable).resolve()
        self._terminate = terminate
        self._on_blocked = on_blocked
        self._on_lifecycle = on_lifecycle
        self._observed_apps: set[ProcessKey] | None = None
        self._unverified_pids: set[int] = set()
        self._sampled_apps: dict[ProcessKey, tuple[str, float]] = {}
        self._policy_context: tuple[str | None, int] = (None, 0)
        self._rules: tuple[AppRule, ...] = ()
        self._cache = HashCache()
        self._foreground_cache = HashCache()  # owned by run_counter
        self._budget_rules: tuple[AppRule, ...] = ()
        self._exhausted: frozenset[str] = frozenset()
        self._lock = threading.Lock()
        self._last_event: AppEvent | None = None
        self._errors = 0

    def set_rules(self, raw: object, *, policy_id: str | None = None, policy_version: int = 0) -> None:
        rules = parse_app_rules(raw)
        with self._lock:
            self._rules = rules
            self._policy_context = (policy_id, policy_version)

    def bind_budget_session(self, session: int) -> None:
        # Called before workers start, using the same resolved session as the Pipe.
        self._budget_session = session

    def set_budget(self, selectors: tuple[AppRule, ...], exhausted: frozenset[str]) -> None:
        with self._lock:
            self._budget_rules, self._exhausted = selectors, exhausted

    def foreground_group(self, sample: object, selectors: tuple[AppRule, ...]) -> str | None:
        if not isinstance(sample, dict) or not selectors:
            return None
        pid, created = sample.get("pid"), sample.get("created_at")
        if type(pid) is not int or not 4 < pid <= 0xffffffff or type(created) not in (int, float):
            return None
        try:
            process = psutil.Process(pid)
            if process.create_time() != created:
                return None
            name = process.name()
            image = Path(process.exe())
            exe = image.resolve(strict=True) if image.is_absolute() else process_image(pid)
            if self._protected(process, exe, name) or not self._budget_session_matches(pid):
                return None
            digest = None
            if any(rule.sha256 is not None for rule in selectors):
                digest, _ = self._foreground_cache.digest(exe)
            match = find_app_rule(name, digest, selectors)
            if match and process.is_running():
                return group_of(match)
        except (psutil.Error, OSError, ValueError, OverflowError, pywintypes.error):
            pass
        return None

    def _budget_session_matches(self, pid: int) -> bool:
        session = self._budget_session
        if session is None:
            session = win32ts.ProcessIdToSessionId(os.getpid())
        return session > 0 and win32ts.ProcessIdToSessionId(pid) == session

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
            policy_id, policy_version = self._policy_context
            selectors, exhausted = self._budget_rules, self._exhausted
        if not rules and not exhausted and self._on_lifecycle is None:
            return
        has_hash = any(rule.sha256 is not None for rule in rules)
        budget_hash = any(rule.sha256 is not None for rule in selectors)
        observed: dict[ProcessKey, str] = {}
        seen_pids: set[int] = set()
        for process in processes if processes is not None else psutil.process_iter():
            seen_pids.add(process.pid)
            try:
                if process.pid <= 4 or process.pid in self._protected_pids:
                    continue
                name = process.name()
                image = Path(process.exe())
                exe = image.resolve(strict=True) if image.is_absolute() else process_image(process.pid)
                if self._protected(process, exe, name):
                    continue
                identity = ProcessIdentity(process.pid, process.create_time(), exe)
                if self._on_lifecycle is not None and process.is_running():
                    observed[(identity.pid, identity.created_at)] = name
                if not rules and not exhausted:
                    continue
                digest, stamp = self._cache.digest(exe) if has_hash else (None, file_stamp(exe))
                rule = find_app_rule(name, digest, rules)
                reason = "app_blacklist"
                if rule is None:
                    if not exhausted or not self._budget_session_matches(process.pid):
                        continue
                    if budget_hash and digest is None:
                        digest, stamp = self._cache.digest(exe)
                    rule = find_app_rule(name, digest, selectors)
                    if rule is None or group_of(rule) not in exhausted:
                        continue
                    reason = "app_budget_exhausted"
                # Persist the matching decision before an irreversible external
                # action. A crash after termination must not lose its audit event.
                # The final OS outcome remains in IPC, outside Event's seven fields.
                event: AppEvent = {
                    "blocked_reason": reason, "rule_id": rule.rule_id,
                    "set_by": rule.set_by, "pid": process.pid, "process_name": name,
                    "matched_by": "sha256" if rule.sha256 is not None else "process_name",
                    "outcome": "termination_pending", "observed_at": time.time(),
                }
                with self._lock:
                    if (self._rules != rules or self._policy_context != (policy_id, policy_version)
                            or (selectors, exhausted) != (self._budget_rules, self._exhausted)):
                        return
                # IPC holds the Agent state lock before reading App status, so
                # no callback may run under the App lock.
                if self._on_blocked is not None:
                    self._on_blocked(event, identity.created_at, policy_id, policy_version)
                # Rules can be removed during a long scan. Check again before action.
                with self._lock:
                    if (self._rules != rules or self._policy_context != (policy_id, policy_version)
                            or (selectors, exhausted) != (self._budget_rules, self._exhausted)):
                        return
                    if not process.is_running() or file_stamp(exe) != stamp:
                        continue
                    try:
                        outcome = self._terminate(identity)
                    except (psutil.AccessDenied, PermissionError):
                        outcome = "access_denied"
                        self._errors += 1
                    self._last_event = {**event, "outcome": outcome}
                logger.info("App enforcement rule=%s pid=%s outcome=%s", rule.rule_id, process.pid, outcome)
            except psutil.NoSuchProcess:
                continue
            except (psutil.Error, OSError, ValueError, pywintypes.error) as error:
                with self._lock:
                    self._errors += 1
                logger.debug("App inspection skipped (%s)", type(error).__name__)
        if self._on_lifecycle is not None:
            self._publish_lifecycle(observed, seen_pids, policy_id, self._on_lifecycle)

    def _publish_lifecycle(self, observed: dict[ProcessKey, str], seen_pids: set[int],
                           policy_id: str | None, emit: LifecycleSink) -> None:
        observed_pids = {pid for pid, _ in observed}
        unverified = seen_pids - observed_pids
        previous = self._observed_apps
        if previous is not None:
            now = time.monotonic()
            known_pids = {pid for pid, _ in previous}
            for key, (name, first_seen) in list(self._sampled_apps.items()):
                if key not in observed and key[0] not in unverified:
                    emit("app_stop", key, name, max(0, int(now - first_seen)), policy_id)
                    del self._sampled_apps[key]
            for key, name in observed.items():
                if key not in previous and (key[0] not in self._unverified_pids or key[0] in known_pids):
                    if emit("app_start", key, name, 0, policy_id):
                        self._sampled_apps[key] = (name, now)
        # First pass is a baseline. A temporarily inaccessible PID is not a stop.
        self._observed_apps = set(observed) | {key for key in previous or () if key[0] in unverified}
        self._unverified_pids = unverified
