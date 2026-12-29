import unittest
from uuid import uuid4
from tests.server import test_bug12_pending_requests as fixture


class RC2(unittest.TestCase):
    setUp = fixture.Bug12PendingTimeRequestTests.setUp

    def test_group_approval_and_protection(self):
        path = f"/children/{self.child_id}/policy"
        original = self.api.get(path).json()
        content = original["content"]
        app = {"process_name": "SearchHost.exe"}
        content["app_budgets"] = [{"group_id": "game", "limit_minutes": 1, "apps": [app]}]
        def save():
            return self.api.put(path, headers=self.csrf, json={"content": content, "expected_version": original["version"]})
        self.assertEqual(save().status_code, 422)
        app["process_name"] = "MySearchHost.exe"
        saved = save()
        self.assertEqual(saved.status_code, 200, saved.text)
        r = self.api.post("/devices/requests", headers={**self.device_headers, "Idempotency-Key": str(uuid4())},
                          json={"request_type": "extra_time", "target": "budget_game", "requested_minutes": 5})
        self.assertEqual(r.status_code, 201, r.text)
        url = "/requests/%s/review" % r.json()["id"]
        body = {"decision": "approve"}
        self.assertEqual(self.api.post(url, headers=self.csrf, json=body).status_code, 409)
        body["confirm_daily_budget"] = True
        res = self.api.post(url, headers=self.csrf, json=body)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(self.api.post(url, headers=self.csrf, json=body).status_code, 400)
        updated = self.api.get(path).json()["content"]
        self.assertEqual(updated["app_budgets"][0]["limit_minutes"], 6)
        self.assertEqual(updated["daily_quota_minutes"], content["daily_quota_minutes"])

    def test_report_and_lock(self):
        from datetime import datetime, timezone
        with self.server.SessionLocal() as db:
            now = datetime.now(timezone.utc)
            for kind, subject in [("domain_query", "test.org"), ("blocked_domain", "test.org"),
                                  ("domain_query", "example.org"), ("app_stop", "msedge.exe")]:
                db.add(self.server.Event(ts=now, child_id=self.child_id, device_id=self.device_id,
                    type=kind, subject=subject, duration_sec=35 if kind=="app_stop" else 0))
            db.commit()
        child = self.api.get("/devices/reports", headers=self.device_headers).json()
        self.assertEqual(child, self.api.get(f"/children/{self.child_id}/reports").json())
        self.assertEqual(child["total_duration_sec"], 35)
        self.assertEqual(child["blocks"]["blocked_domain"], 1)
        self.assertEqual([d["subject"] for d in child["top_domains"]], ["example.org"])
        from agent.ogk_agent.service.console import forward_tray_data
        from agent.ogk_agent.tray import w4_report_sync as view
        from unittest.mock import Mock, patch
        device = Mock()
        calls = []
        def request(path):
            calls.append(path)
            response = self.api.get(path, headers=self.device_headers)
            self.assertEqual(response.status_code, 200)
            return response.json()
        device.request.side_effect = request
        def ipc(kind, payload):
            return forward_tray_data(device, {"type":kind, **payload}), None
        with patch.object(view,"send_command",side_effect=ipc):
            data = view.build_synced_report()
            self.assertTrue(data["is_live"], data)
            self.assertEqual(data["summary"]["seconds"], 35)
            self.assertFalse(any("audits" in x for x in calls))
            self.assertTrue(view.build_synced_report(audit_only=True)["is_live"])
            self.assertIn("audits", calls[-1])
        for manual in (False, True, False):
            r = self.api.post("/devices/heartbeat", headers=self.device_headers,
                              json={"status":"locked","manual_locked":manual,"policy_version":1,"quota_used_sec":20})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertIs(self.api.get("/family/devices").json()["items"][0]["manual_locked"], manual)
