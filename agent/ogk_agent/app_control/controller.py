"""Poll user applications, match signed rules, and expose the latest enforcement event."""

from collections import OrderedDict
from collections.abc import Callable, Iterable
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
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
from contracts.app_names import friendly_app_name as _shared_friendly_app_name
from contracts.protected_apps import PROTECTED_NAMES


_APP_FRIENDLY_DEFAULTS = {
    "notepad.exe": "Notepad",
    "calc.exe": "Calculator",
    "calculatorapp.exe": "Calculator",
    "mspaint.exe": "Paint",
    "chrome.exe": "Google Chrome",
    "msedge.exe": "Microsoft Edge",
    "firefox.exe": "Firefox",
    "cmd.exe": "Command Prompt",
    "powershell.exe": "PowerShell",
    "code.exe": "Visual Studio Code",
    "winword.exe": "Microsoft Word",
    "excel.exe": "Microsoft Excel",
    "powerpnt.exe": "PowerPoint",
    "explorer.exe": "File Explorer",
}
_MAX_DETECTED_APPS = 150
_MAX_HASHES_PER_SCAN = 12
_DISCOVERY_HASH_SLICE_SECONDS = 0.25
# Standard Windows inbox user apps that live under SystemRoot on Win10/classic Win11.
_WINDOWS_INBOX_USER_APPS = frozenset({
    "mspaint.exe", "notepad.exe", "wordpad.exe", "calc.exe", "win32calc.exe", "snippingtool.exe", "write.exe",
})


