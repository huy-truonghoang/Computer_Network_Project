"""RC3 server regression tests: BUG-01 (reports outside dataset + purge), UX-02 (friendly names & background apps)."""
import unittest
from datetime import datetime, timezone

from tests.server import test_bug12_pending_requests as fixture


class RC3ReportsAndAppsTests(unittest.TestCase):
    setUp = fixture.Bug12PendingTimeRequestTests.setUp

    def test_outside_dataset_dns_reports_and_purge(self):
        with self.server.SessionLocal() as db:
            now = datetime.now(timezone.utc)
            rows = [
                ("domain_query", "wikipedia.org", 0),
                ("domain_query", "youtube.com", 0),
                ("domain_query", "facebook.com", 0),
                ("blocked_domain", "facebook.com", 0),
                ("app_stop", "WindowsCamera.exe", 60),
            ]
            for kind, subj, dur in rows:
                db.add(self.server.Event(
                    ts=now, child_id=self.child_id, device_id=self.device_id,
                    type=kind, subject=subj, duration_sec=dur,
                ))
            db.commit()

        parent_report = self.api.get(f"/children/{self.child_id}/reports?period=day&timezone=UTC%2B7").json()
        child_report = self.api.get("/devices/reports?period=day&timezone=UTC%2B7", headers=self.device_headers).json()
        self.assertEqual(parent_report, child_report)
        allowed = [d["subject"] for d in parent_report["top_domains"]]
        blocked = [b["subject"] for b in parent_report["blocks"]["top_blocked"]]
        self.assertIn("wikipedia.org", allowed)
        self.assertIn("youtube.com", allowed)
        self.assertNotIn("facebook.com", allowed)
        self.assertIn("facebook.com", blocked)

        # Heartbeat quota before purge
        hb = self.api.post("/devices/heartbeat", headers=self.device_headers,
                           json={"status": "online", "policy_version": 1, "quota_used_sec": 120})
        self.assertEqual(hb.status_code, 200)
        purge = self.api.delete(f"/children/{self.child_id}/data", headers=self.csrf)
        self.assertEqual(purge.status_code, 202, purge.text)
        after_report = self.api.get(f"/children/{self.child_id}/reports?period=day&timezone=UTC%2B7").json()
        self.assertEqual(after_report["top_domains"], [])
        self.assertEqual(after_report["blocks"]["blocked_domain"], 0)
        # Purge must not refund quota usage
        dev_info = self.api.get("/family/devices").json()["items"][0]
        self.assertEqual(dev_info["quota_used_sec"], 120)

    def test_detected_apps_friendly_names_and_background_split(self):
        res = self.api.post(
            "/devices/apps/detected",
            headers=self.device_headers,
            json={"apps": [
                {"process_name": "WindowsCamera.exe", "display_name": "WindowsCamera"},
                {"process_name": "CalculatorApp.exe", "display_name": "CalculatorApp"},
                {"process_name": "msedge.exe", "display_name": "Msedge", "sha256": "1" * 64},
                {"process_name": "mines.exe", "display_name": "Mine-finding puzzle", "sha256": "2" * 64},
                {"process_name": "SearchHost.exe", "display_name": "SearchHost"},
                {"process_name": "msedgewebview2.exe", "display_name": "Microsoft Edge WebView2"},
                {"process_name": "VBoxTray.exe", "display_name": "VirtualBox Guest Additions Tray"},
            ]},
        )
        self.assertEqual(res.status_code, 200, res.text)
        items = self.api.get(f"/children/{self.child_id}/detected-apps").json()["items"]
        by_name = {i["process_name"].lower(): i for i in items}
        self.assertNotIn("searchhost.exe", by_name)
        self.assertEqual(by_name["windowscamera.exe"]["display_name"], "Camera")
        self.assertEqual(by_name["calculatorapp.exe"]["display_name"], "Máy tính")
        self.assertEqual(by_name["msedge.exe"]["display_name"], "Microsoft Edge")
        self.assertEqual(by_name["mines.exe"]["display_name"], "Mines (Dò mìn)")
        self.assertFalse(by_name["windowscamera.exe"]["is_background"])
        self.assertFalse(by_name["mines.exe"]["is_background"])
        self.assertTrue(by_name["msedgewebview2.exe"]["is_background"])
        self.assertTrue(by_name["vboxtray.exe"]["is_background"])


if __name__ == "__main__":
    unittest.main()
