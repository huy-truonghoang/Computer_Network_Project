"""Regression tests for VM reindex, watchdog and Tray reconnect. No live DNS writes or Windows locks."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from agent.ogk_agent.dns import windows_config as dns
from agent.ogk_agent.dns.runtime import parse_dns_settings
from agent.ogk_agent.service import console
from agent.ogk_agent.tray.activity import AgentPoller
from agent.ogk_agent.tray.tray_ui_custom import OpenGuardTrayUI


class VmRegression(unittest.TestCase):
    def test_legacy_adapter_stable_and_ambiguous(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            guid = str(uuid4())
            for n, value in enumerate([guid, guid.upper(), str(uuid4())]):
                row = dict(Computer=os.environ["COMPUTERNAME"], AdapterGuid=value, Version=1, Families=["IPv4"])
                (folder / f"dns-backup-{n}.json").write_text(json.dumps(row))
                if n < 2:
                    self.assertEqual(dns.legacy_guid(folder), guid)
            with self.assertRaises(ValueError):
                dns.legacy_guid(folder)

    def test_guid_and_failure_log(self):
        guid = str(uuid4())
        settings = parse_dns_settings(dict(enabled=True, manage_windows_dns=True, upstream="1.1.1.1",
                                           interface_index=4, interface_guid=guid, backup_dir="dns"), Path.cwd())
        with patch.object(dns.subprocess, "run", return_value=Mock(returncode=1, stdout="index=7", stderr="denied")) as run:
            with self.assertLogs(dns.logger, "ERROR") as log, self.assertRaises(OSError):
                dns._configure("Apply", 4, Path("backup.json"), settings.interface_guid)
            self.assertEqual(run.call_args.args[0][-2:], ["-AdapterGuid", guid])
            self.assertIn("index=7", log.output[0])
            self.assertIn("denied", log.output[0])

    def test_new_activity_only(self):
        with patch.object(console, "tray_activity", None):
            sample = dict(icon_ready=True, idle_seconds=0, is_locked=True)
            now = time.monotonic()
            self.assertTrue(console.update_tray_activity(sample, sampled_at=now))
            self.assertFalse(console.update_tray_activity(sample, sampled_at=now-1))
            self.assertFalse(console.update_tray_activity(sample, sampled_at=now-8.19))
            self.assertFalse(console.update_tray_activity(sample, sampled_at=now+10))
            self.assertEqual(console.tray_activity["received_at"], now)

    def test_frozen_poller_expires(self):
        poller = AgentPoller(threading.Event())
        poller._latest = ({"ok": True}, None)
        poller._received = time.monotonic() - 7
        self.assertEqual(poller.latest(), (None, "timeout"))

    def test_disconnected_resets_display_then_recovers(self):
        ui = OpenGuardTrayUI.__new__(OpenGuardTrayUI)
        for attr in ("root", "poller", "agent_status_var", "quota_main_var", "quota_sub_var", "progress_bar",
                     "ask_time", "schedule_var", "sync_footer_var", "_render_recent_requests", "_set_block_banner"):
            setattr(ui, attr, Mock())
        ui.root.winfo_children.return_value = []
        ui.current_state = {"time_state": "grace"}
        ui.poller.latest.return_value = (None, "timeout")
        ui.refresh_agent_status()
        ui.agent_status_var.set.assert_called_with("Đang chờ Agent")
        ui.poller.latest.return_value = ({"ok": True, "data": dict(time_state="blocked", quota_seconds=180,
            used_seconds=240, remaining_seconds=0, blocked_reason="quota_exhausted", policy_version=3)}, None)
        ui.refresh_agent_status()
        self.assertIn("Đã hết thời gian", ui.quota_sub_var.set.call_args.args[0])
        ui.ask_time.pack.assert_called_once()

    def test_dns_health_probe_survives_policy_restriction_without_bypassing_domains(self):
        import dns.message
        import dns.rcode
        from agent.ogk_agent.dns.runtime import DnsRuntime, DnsSettings, HEALTH_PROBE_DOMAIN
        from agent.ogk_agent.dns.transport import handle_wire

        decisions = []
        runtime = DnsRuntime(
            DnsSettings(enabled=True, upstream="1.1.1.1", port=0),
            on_decision=lambda *args: decisions.append(args),
        )
        runtime.set_policy(
            {
                "whitelist": [],
                "blacklist": [{"domain": "example.com", "rule_id": "dns-bl-1", "set_by": "parent:1"}],
            },
            1,
            restriction="policy_clock_rollback",
        )
        for udp in (True, False):
            probe = dns.message.make_query(HEALTH_PROBE_DOMAIN, "A")
            wire = handle_wire(probe.to_wire(), runtime._handle, udp=udp)
            assert wire is not None
            reply = dns.message.from_wire(wire)
            self.assertEqual(reply.rcode(), dns.rcode.NOERROR)
            self.assertEqual(reply.answer[0][0].to_text(), "127.0.0.1")

        self.assertEqual(decisions, [])
        self.assertIsNone(runtime.status()["last_event"])

        # Real domains and non-A probe queries must remain strictly blocked.
        for name, qtype in (("example.com", "A"), (HEALTH_PROBE_DOMAIN, "AAAA")):
            query = dns.message.make_query(name, qtype)
            wire = handle_wire(query.to_wire(), runtime._handle, udp=True)
            assert wire is not None
            # BUG-02: Blocked domains return fast NXDOMAIN.
            self.assertEqual(dns.message.from_wire(wire).rcode(), dns.rcode.NXDOMAIN)

        script = (Path(__file__).resolve().parents[2] / "scripts" / "configure_dns_windows.ps1").read_text(encoding="utf-8")
        self.assertIn("[string]$ProbeName = 'health.openguard.internal'", script)