def read_exe_display_name(exe: Path, fallback_name: str | None = None) -> str:
    """Read FileDescription / ProductName from Windows PE version info, falling back cleanly."""
    name = (fallback_name or exe.name).strip()
    low = name.casefold()
    if os.name == "nt":
        try:
            ver = ctypes.WinDLL("version")
            size = ver.GetFileVersionInfoSizeW(str(exe), None)
            if size > 0 and size <= 1024 * 1024:
                buf = ctypes.create_string_buffer(size)
                if ver.GetFileVersionInfoW(str(exe), 0, size, buf):
                    ptr = ctypes.c_void_p()
                    length = wintypes.UINT(0)
                    trans_list: list[tuple[int, int]] = []
                    if ver.VerQueryValueW(buf, r"\VarFileInfo\Translation", ctypes.byref(ptr), ctypes.byref(length)):
                        if length.value >= 4 and ptr.value:
                            pairs = ctypes.cast(ptr, ctypes.POINTER(wintypes.WORD * 2))
                            trans_list.append((pairs.contents[0], pairs.contents[1]))
                    trans_list.extend([(0x0409, 0x04B0), (0x0409, 0x04E4), (0x0000, 0x04B0)])
                    for lang, codepage in trans_list:
                        for field in ("FileDescription", "ProductName"):
                            sub = rf"\StringFileInfo\{lang:04x}{codepage:04x}\{field}"
                            if ver.VerQueryValueW(buf, sub, ctypes.byref(ptr), ctypes.byref(length)):
                                if ptr.value and length.value > 1:
                                    text = ctypes.wstring_at(ptr.value, length.value - 1).strip("\x00 ").strip()
                                    if text and len(text) <= 120:
                                        return _shared_friendly_app_name(name, text, fallback_stem=True)
        except (OSError, ValueError, TypeError):
            pass
    if low in _APP_FRIENDLY_DEFAULTS:
        return _shared_friendly_app_name(name, _APP_FRIENDLY_DEFAULTS[low], fallback_stem=True)
    return _shared_friendly_app_name(name, None, fallback_stem=True)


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
        self._tray_pid: int | None = None
        self._protected_pids = {own.pid, *(p.pid for p in own.parents())}
        self._ogk_root = Path(__file__).resolve().parents[3]
        self._protected_roots = (Path(os.environ.get("SystemRoot", r"C:\Windows")).resolve(),
                                 self._ogk_root)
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
        self._discovery_hash_retry: OrderedDict[Path, float] = OrderedDict()
        self._foreground_cache = HashCache()  # owned by run_counter
        self._display_cache: OrderedDict[tuple[Path, FileStamp], str] = OrderedDict()
        self._detected_apps: OrderedDict[tuple[str, str | None], dict] = OrderedDict()
        self._canonical_by_sha256: OrderedDict[str, tuple[str, str]] = OrderedDict()
        self._dirty_detected_keys: set[tuple[str, str | None]] = set()
        self._budget_rules: tuple[AppRule, ...] = ()
        self._exhausted: frozenset[str] = frozenset()
        self._lock = threading.Lock()
        self._last_event: AppEvent | None = None
        self._last_event_sha256: str | None = None
        self._errors = 0

    def bind_tray_pid(self, pid: int | None) -> None:
        with self._lock:
            self._tray_pid = pid if (type(pid) is int and pid > 4) else None

    def _is_internal_ogk_process(self, process: psutil.Process, exe: Path | None = None) -> bool:
        """BUG-05: Exclude only OpenGuard Kids' own processes (never all python.exe/pythonw.exe)."""
        if process.pid in self._protected_pids:
            return True
        with self._lock:
            tray_pid = self._tray_pid
        if tray_pid is not None and process.pid == tray_pid:
            return True
        if exe is not None:
            try:
                if exe == self._interpreter or exe.is_relative_to(self._ogk_root):
                    return True
            except ValueError:
                pass
            stem = exe.stem.casefold()
        else:
            try:
                raw_exe = Path(process.exe())
                if raw_exe.is_absolute():
                    resolved = raw_exe.resolve()
                    if resolved.is_relative_to(self._ogk_root):
                        return True
                    stem = resolved.stem.casefold()
                else:
                    stem = Path(process.name()).stem.casefold()
            except (psutil.Error, OSError, ValueError):
                return False
        if stem in ("python", "pythonw"):
            try:
                cmd = " ".join(process.cmdline()).casefold().replace("/", "\\")
                markers = ("agent.ogk_agent.", "ogk_agent\\tray", "ogk_agent\\service", "openguardkids\\runtime")
                if any(marker in cmd for marker in markers):
                    return True
            except (psutil.Error, OSError, ValueError):
                pass
        return False

    def _cached_display_name(self, exe: Path, name: str) -> str:
        try:
            stamp = file_stamp(exe)
            key = (exe, stamp)
        except OSError:
            return read_exe_display_name(exe, name)
        with self._lock:
            cached = self._display_cache.get(key)
            if cached is not None:
                self._display_cache.move_to_end(key)
                return cached
        label = read_exe_display_name(exe, name)
        with self._lock:
            self._display_cache[key] = label
            if len(self._display_cache) > 256:
                self._display_cache.popitem(last=False)
        return label

    def _record_detected_app(self, process_name: str, display_name: str, digest: str | None) -> None:
        pname = Path(process_name).name.casefold()[:255]
        if not pname.endswith(".exe") or pname in PROTECTED_NAMES:
            return
        label = _shared_friendly_app_name(pname, display_name, fallback_stem=True)[:120]
        now_iso = datetime.now(timezone.utc).isoformat()
        key = (pname, digest)
        with self._lock:
            if digest is not None:
                # Track earliest seen identity for this SHA-256 (generic anti-rename UX-03).
                if digest not in self._canonical_by_sha256:
                    self._canonical_by_sha256[digest] = (pname, label)
                    if len(self._canonical_by_sha256) > 256:
                        self._canonical_by_sha256.popitem(last=False)
                else:
                    self._canonical_by_sha256.move_to_end(digest)
                # Replace earlier hash-pending entry for the same basename so UI doesn't duplicate it.
                pending_key = (pname, None)
                if pending_key in self._detected_apps:
                    self._detected_apps.pop(pending_key, None)
                    self._dirty_detected_keys.discard(pending_key)
            existing = self._detected_apps.get(key)
            if existing is not None:
                self._detected_apps.move_to_end(key)
                if (existing.get("display_name") != label
                        or (datetime.fromisoformat(now_iso) - datetime.fromisoformat(existing["last_seen_at"])).total_seconds() >= 10):
                    existing["display_name"] = label
                    existing["last_seen_at"] = now_iso
                    self._dirty_detected_keys.add(key)
                return
            self._detected_apps[key] = {
                "process_name": pname,
                "display_name": label,
                "sha256": digest,
                "last_seen_at": now_iso,
            }
            self._dirty_detected_keys.add(key)
            while len(self._detected_apps) > _MAX_DETECTED_APPS:
                evicted, _ = self._detected_apps.popitem(last=False)
                self._dirty_detected_keys.discard(evicted)

    def consume_dirty_detected_apps(self) -> list[dict]:
        """Return newly discovered or changed apps (minimal metadata only, no paths)."""
        with self._lock:
            if not self._dirty_detected_keys:
                return []
            items = [
                dict(self._detected_apps[k])
                for k in self._detected_apps
                if k in self._dirty_detected_keys
            ]
            self._dirty_detected_keys.clear()
            return items

    def requeue_detected_apps(self, items: list[dict]) -> None:
        """Restore dirty flags if an upload failed transiently."""
        with self._lock:
            for item in items:
                key = (item["process_name"], item.get("sha256"))
                if key in self._detected_apps:
                    self._dirty_detected_keys.add(key)

    def friendly_name_for_sample(self, sample) -> str | None:
        """Cached read-only friendly display name for UX-01 15-second app budget alerts."""
        name = self.foreground_identity(sample)
        if not name:
            return None
        low = name.casefold()
        with self._lock:
            for (pname, _), info in reversed(self._detected_apps.items()):
                if pname == low and info.get("display_name"):
                    return _shared_friendly_app_name(name, info["display_name"], fallback_stem=True)
        try:
            process = psutil.Process(sample["pid"])
            image = Path(process.exe())
            exe = image.resolve(strict=True) if image.is_absolute() else process_image(process.pid)
            return self._cached_display_name(exe, name)
        except (KeyError, psutil.Error, OSError, ValueError, pywintypes.error):
            return _shared_friendly_app_name(name, _APP_FRIENDLY_DEFAULTS.get(low), fallback_stem=True)

    def _reconcile_last_event_locked(self, *, source: str) -> None:
        """BUG-02: Clear or reclassify the current app block notice when policy changes."""
        last = self._last_event
        if not isinstance(last, dict):
            return
        pname = str(last.get("process_name") or "")
        if not pname:
            # Preserve defensive fallback for legacy/synthetic events without process identity.
            if source == "budget" and last.get("blocked_reason") == "app_budget_exhausted":
                parts = str(last.get("rule_id", "")).split(":")
                if len(parts) > 1 and parts[1] not in self._exhausted:
                    self._last_event = None
                    self._last_event_sha256 = None
            return
        digest = self._last_event_sha256
        rule = find_app_rule(pname, digest, self._rules)
        still_blacklisted = rule is not None and rule.action == "block"
        b_rule = find_app_rule(pname, digest, self._budget_rules)
        b_group = group_of(b_rule) if b_rule is not None else None
        still_budget = b_group is not None and b_group in self._exhausted
        if last.get("blocked_reason") == "app_budget_exhausted":
            if still_budget:
                self._last_event = {**last, "rule_id": b_rule.rule_id, "set_by": b_rule.set_by}
            elif still_blacklisted:
                self._last_event = {**last, "blocked_reason": "app_blacklist",
                                    "rule_id": rule.rule_id, "set_by": rule.set_by}
            else:
                self._last_event = None
                self._last_event_sha256 = None
        else:
            if still_blacklisted:
                self._last_event = {**last, "rule_id": rule.rule_id, "set_by": rule.set_by}
            elif still_budget:
                self._last_event = {**last, "blocked_reason": "app_budget_exhausted",
                                    "rule_id": b_rule.rule_id, "set_by": b_rule.set_by}
            else:
                self._last_event = None
                self._last_event_sha256 = None

    def set_rules(self, raw: object, *, policy_id: str | None = None, policy_version: int = 0) -> None:
        rules = parse_app_rules(raw)
        with self._lock:
            self._rules = rules
            self._policy_context = (policy_id, policy_version)
            self._reconcile_last_event_locked(source="rules")

    def bind_budget_session(self, session: int) -> None:
        # Called before workers start, using the same resolved session as the Pipe.
        self._budget_session = session

    def bind_session(self, session: int) -> None:
        """Keep enforcement and budget tracking aligned when the authenticated Tray session changes."""
        with self._lock:
            self._budget_session = session
            if self._target_session is not None:
                self._target_session = session

    def set_budget(self, selectors: tuple[AppRule, ...], exhausted: frozenset[str]) -> None:
        with self._lock:
            self._budget_rules, self._exhausted = selectors, exhausted
            self._reconcile_last_event_locked(source="budget")

    def foreground_identity(self, sample):
        """Read-only attribution, independent of enforcement's protected image roots."""
        if not isinstance(sample, dict) or type(sample.get("pid")) is not int:
            return None
        try:
            process = psutil.Process(sample["pid"])
            if (process.pid <= 4 or process.pid in self._protected_pids
                    or process.create_time() != sample.get("created_at")
                    or process.username().casefold() != self._target_user
                    or not self._budget_session_matches(process.pid)
                    or not process.is_running()):
                return None
            name = process.name()
            if name.casefold() in PROTECTED_NAMES or name.casefold() == "applicationframehost.exe":
                return None
            if self._is_internal_ogk_process(process):
                return None
            return name
        except (KeyError, psutil.Error, OSError, ValueError, pywintypes.error):
            return None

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
                try:
                    digest, _ = self._foreground_cache.digest(exe)
                except OSError:
                    digest = None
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

    def _is_protected_root_exe(self, exe: Path, name: str) -> bool:
        for root in self._protected_roots:
            if not exe.is_relative_to(root):
                continue
            if root == self._ogk_root:
                return True
            # Only explicitly listed user-facing inbox accessories may be controlled under SystemRoot.
            if (exe.suffix.lower() == ".exe"
                    and exe.name.casefold() in _WINDOWS_INBOX_USER_APPS
                    and name.casefold() == exe.name.casefold()
                    and name.casefold() not in PROTECTED_NAMES):
                return False
            return True
        return False

    def _protected(self, process: psutil.Process, exe: Path, name: str) -> bool:
        if (process.pid <= 4 or process.pid in self._protected_pids or name.casefold() in PROTECTED_NAMES
                or exe == self._interpreter or self._is_protected_root_exe(exe, name)):
            return True
        if self._is_internal_ogk_process(process, exe):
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
        new_hashes_this_scan = 0
        hash_deadline = time.monotonic() + _DISCOVERY_HASH_SLICE_SECONDS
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
                digest = None
                stamp = None
                if self._on_lifecycle is not None and process.is_running():
                    display_label = self._cached_display_name(exe, name)
                    try:
                        cached_stamp = file_stamp(exe)
                    except OSError:
                        cached_stamp = None
                    if cached_stamp is not None:
                        cached_key = (exe, cached_stamp)
                        if cached_key in self._cache._entries:
                            digest = self._cache._entries[cached_key]
                            stamp = cached_stamp
                        elif (new_hashes_this_scan < _MAX_HASHES_PER_SCAN
                              and time.monotonic() < hash_deadline
                              and time.monotonic() >= self._discovery_hash_retry.get(exe, 0)):
                            new_hashes_this_scan += 1
                            try:
                                digest, stamp = self._cache.digest(exe)
                                self._discovery_hash_retry.pop(exe, None)
                            except OSError:
                                digest = None
                                # An unreadable/slow image must not monopolize every scan.
                                self._discovery_hash_retry[exe] = time.monotonic() + 10.0
                                self._discovery_hash_retry.move_to_end(exe)
                                if len(self._discovery_hash_retry) > 256:
                                    self._discovery_hash_retry.popitem(last=False)
                    self._record_detected_app(name, display_label, digest)
                if not rules and not exhausted:
                    continue
                if has_hash and digest is None:
                    try:
                        digest, stamp = self._cache.digest(exe)
                    except OSError:
                        digest = None
                    if self._on_lifecycle is not None and process.is_running() and digest is not None:
                        self._record_detected_app(name, self._cached_display_name(exe, name), digest)
                elif stamp is None:
                    try:
                        stamp = file_stamp(exe)
                    except OSError:
                        stamp = None
                rule = find_app_rule(name, digest, rules)
                reason = "app_blacklist"
                # Allow overrides only the blacklist, never a group budget.
                if rule is None or rule.action == "allow":
                    if not exhausted or not self._budget_session_matches(process.pid):
                        continue
                    if budget_hash and digest is None:
                        try:
                            digest, stamp = self._cache.digest(exe)
                        except OSError:
                            digest = None
                        if self._on_lifecycle is not None and process.is_running() and digest is not None:
                            self._record_detected_app(name, self._cached_display_name(exe, name), digest)
                    rule = find_app_rule(name, digest, selectors)
                    if rule is None or group_of(rule) not in exhausted:
                        continue
                    reason = "app_budget_exhausted"
                # Resolve canonical identity for UX-03 anti-rename reporting (generic via SHA-256).
                matched_by = "sha256" if rule.sha256 is not None else "process_name"
                canonical_proc = name
                canonical_label = (
                    self._cached_display_name(exe, name)
                    if self._on_lifecycle is not None
                    else _shared_friendly_app_name(name, None, fallback_stem=True)
                )
                if digest is not None:
                    with self._lock:
                        earliest = self._canonical_by_sha256.get(digest)
                    if earliest is not None:
                        canonical_proc, canonical_label = earliest
                        canonical_label = _shared_friendly_app_name(canonical_proc, canonical_label, fallback_stem=True)
                    elif rule.process_name:
                        canonical_proc = rule.process_name
                        canonical_label = _shared_friendly_app_name(rule.process_name, canonical_label, fallback_stem=True)
                elif rule.process_name and matched_by == "sha256":
                    canonical_proc = rule.process_name
                    canonical_label = _shared_friendly_app_name(rule.process_name, canonical_label, fallback_stem=True)
                rename_detected = bool(digest and canonical_proc and canonical_proc.casefold() != name.casefold())
                # Persist the matching decision before an irreversible external
                # action. A crash after termination must not lose its audit event.
                # The final OS outcome remains in IPC, outside Event's seven fields.
                event: AppEvent = {
                    "blocked_reason": reason, "rule_id": rule.rule_id,
                    "set_by": rule.set_by, "pid": process.pid, "process_name": name,
                    "display_name": canonical_label,
                    "detected_filename": name,
                    "rename_detected": rename_detected,
                    "matched_by": matched_by,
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
                # Rules can be removed during a long scan. Revalidate before action,
                # then release self._lock during the potentially slow WaitForSingleObject(300ms).
                with self._lock:
                    if (self._rules != rules or self._policy_context != (policy_id, policy_version)
                            or (selectors, exhausted) != (self._budget_rules, self._exhausted)):
                        return
                    if not process.is_running():
                        continue
                    if stamp is not None:
                        try:
                            if file_stamp(exe) != stamp:
                                continue
                        except OSError:
                            pass
                err_inc = 0
                try:
                    outcome = self._terminate(identity)
                except (psutil.AccessDenied, PermissionError):
                    outcome = "access_denied"
                    err_inc = 1
                with self._lock:
                    self._errors += err_inc
                    if (self._rules == rules and self._policy_context == (policy_id, policy_version)
                            and (selectors, exhausted) == (self._budget_rules, self._exhausted)):
                        self._last_event = {**event, "outcome": outcome}
                        self._last_event_sha256 = digest
                if outcome in ("terminated", "termination_pending"):
                    logger.info("App enforcement rule=%s pid=%s outcome=%s", rule.rule_id, process.pid, outcome)
                else:
                    logger.warning("App enforcement failed rule=%s pid=%s outcome=%s name=%s",
                                   rule.rule_id, process.pid, outcome, name)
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
