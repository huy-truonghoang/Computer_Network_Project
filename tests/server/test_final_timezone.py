"""Real ASGI + SQLite round trips: naive SQLite UTC, aware wire, local date boundaries."""
from datetime import datetime, timedelta, timezone
import unittest
from uuid import uuid4

from tests.server.test_bug12_pending_requests import Bug12PendingTimeRequestTests
from contracts.display_time import as_utc, format_timestamp
from agent.ogk_agent.tray.w4_report_sync import request_rows


class FinalTimezoneTests(unittest.TestCase):
    setUp = Bug12PendingTimeRequestTests.setUp

    def utc(self, value):
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        self.assertEqual(dt.utcoffset(), timedelta(0), value)
        return dt

    @property
    def child(self):
        return f"/children/{self.child_id}"

    def test_request_create_read_review_both_views_and_legacy_sqlite(self):
        for payload in ({"request_type": "extra_time", "requested_minutes": 15},
                        {"request_type": "unblock_mistake", "target": "mines.exe"}):
            before = datetime.now(timezone.utc)
            res = self.api.post("/devices/requests", headers={**self.device_headers, "Idempotency-Key": str(uuid4())}, json=payload)
            self.assertEqual(res.status_code, 201, res.text)
            item = res.json(); self.assertGreaterEqual(self.utc(item["created_at"]), before)
            stamp = datetime(2026, 12, 28, 16, 13, 5, tzinfo=timezone.utc)
            with self.server.SessionLocal() as db:
                req = db.get(self.server.ChildRequest, item["id"])
                req.created_at = stamp; db.commit(); db.expire_all()
                self.assertIsNone(db.get(self.server.ChildRequest, item["id"]).created_at.tzinfo)
            p = next(r for r in self.api.get(self.child+"/requests").json()["items"] if r["id"] == item["id"])
            d = self.api.get("/devices/requests", headers=self.device_headers).json()
            row = next(r for r in d["items"] if r["id"] == item["id"])
            self.assertEqual(self.utc(p["created_at"]), stamp)
            self.assertEqual(row["created_at"], p["created_at"])
            self.assertEqual(request_rows([row], d["timezone"])[0]["display_created_at"], "23:13:05 28/12/2026")
            rev = self.api.post(f"/requests/{item['id']}/review", headers=self.csrf, json={"decision":"reject"})
            self.assertEqual(rev.status_code, 200, rev.text)
            self.utc(rev.json()["reviewed_at"])
            self.assertEqual(self.utc(rev.json()["created_at"]), stamp)

    def test_report_midnight_boundary_and_configured_timezone(self):
        policy = self.api.get(self.child+"/policy").json()
        for ts, name in [("2026-12-28T16:59:59Z", "before.exe"),("2026-12-29T00:00:00+07:00", "after.exe")]:
            res = self.api.post("/events", headers=self.device_headers, json={"ts":ts,"device_id":self.device_id,"child_id":self.child_id,"type":"app_stop","subject":name,"duration_sec":10})
            self.assertEqual(res.status_code,201,res.text)
        for day, name in [("2026-12-28","before.exe"),("2026-12-29","after.exe")]:
            params={"period":"day","date":day}
            p=self.api.get(self.child+"/reports",params=params).json()
            d=self.api.get("/devices/reports",params=params,headers=self.device_headers).json()
            self.assertEqual(p,d); self.assertEqual(p["timezone"],"Asia/Ho_Chi_Minh")
            self.assertEqual([r["subject"] for r in p["top_apps"]],[name]); self.assertEqual(p["total_duration_sec"],10)
        events=self.api.get(self.child+"/events").json()["items"]
        for r in events:self.utc(r["ts"])
        updated=self.api.put(self.child+"/policy",headers=self.csrf,json={"expected_version":policy["version"],"content":{**policy["content"],"timezone":"Asia/Tokyo"}})
        self.assertEqual(updated.status_code,200,updated.text)
        self.assertEqual(self.api.get(self.child+"/reports",params={"date":"2026-12-29"}).json()["timezone"],"Asia/Tokyo")
        self.assertEqual(self.api.get("/devices/requests",headers=self.device_headers).json()["timezone"],"Asia/Tokyo")
        for api,headers in ((self.child+"/audits",{}),("/devices/audits",self.device_headers)):
            items=self.api.get(api,headers=headers).json()["items"]
            self.assertTrue(items)
            for row in items:self.utc(row["created_at"])

    def test_reward_and_device_sync_times_are_utc(self):
        base=self.child+f"/devices/{self.device_id}/rewards"
        r=self.api.post(base,headers=self.csrf,json={"title":"time test","reward_min":10}); self.assertEqual(r.status_code,201,r.text)
        task=r.json()["id"]
        r=self.api.post(f"/devices/rewards/{task}/complete",headers=self.device_headers,json={}); self.assertEqual(r.status_code,200,r.text)
        r=self.api.post(base+f"/{task}/approve",headers=self.csrf);self.assertEqual(r.status_code,200,r.text)
        p=self.api.get(base).json()["reward_tasks"][0]
        d=self.api.get("/devices/rewards",headers=self.device_headers).json()
        self.assertEqual(p,d["reward_tasks"][0]);self.assertEqual(d["timezone"],"Asia/Ho_Chi_Minh")
        self.assertLessEqual(self.utc(p["created_at"]),self.utc(p["completed_at"]))
        self.assertLessEqual(self.utc(p["completed_at"]),self.utc(p["approved_at"]))
        r=self.api.post("/devices/heartbeat",headers=self.device_headers,json={"status":"online","quota_used_sec":0,"policy_version":1})
        self.assertEqual(r.status_code,200,r.text);self.utc(r.json()["server_time"])
        item=self.api.get("/family/devices").json()["items"][0];self.utc(item["last_seen"]);self.utc(item["telemetry_at"])


class TimeDisplayTests(unittest.TestCase):
    def test_naive_utc_and_offset_same_instant_no_double_conversion(self):
        for stamp in ("2026-12-28T16:13:05", "2026-12-28T16:13:05Z", "2026-12-28T23:13:05+07:00"):
            self.assertEqual(format_timestamp(stamp),"23:13:05 28/12/2026")
            self.assertEqual(format_timestamp(stamp,"Asia/Tokyo"),"01:13:05 29/12/2026")
        self.assertEqual(format_timestamp("2026-12-28T17:00:00Z"),"00:00:00 29/12/2026")
        self.assertEqual(as_utc(datetime.fromisoformat("2026-12-28T23:13:05+07:00")).isoformat(),"2026-12-28T16:13:05+00:00")
