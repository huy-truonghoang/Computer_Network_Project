"""Agent-owned DNS lifecycle, live signed rules, and opt-in Windows rollback."""

from dataclasses import dataclass
from collections.abc import Callable
from ipaddress import ip_address
import logging
import sqlite3
from pathlib import Path
import threading
import time
from typing import TypedDict

import dns.message
import dns.rcode

from contracts.dns_rules import parse_dns_rules
from .domain_rules import DATASET_PATH, decide_domain, find_rule, is_nt6_exempt, load_rules, normalize_domain
from .proxy import resolve_query
from .transport import DnsServerGroup, make_reply
from .windows_config import WindowsDnsLease


@dataclass(frozen=True)
class DnsSettings:
    enabled: bool = False
    upstream: str = ""
    port: int = 53
    ipv6: bool = True
    manage_windows_dns: bool = False
    interface_index: int = 0
    backup_dir: Path | None = None


def parse_dns_settings(value: object, root: Path) -> DnsSettings:
    if value is None:
        return DnsSettings()
    if not isinstance(value, dict) or set(value) - {
        "enabled", "upstream", "port", "ipv6", "manage_windows_dns", "interface_index", "backup_dir",
    }:
        raise ValueError("Invalid DNS service configuration")
    enabled, ipv6, manage = value.get("enabled", False), value.get("ipv6", True), value.get("manage_windows_dns", False)
    port, adapter = value.get("port", 53), value.get("interface_index", 0)
    if any(type(flag) is not bool for flag in (enabled, ipv6, manage)):
        raise ValueError("DNS flags must be booleans")
    if type(port) is not int or not 1 <= port <= 65535 or type(adapter) is not int or adapter < 0:
        raise ValueError("Invalid DNS port or adapter")
    upstream = value.get("upstream", "")
    if not isinstance(upstream, str):
        raise ValueError("DNS upstream must be an explicit IP address")
    if enabled:
        address = ip_address(upstream)
        address = getattr(address, "ipv4_mapped", None) or address
        if address.is_loopback or address.is_unspecified or address.is_multicast:
            raise ValueError("DNS upstream must not loop into the local proxy")
        upstream = str(address)
    folder = value.get("backup_dir")
    if folder is not None and (not isinstance(folder, str) or not folder):
        raise ValueError("DNS backup_dir must be a directory path")
    backup = None if folder is None else (root / folder).resolve()
    if manage and (not enabled or port != 53 or not ipv6 or adapter < 1 or backup is None):
        raise ValueError("Managing Windows DNS requires enabled DNS, port 53, IPv6, adapter and backup_dir")
    return DnsSettings(enabled, upstream, port, ipv6, manage, adapter, backup)


class DnsEvent(TypedDict):
    blocked_reason: str
    reason: str
    rule_id: str
    set_by: str
    subject: str
    observed_at: float


class DnsStatus(TypedDict):
    state: str
    port: int
    policy_version: int
    windows_dns: str
    last_event: DnsEvent | None


