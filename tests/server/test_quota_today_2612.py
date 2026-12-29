"""Real ASGI and SQLite contract test, not VM evidence."""
import unittest
from uuid import uuid4

from tests.server.test_bug12_pending_requests import Bug12PendingTimeRequestTests


class QuotaTodayApiTests(unittest.TestCase):
    setUp = Bug12PendingTimeRequestTests.setUp

    def test_today_override_version_clear_ownership_and_legacy_preserve(self):
        url = f"/children/{self.child_id}/quota-today"
        before = self.api.get(url).json()
        self.assertIn("default_minutes", before)
        self.assertIsNone(before["override_minutes"])
        self.assertFalse(before["is_override"])

        policyurl = f"/children/{self.child_id}/policy"
        original = self.api.get(policyurl).json()["content"]["daily_quota_minutes"]
        result = self.api.put(url, headers=self.csrf, json={"expected_version": before["version"], "minutes": 2})
        self.assertEqual(result.status_code, 200, result.text)
        wire = result.json()
        self.assertEqual(wire["content"]["daily_quota_minutes"], original)
        self.assertEqual(wire["content"]["daily_quota_overrides"][before["date"]], 2)

        after = self.api.get(url).json()
        self.assertEqual(after["minutes"], 2)
        self.assertEqual(after["override_minutes"], 2)
        self.assertEqual(after["default_minutes"], before["default_minutes"])
        self.assertTrue(after["is_override"])

        # Stale version, bool, missing minutes, and missing CSRF rejected.
        self.assertEqual(self.api.put(url, headers=self.csrf, json={"expected_version": before["version"], "minutes": 3}).status_code, 409)
        self.assertEqual(self.api.put(url, headers=self.csrf, json={"expected_version": wire["version"], "minutes": True}).status_code, 422)
        self.assertEqual(self.api.put(url, headers=self.csrf, json={"expected_version": wire["version"]}).status_code, 422)
        self.assertEqual(self.api.put(url, json={"expected_version": wire["version"], "minutes": 3}).status_code, 403)

        # Legacy PUT omitting timezone and daily_quota_overrides preserves override.
        content = wire["content"]
        content.pop("daily_quota_overrides")
        content.pop("timezone")
        legacy = self.api.put(policyurl, headers=self.csrf, json={"expected_version": wire["version"], "content": content})
        self.assertEqual(legacy.status_code, 200, legacy.text)
        self.assertEqual(legacy.json()["content"]["daily_quota_overrides"][before["date"]], 2)
        from agent.ogk_agent.policy.server_policy import adapt_server_policy
        p = adapt_server_policy(legacy.json(), child_id=self.child_id, hmac_key=self.key.encode())
        self.assertEqual(p["content"]["daily_quota_overrides"][before["date"]], 2)

        # Clearing override via minutes: null reverts to default_minutes.
        cleared = self.api.put(url, headers=self.csrf, json={"expected_version": legacy.json()["version"], "minutes": None})
        self.assertEqual(cleared.status_code, 200, cleared.text)
        self.assertNotIn(before["date"], cleared.json()["content"]["daily_quota_overrides"])
        reverted = self.api.get(url).json()
        self.assertFalse(reverted["is_override"])
        self.assertIsNone(reverted["override_minutes"])
        self.assertEqual(reverted["minutes"], before["default_minutes"])

        self.api.post("/auth/logout", headers=self.csrf)
        self.assertEqual(self.api.get(url).status_code, 401)

    def test_device_requests_has_pending_extra_time_beyond_page_limit(self):
        first = self.api.post(
            "/devices/requests",
            headers={**self.device_headers, "Idempotency-Key": str(uuid4())},
            json={"request_type": "extra_time", "requested_minutes": 15, "reason": "Học tiếp"},
        )
        self.assertEqual(first.status_code, 201, first.text)
        req_id = first.json()["id"]

        for i in range(21):
            res = self.api.post(
                "/devices/requests",
                headers={**self.device_headers, "Idempotency-Key": str(uuid4())},
                json={"request_type": "unblock_mistake", "target": f"app{i}.exe", "reason": "Học tập"},
            )
            self.assertEqual(res.status_code, 201, res.text)

        page1 = self.api.get("/devices/requests?page=1&limit=20", headers=self.device_headers)
        self.assertEqual(page1.status_code, 200, page1.text)
        data = page1.json()
        self.assertTrue(data["has_pending_extra_time"])
        self.assertFalse(any(item["request_type"] == "extra_time" for item in data["items"]))

        # After parent approves, has_pending_extra_time becomes False.
        rev = self.api.post(
            f"/requests/{req_id}/review",
            headers=self.csrf,
            json={"decision": "approve", "granted_minutes": 15},
        )
        self.assertEqual(rev.status_code, 200, rev.text)
        after = self.api.get("/devices/requests?page=1&limit=20", headers=self.device_headers).json()
        self.assertFalse(after["has_pending_extra_time"])

    def test_foreground_outbox_retry_parent_child_reports(self):
        import tempfile
        from datetime import datetime, timezone
        from pathlib import Path
        from agent.ogk_agent.storage.counter_store import CounterStore
        from agent.ogk_agent.storage.event_queue import EventQueue

        stamp = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.db"
            store = CounterStore(path)
            queue = EventQueue(path, self.device_id, self.child_id)
            store.save(
                stamp.date(), 12,
                write_events=lambda conn: queue.record_foreground(
                    "game.exe", 12, stamp.date(), stamp, None, conn, 0,
                ),
            )
            store.save(
                stamp.date(), 12,
                write_events=lambda conn: queue.flush_foreground(conn, 0),
            )
            rows = queue.read_pending(100)
            self.assertEqual(len(rows), 1)
            payload = {"purge_epoch": 0, "event_ids": [r.event_id for r in rows], "events": [r.event for r in rows]}
            first = self.api.post("/events/batch", headers=self.device_headers, json=payload)
            self.assertEqual(first.status_code, 201, first.text)
            again = self.api.post("/events/batch", headers=self.device_headers, json=payload)
            self.assertEqual(again.status_code, 201, again.text)
            self.assertEqual(again.json()["inserted"], 0)
            a = self.api.get(f"/children/{self.child_id}/reports?period=day&timezone=Asia/Ho_Chi_Minh")
            b = self.api.get("/devices/reports?period=day&timezone=Asia/Ho_Chi_Minh", headers=self.device_headers)
            self.assertEqual(a.status_code, 200, a.text)
            self.assertEqual(b.status_code, 200, b.text)
            self.assertEqual(a.json(), b.json())
            self.assertEqual(a.json()["total_duration_sec"], 12)
            self.assertEqual(a.json()["top_apps"][0]["subject"], "game.exe")
            self.assertEqual(a.json()["top_apps"][0]["count"], 1)
