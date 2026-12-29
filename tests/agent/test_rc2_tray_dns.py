import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
import dns.message
from agent.ogk_agent.dns import transport
from agent.ogk_agent.dns.runtime import DnsRuntime, DnsSettings
from agent.ogk_agent.service import console
from agent.ogk_agent.tray import tray_ui_custom as tray


class RC2(unittest.TestCase):
    def test_dns(self):
        pool = transport.AdapterResolvers("192.0.2.1")
        pool.refresh({"Families":[{"Family":"IPv4", "StaticAddresses":["127.0.0.1", "::1", "::ffff:127.0.0.1","192.0.2.2"]}]})
        self.assertEqual(pool.addresses, ("192.0.2.2", "192.0.2.1"))
        q = dns.message.make_query("example.org", "A")
        reply = dns.message.make_response(q)
        with patch.object(transport.dns.query, "udp_with_fallback", side_effect=[OSError(),(reply,False),(reply,False)]) as send:
            self.assertIs(pool.resolve(q), reply)
            self.assertIs(pool.resolve(q), reply)
            self.assertEqual([c.args[1] for c in send.call_args_list], ["192.0.2.2","192.0.2.1","192.0.2.1"])
        rt = DnsRuntime(DnsSettings(enabled=True, upstream="192.0.2.1", port=0, ipv6=False))
        rt.set_policy({"whitelist": [], "blacklist":[{"domain":x,"rule_id":x,"set_by":"parent:1"} for x in ("test.org","example.org")]},1)
        with patch("agent.ogk_agent.dns.runtime.time.monotonic",side_effect=[0,1,59,60]):
            for host, expected in [("test.org","test.org"),("example.org","example.org"),("a.test.org","example.org"),("test.org","test.org")]:
                self.assertEqual(rt._decide(host)[0],"block")
                self.assertEqual(rt.status()["last_event"]["subject"],expected)

    def test_route(self):
        device = Mock()
        device.request.return_value={"id":3}
        def ipc(kind, payload):
            self.assertEqual(kind, "submit_time_request")
            return console.forward_time_request(device,payload), None
        with patch.object(tray,"send_command",side_effect=ipc):
            tray.send_request("time_extension",5,"budget_study","",str(uuid4()))
        self.assertEqual(device.request.call_args.kwargs["payload"]["target"],"budget_study")

    def test_large_audit(self):
        from agent.ogk_agent.network import http_client as http
        with patch.object(http,"transport_context",return_value=None),patch.object(http,"_opener") as op:
            op.open.return_value.__enter__.return_value.read.return_value=b'{"items":[{"before_value":"'+b'a'*90000+b'"}]}'
            self.assertEqual(len(http.request_json("https://example.org/devices/audits?limit=20")["items"]),1)
            with self.assertRaises(ValueError):
                http.request_json("https://example.org/devices/policy")

    def test_banner_routes(self):
        ui = Mock()
        ui.current_state = {}
        for reason, rule, expected in [("app_budget_exhausted", "budget:game:0", "time_extension"),
                                        ("app_blacklist", "parent:3", "false_positive")]:
            tray.OpenGuardTrayUI._set_block_banner(ui, {"reason": reason,"blocked_reason":reason,
                                                       "rule_id":rule,"subject":"notepad.exe"})
            tray.OpenGuardTrayUI._review_block(ui)
            self.assertEqual(ui.open_request_dialog.call_args.args[0], expected)
            self.assertEqual(ui.open_request_dialog.call_args.kwargs["default_subject"],
                             "budget_game" if expected == "time_extension" else "notepad.exe")