class DnsRuntime:
    def __init__(self, settings: DnsSettings, *, recovery_hostname: str | None = None,
                 on_decision: Callable[[str, str, str | None], None] | None = None) -> None:
        self.settings = settings
        self._dataset = load_rules(DATASET_PATH)
        self._whitelist: dict[str, dict] = {}
        self._blacklist: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._version = 0
        self._policy_id: str | None = None
        self._on_decision = on_decision
        self._restriction: str | None = None
        self._recovery_hostname = normalize_domain(recovery_hostname) if recovery_hostname else None
        self._state = "not_started"
        self._windows_dns = "not_managed"
        self._last_event: DnsEvent | None = None
        self._group = DnsServerGroup(settings.port, self._handle, ipv6=settings.ipv6)
        self._lease: WindowsDnsLease | None = None
        if settings.manage_windows_dns:
            if settings.backup_dir is None:
                raise ValueError("Missing DNS backup directory")
            self._lease = WindowsDnsLease(settings.interface_index, settings.backup_dir)

    def set_policy(self, value: object, version: int, *, restriction: str | None = None,
                   policy_id: str | None = None) -> None:
        rules = parse_dns_rules(value)
        whitelist = {item["domain"]: dict(item) for item in rules["whitelist"]}
        blacklist = {item["domain"]: dict(item) for item in rules["blacklist"]}
        with self._lock:
            self._whitelist, self._blacklist, self._version = whitelist, blacklist, version
            self._restriction = restriction
            self._policy_id = policy_id

    def _decide(self, name: str) -> tuple[str, str]:
        with self._lock:
            action, reason = self._decide_locked(name)
            policy_id = self._policy_id
            # Sample the winning configured rule, never a user's queried subdomain.
            if self._restriction is not None:
                subject = self._restriction if action == "block" else "essential"
            elif is_nt6_exempt(name, self._dataset):
                subject = "nt6"
            else:
                rule = (find_rule(name, self._whitelist) or find_rule(name, self._blacklist)
                        or find_rule(name, self._dataset))
                subject = rule["domain"] if rule is not None else "unclassified"
        if self._on_decision is not None:
            self._on_decision(action, subject, policy_id)
        return action, reason

    def _decide_locked(self, name: str) -> tuple[str, str]:
        if self._restriction is not None:
            host = normalize_domain(name)
            if host == self._recovery_hostname or is_nt6_exempt(host, self._dataset):
                return "allow", "Essential Policy recovery exception"
            reason = self._restriction
            self._last_event = {"blocked_reason": reason, "reason": reason,
                                "rule_id": reason, "set_by": "agent", "subject": host,
                                "observed_at": time.time()}
            return "block", reason
        action, reason = decide_domain(name, self._dataset, self._whitelist, self._blacklist,
                                       whitelist_first=True)
        if action == "block":
            rule = find_rule(name, self._blacklist)
            if rule is not None:
                rule_id, actor, domain, why = rule["rule_id"], rule["set_by"], rule["domain"], "dns_blacklist"
            else:
                rule = find_rule(name, self._dataset)
                domain = rule["domain"] if rule is not None else name
                rule_id, actor, why = f"dataset:{domain}", "dataset", "dns_dataset"
            self._last_event = {"blocked_reason": why, "reason": reason, "rule_id": rule_id,
                                "set_by": actor, "subject": domain, "observed_at": time.time()}
        return action, reason

    def _handle(self, query: dns.message.Message) -> dns.message.Message:
        try:
            return resolve_query(query, self._decide, (self.settings.upstream, 53))
        except sqlite3.Error:
            # Surface an outbox failure to the lifecycle monitor; don't silently
            # allow an unaudited query. The Agent performs its existing rollback.
            self._group.failed.set()
            logging.error("DNS event storage unavailable")
            return make_reply(query, dns.rcode.SERVFAIL)

    def status(self) -> DnsStatus:
        with self._lock:
            return {"state": self._state, "port": self._group.port, "policy_version": self._version,
                    "windows_dns": self._windows_dns, "last_event": self._last_event.copy() if self._last_event else None}

    def healthy(self) -> bool:
        return not self._group.failed.is_set() and (self._lease is None or self._lease.healthy())

    def start(self) -> None:
        try:
            self._group.start()
            if self._lease is not None:
                self._lease.start()
            with self._lock:
                self._state = "listening"
                if self._lease is not None:
                    self._windows_dns = "applied"
        except BaseException:
            try:
                self.close()
            except Exception:
                logging.exception("DNS startup cleanup failed; recovery marker retained")
            raise

    def close(self) -> None:
        try:
            if self._lease is not None:
                try:
                    self._lease.close()
                    with self._lock:
                        self._windows_dns = "restored"
                except Exception:
                    with self._lock:
                        self._windows_dns = "rollback_failed"
                    raise
        finally:
            self._group.close()
            with self._lock:
                self._state = "stopped"
