"""T07 lifecycle and DNS acceptance in a lab; never alter Windows DNS or lock the desktop."""

from pathlib import Path
from io import BytesIO, StringIO
import json
import socket
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import dns.message
import dns.rcode

from agent.ogk_agent.dns.domain_rules import DATASET_PATH, decide_domain, index_domain_list, load_rules
from agent.ogk_agent.dns.proxy import build_query_handler
from agent.ogk_agent.dns.safesearch import make_cname_reply
from agent.ogk_agent.dns.transport import DnsServerGroup, handle_wire, make_reply
from agent.ogk_agent.dns.runtime import DnsRuntime, DnsSettings, parse_dns_settings
from agent.ogk_agent.dns.windows_config import WindowsDnsLease, restore_lease, watch_lease
from contracts.dns_rules import parse_dns_rules
from agent.ogk_agent.service import console
from agent.ogk_agent.tray.tray_ui_custom import agent_status_text


class T07RuntimeTests(unittest.TestCase):
    def test_dns_settings_are_opt_in_and_validate_management(self):
        self.assertFalse(parse_dns_settings(None, Path.cwd()).enabled)
        for raw in ({"enabled": True, "upstream": "127.0.0.1"},
                    {"manage_windows_dns": True}, {"enabled": "yes"}):
            with self.assertRaises(ValueError):
                parse_dns_settings(raw, Path.cwd())

    def test_live_rules_and_metadata_keep_whitelist_and_nt6_precedence(self):
        runtime = DnsRuntime(DnsSettings(enabled=True, upstream="1.1.1.1", port=0))
        rules = {"whitelist": [], "blacklist": [
            {"domain": "example.com", "rule_id": "dns-1", "set_by": "parent:1"},
            {"domain": "edu.vn", "rule_id": "dns-2", "set_by": "parent:1"},
        ]}
        runtime.set_policy(rules, 1)
        self.assertEqual(runtime._decide("a.example.com")[0], "block")
        event = runtime.status()["last_event"]
        assert event is not None
        self.assertEqual(event["rule_id"], "dns-1")
        self.assertEqual(runtime._decide("school.edu.vn")[0], "allow")
        rules["whitelist"].append({"domain": "example.com", "rule_id": "dns-white", "set_by": "parent:1"})
        runtime.set_policy(rules, 2)
        self.assertEqual(runtime._decide("a.example.com")[0], "allow")
        runtime.set_policy(parse_dns_rules(rules), 2)
        self.assertEqual(runtime._decide("a.example.com")[0], "allow")

    def test_windows_lease_apply_restore_and_watchdog_eof_are_mocked(self):
        with tempfile.TemporaryDirectory(prefix="ogk-dns-lease-") as folder:
            directory = Path(folder)
            lease = WindowsDnsLease(7, directory)
            child = Mock(stdin=BytesIO(), stdout=BytesIO(b"ready\r\n"))
            child.poll.return_value = None
            def configure(action, adapter, backup):
                self.assertEqual(adapter, 7 if action == "Apply" else 0)
                if action == "Apply":
                    backup.write_text("mock-backup", encoding="utf-8")
            with patch("agent.ogk_agent.dns.windows_config.subprocess.Popen", return_value=child), \
                 patch("agent.ogk_agent.dns.windows_config._configure", side_effect=configure) as commands:
                lease.start()
                self.assertTrue((directory / "active.json").exists())
                lease.close()
            self.assertEqual([call.args[0] for call in commands.call_args_list], ["Apply", "Rollback"])
            self.assertFalse((directory / "active.json").exists())
            self.assertTrue(lease.backup.exists())
            # A watchdog sees EOF after parent death, restores, then removes only its marker.
            data = {"version": 1, "lease_id": "crash", "adapter": 7, "backup": str(lease.backup),
                    "parent_pid": 999999, "parent_started": 0.0}
            (directory / "active.json").write_text(json.dumps(data), encoding="utf-8")
            with patch("agent.ogk_agent.dns.windows_config._configure") as rollback:
                self.assertEqual(watch_lease(directory, "crash", StringIO("")), 0)
                rollback.assert_called_once_with("Rollback", 0, lease.backup)  # saved GUID survives adapter reindexing
            self.assertFalse((directory / "active.json").exists())

    def test_failed_rollback_retains_backup_marker_and_closes_dns_listeners(self):
        with tempfile.TemporaryDirectory(prefix="ogk-dns-failure-") as folder:
            directory = Path(folder)
            backup = directory / "backup.json"
            backup.write_text("mock", encoding="utf-8")
            data = {"version": 1, "lease_id": "failure", "adapter": 7, "backup": str(backup),
                    "parent_pid": 999999, "parent_started": 0.0}
            (directory / "active.json").write_text(json.dumps(data), encoding="utf-8")
            with patch("agent.ogk_agent.dns.windows_config._configure", side_effect=OSError("mock rollback error")):
                with self.assertRaises(OSError):
                    restore_lease(directory, "failure")
            self.assertTrue((directory / "active.json").exists())
            runtime = DnsRuntime(DnsSettings(enabled=True, upstream="1.1.1.1", port=0))
            runtime.start()
            runtime._lease = Mock()
            runtime._lease.close.side_effect = OSError("mock rollback error")
            port = runtime._group.port
            with self.assertRaises(OSError):
                runtime.close()
            self.assertEqual(runtime.status()["windows_dns"], "rollback_failed")
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.bind(("127.0.0.1", port))

    def test_dead_watchdog_prevents_windows_dns_apply(self):
        with tempfile.TemporaryDirectory(prefix="ogk-dns-dead-guard-") as folder:
            lease = WindowsDnsLease(7, Path(folder))
            child = Mock(stdin=BytesIO(), stdout=BytesIO(b"ready\n"))
            child.poll.return_value = 1
            with patch("agent.ogk_agent.dns.windows_config.subprocess.Popen", return_value=child), \
                 patch("agent.ogk_agent.dns.windows_config._configure") as configure:
                with self.assertRaises(OSError):
                    lease.start()
            configure.assert_not_called()

    def test_powershell_restore_preserves_dhcp_and_refuses_unowned_changes(self):
        source = (Path(__file__).resolve().parents[2] / "scripts/configure_dns_windows.ps1").read_text(encoding="utf-8")
        function = source[source.index("function Restore-AdapterDns"):source.index("\nif ($Action -eq 'Status')")]
        mock = r'''
$ErrorActionPreference = 'Stop'
$OnlyIfOwned = $true
$loopback = @{IPv4='127.0.0.1'; IPv6='::1'}
$script:static = @{IPv4=@('127.0.0.1'); IPv6=@('::1')}
$script:current = @{IPv4=@('127.0.0.1'); IPv6=@('::1')}
$script:count = 0
function Get-StaticDns($Guid, $Family) { $script:static[$Family] }
function Get-DnsRecord($Index, $Family) { [pscustomobject]@{Family=$Family; ServerAddresses=$script:current[$Family]} }
function Set-DnsClientServerAddress($InputObject, $ServerAddresses, [switch]$ResetServerAddresses, [switch]$Confirm) {
    $script:count++
    $family=$InputObject.Family
    if ($ResetServerAddresses) { $script:static[$family]=@(); $script:current[$family]=@('2001:db8::53') }
    else { $script:static[$family]=@($ServerAddresses); $script:current[$family]=@($ServerAddresses) }
}
function Clear-DnsClientCache { }
'''
        assertions = r'''
$adapter=[pscustomobject]@{ifIndex=7; InterfaceGuid='11111111-1111-1111-1111-111111111111'}
$families=@([pscustomobject]@{Family='IPv4'; StaticAddresses=@('8.8.8.8')}, [pscustomobject]@{Family='IPv6'; StaticAddresses=@()})
Restore-AdapterDns $adapter $families
if ($script:count -ne 2 -or $script:static.IPv4[0] -ne '8.8.8.8' -or @($script:static.IPv6).Count -ne 0) { throw 'Restore failed' }
$script:static.IPv4=@('9.9.9.9'); $script:current.IPv4=@('9.9.9.9'); $script:count=0
$refused=$false
try { Restore-AdapterDns $adapter $families } catch { $refused=$true }
if (-not $refused -or $script:count -ne 0) { throw 'Unowned DNS was overwritten' }
Write-Output 'MOCK static/DHCP rollback and ownership PASS'
'''
        # Pure mock, no NetTCPIP module or NIC. Use the installed shell's normal policy.
        import shutil
        shell = shutil.which("pwsh.exe") or "powershell.exe"
        with tempfile.TemporaryDirectory(prefix="ogk-dns-ps-") as folder:
            script = Path(folder) / "mock-rollback.ps1"
            script.write_text(mock + function + assertions, encoding="utf-8-sig")
            result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-File", str(script)],
                                    capture_output=True, text=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode and "running scripts" in result.stderr and "disabled" in result.stderr:
            self.skipTest(f"{Path(shell).name} execution policy blocks .ps1 files; no bypass enabled")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ownership PASS", result.stdout)

    def test_listener_group_closes_and_releases_lab_port(self):
        group = DnsServerGroup(0, lambda query: make_reply(query, dns.rcode.REFUSED))
        group.start()
        port = group.port
        self.assertFalse(group.failed.is_set())
        group.close()
        group.close()
        again = DnsServerGroup(port, lambda query: make_reply(query, dns.rcode.REFUSED))
        try:
            again.start()
        finally:
            again.close()

    def test_ephemeral_udp_port_unavailable_for_tcp(self):
        from agent.ogk_agent.dns import transport
        tcp = transport._TCPServer
        ports = []

        def bind(address, handler):
            ports.append(address[1])
            if len(ports) == 1:
                error = PermissionError("TCP port unavailable")
                error.winerror = 10013
                raise error
            return tcp(address, handler)

        group = DnsServerGroup(0, lambda query: make_reply(query, dns.rcode.REFUSED), ipv6=False)
        with patch.object(transport, "_TCPServer", side_effect=bind):
            try:
                group.start()
                self.assertEqual(len(ports), 2)
                self.assertEqual(group.port, ports[-1])
            finally:
                group.close()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind(("127.0.0.1", ports[0]))
        ports.clear()
        fixed = DnsServerGroup(group.port, lambda query: make_reply(query, dns.rcode.REFUSED), ipv6=False)
        with patch.object(transport, "_TCPServer", side_effect=bind):
            with self.assertRaises(PermissionError):
                fixed.start()
        self.assertEqual(ports, [group.port])

    def test_partial_bind_failure_closes_previously_bound_sockets(self):
        group = DnsServerGroup(0, lambda query: make_reply(query, dns.rcode.REFUSED))
        with patch("agent.ogk_agent.dns.transport._TCPServer", side_effect=OSError("lab bind failure")):
            with self.assertRaises(OSError):
                group.start()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind(("127.0.0.1", group.port))

    def test_domain_boundary_nt6_and_priority(self):
        rules = load_rules(DATASET_PATH)
        names = index_domain_list(["example.com"])
        self.assertEqual(decide_domain("a.b.example.com", {}, {}, names, whitelist_first=True)[0], "block")
        self.assertEqual(decide_domain("notexample.com", {}, {}, names, whitelist_first=True)[0], "allow")
        self.assertEqual(decide_domain("a.edu.vn", rules, {}, index_domain_list(["edu.vn"]),
                                       whitelist_first=False)[0], "allow")
        self.assertEqual(decide_domain("a.example.com", {}, names, names, whitelist_first=True)[0], "allow")

    def test_wire_block_malformed_and_upstream_failure(self):
        handler = build_query_handler(("1.1.1.1", 53), DATASET_PATH, [], ["example.com"], whitelist_first=True)
        query = dns.message.make_query("a.example.com", "A")
        wire = handle_wire(query.to_wire(), handler, udp=True)
        assert wire is not None
        # BUG-02: Blocked domains return fast NXDOMAIN (avoiding Windows Dnscache retries / BAD_CONFIG on REFUSED).
        self.assertEqual(dns.message.from_wire(wire).rcode(), dns.rcode.NXDOMAIN)
        self.assertIsNone(handle_wire(b"bad", handler, udp=True))
        with patch("agent.ogk_agent.dns.transport.dns.query.udp_with_fallback", side_effect=OSError("offline")):
            allowed = dns.message.make_query("ordinary-unknown.example", "A")
            wire = handle_wire(allowed.to_wire(), handler, udp=True)
        assert wire is not None
        self.assertEqual(dns.message.from_wire(wire).rcode(), dns.rcode.SERVFAIL)

    def test_safesearch_cname_and_fail_closed_response(self):
        cname = dns.message.make_query("www.google.com", "CNAME")
        reply = make_cname_reply(cname, "forcesafesearch.google.com.", ("1.1.1.1", 53))
        self.assertEqual(reply.answer[0][0].to_text(), "forcesafesearch.google.com.")
        query = dns.message.make_query("www.google.com", "A")
        with patch("agent.ogk_agent.dns.safesearch.forward_udp", return_value=make_reply(query, dns.rcode.SERVFAIL)):
            reply = make_cname_reply(query, "forcesafesearch.google.com.", ("1.1.1.1", 53))
        self.assertEqual(reply.rcode(), dns.rcode.SERVFAIL)
        self.assertEqual(reply.answer, [])

    def test_tray_renders_metadata_remaining_and_emergency_reason(self):
        data = {"remaining_seconds": 900, "quota_seconds": 1200, "used_seconds": 300,
                "policy_version": 2, "time_state": "blocked", "blocked_reason": "emergency_lock",
                "last_block": {"blocked_reason": "app_blacklist", "rule_id": "lab-rule", "set_by": "parent:1"}}
        status, detail = agent_status_text(data)
        self.assertIn("900/1200", status)
        self.assertIn("lab-rule", detail)
        self.assertIn("parent:1", detail)
        self.assertIn("phụ huynh", detail)

    def test_worker_start_failure_still_stops_started_worker_and_listener(self):
        instances = []
        class LabThread:
            def __init__(self, **kwargs):
                self.ident = None
                self.join = Mock()
                instances.append(self)
            def start(self):
                if len(instances) == 2:
                    raise RuntimeError("lab worker startup failure")
                self.ident = 1
        stop = threading.Event()
        listener = Mock()
        with tempfile.TemporaryDirectory(prefix="ogk-runtime-") as folder, \
             patch.object(console.DeviceClient, "load", return_value=None), \
             patch.object(console, "Listener", return_value=listener), \
             patch.object(console.threading, "Thread", LabThread), \
             patch.object(console, "stop_event", stop), \
             patch.object(console, "request_stop", side_effect=stop.set):
            with self.assertRaisesRegex(RuntimeError, "startup failure"):
                console.run_agent(data_dir=Path(folder))
        self.assertTrue(stop.is_set())
        instances[0].join.assert_called_once()
        listener.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
