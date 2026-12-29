"""Targeted Final Demo Hotfix server tests: BUG-01 (unblock_mistake) and BUG-02 (multi-file reward evidence)."""
import base64
import hashlib
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine

from tests.server import test_bug12_pending_requests as fixture

PNG_1 = b"\x89PNG\r\n\x1a\n" + b"IMG-ONE-CONTENT-123456"
PNG_2 = b"\x89PNG\r\n\x1a\n" + b"IMG-TWO-CONTENT-654321"
JPG_1 = b"\xff\xd8\xff\xe0" + b"JPG-CONTENT-ABC"
PDF_1 = b"%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF\n"
PNG_3 = b"\x89PNG\r\n\x1a\n" + b"IMG-THREE-CONTENT-XYZ"
PNG_OTHER = b"\x89PNG\r\n\x1a\n" + b"TASK2-DISTINCT-FILE"


def _ev_item(name: str, raw: bytes) -> dict:
    return {"filename": name, "content_base64": base64.b64encode(raw).decode("ascii")}


class DemoHotfixServerTests(unittest.TestCase):
    setUp = fixture.Bug12PendingTimeRequestTests.setUp

    def _put_policy(self, dns_rules: dict, app_rules: list | None = None):
        pol = self.api.get(f"/children/{self.child_id}/policy").json()
        content = dict(pol["content"])
        content["dns_rules"] = dns_rules
        if app_rules is not None:
            content["app_rules"] = app_rules
        res = self.api.put(
            f"/children/{self.child_id}/policy",
            json={"content": content, "expected_version": pol["version"]},
            headers=self.csrf,
        )
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def test_bug01_unblock_blacklist_dataset_doh_reject_and_idempotency(self):
        # 1. Blacklist youtube.com and keep safesearch True + another blocked site intact
        p1 = self._put_policy({
            "whitelist": [],
            "blacklist": [
                {"domain": "youtube.com", "rule_id": "bl-yt", "set_by": "parent:1"},
                {"domain": "example.org", "rule_id": "bl-ex", "set_by": "parent:1"},
            ],
            "safesearch": True,
        })
        r_yt = self.api.post("/devices/requests", json={
            "request_type": "unblock_mistake", "target": "youtube.com", "reason": "Học tiếng Anh",
        }, headers={**self.device_headers, "Idempotency-Key": str(uuid4())})
        self.assertEqual(r_yt.status_code, 201, r_yt.text)
        req_id = r_yt.json()["id"]

        rev = self.api.post(f"/requests/{req_id}/review", json={"decision": "approve", "review_note": "OK"}, headers=self.csrf)
        self.assertEqual(rev.status_code, 200, rev.text)
        self.assertEqual(rev.json()["status"], "approved")

        p2 = self.api.get("/devices/policy", headers=self.device_headers).json()
        self.assertGreater(p2["version"], p1["version"])
        bl_domains = {r["domain"] for r in p2["content"]["dns_rules"]["blacklist"]}
        self.assertNotIn("youtube.com", bl_domains)
        self.assertIn("example.org", bl_domains)
        self.assertTrue(p2["content"]["dns_rules"]["safesearch"])

        # Repeated approve must fail cleanly with 400 and NOT bump policy version
        rep = self.api.post(f"/requests/{req_id}/review", json={"decision": "approve"}, headers=self.csrf)
        self.assertEqual(rep.status_code, 400)
        p2_check = self.api.get("/devices/policy", headers=self.device_headers).json()
        self.assertEqual(p2_check["version"], p2["version"])

        # 2. Reject keeps blacklist intact
        r_ex = self.api.post("/devices/requests", json={
            "request_type": "unblock_mistake", "target": "example.org", "reason": "Xin mở",
        }, headers={**self.device_headers, "Idempotency-Key": str(uuid4())}).json()
        rej = self.api.post(f"/requests/{r_ex['id']}/review", json={"decision": "reject"}, headers=self.csrf)
        self.assertEqual(rej.status_code, 200)
        p3 = self.api.get("/devices/policy", headers=self.device_headers).json()
        self.assertEqual(p3["version"], p2["version"])
        self.assertIn("example.org", {r["domain"] for r in p3["content"]["dns_rules"]["blacklist"]})

        # 3. Dataset-blocked site (facebook.com) -> adds whitelist exception
        r_fb = self.api.post("/devices/requests", json={
            "request_type": "unblock_mistake", "target": "facebook.com", "reason": "Xem lớp học",
        }, headers={**self.device_headers, "Idempotency-Key": str(uuid4())}).json()
        rev_fb = self.api.post(f"/requests/{r_fb['id']}/review", json={"decision": "approve"}, headers=self.csrf)
        self.assertEqual(rev_fb.status_code, 200, rev_fb.text)
        p4 = self.api.get("/devices/policy", headers=self.device_headers).json()
        wl_domains = {r["domain"] for r in p4["content"]["dns_rules"]["whitelist"]}
        self.assertIn("facebook.com", wl_domains)

        # 4. DoH endpoint must remain protected (409)
        r_doh = self.api.post("/devices/requests", json={
            "request_type": "unblock_mistake", "target": "dns.google", "reason": "bypass",
        }, headers={**self.device_headers, "Idempotency-Key": str(uuid4())}).json()
        rev_doh = self.api.post(f"/requests/{r_doh['id']}/review", json={"decision": "approve"}, headers=self.csrf)
        self.assertEqual(rev_doh.status_code, 409)

    def test_bug02_two_same_title_tasks_5_files_vs_1_file_and_6th_rejected(self):
        base_url = f"/children/{self.child_id}/devices/{self.device_id}/rewards"
        t1 = self.api.post(base_url, json={"title": "Hoàn thành bài tập toán", "reward_min": 15}, headers=self.csrf).json()["id"]
        t2 = self.api.post(base_url, json={"title": "Hoàn thành bài tập toán", "reward_min": 15}, headers=self.csrf).json()["id"]
        self.assertNotEqual(t1, t2)

        # 6th file must be rejected (422)
        six = [_ev_item(f"f{i}.png", PNG_1) for i in range(6)]
        r6 = self.api.post(f"/devices/rewards/{t1}/complete", json={"evidences": six}, headers=self.device_headers)
        self.assertEqual(r6.status_code, 422, r6.text)

        # Attach 5 distinct files to task #1, 1 distinct file to task #2
        five = [
            _ev_item("bai1.png", PNG_1),
            _ev_item("bai2.png", PNG_2),
            _ev_item("bai3.jpg", JPG_1),
            _ev_item("bai4.pdf", PDF_1),
            _ev_item("bai5.png", PNG_3),
        ]
        c1 = self.api.post(f"/devices/rewards/{t1}/complete", json={"evidences": five}, headers=self.device_headers)
        self.assertEqual(c1.status_code, 200, c1.text)
        c2 = self.api.post(f"/devices/rewards/{t2}/complete", json={"evidences": [_ev_item("task2_only.png", PNG_OTHER)]}, headers=self.device_headers)
        self.assertEqual(c2.status_code, 200, c2.text)

        rows = {r["id"]: r for r in self.api.get(base_url).json()["reward_tasks"]}
        self.assertEqual(len(rows[t1]["evidences"]), 5)
        self.assertEqual([e["filename"] for e in rows[t1]["evidences"]], ["bai1.png", "bai2.png", "bai3.jpg", "bai4.pdf", "bai5.png"])
        self.assertEqual(len(rows[t2]["evidences"]), 1)
        self.assertEqual(rows[t2]["evidences"][0]["filename"], "task2_only.png")

        ev1_id = rows[t1]["evidences"][0]["id"]
        ev4_id = rows[t1]["evidences"][3]["id"]
        ev_t2_id = rows[t2]["evidences"][0]["id"]
        self.assertEqual(self.api.get(f"{base_url}/{t1}/evidence?evidence_id={ev1_id}").content, PNG_1)
        self.assertEqual(self.api.get(f"{base_url}/{t1}/evidence?evidence_id={ev4_id}").content, PDF_1)
        self.assertEqual(self.api.get(f"{base_url}/{t2}/evidence?evidence_id={ev_t2_id}").content, PNG_OTHER)
        self.assertEqual(self.api.get(f"{base_url}/{t1}/evidence?evidence_id={ev_t2_id}").status_code, 404)

        # Approve task #1 once; repeat approve is strictly idempotent (same command_id, never double-grant)
        ap1 = self.api.post(f"{base_url}/{t1}/approve", json={}, headers=self.csrf)
        self.assertEqual(ap1.status_code, 200, ap1.text)
        ap1_dup = self.api.post(f"{base_url}/{t1}/approve", json={}, headers=self.csrf)
        self.assertEqual(ap1_dup.status_code, 200, ap1_dup.text)
        self.assertEqual(ap1_dup.json(), ap1.json())

        # Reject task #2 cleans up its evidence row & file
        rej2 = self.api.post(f"{base_url}/{t2}/reject", json={}, headers=self.csrf)
        self.assertEqual(rej2.status_code, 200, rej2.text)
        rows_after = {r["id"]: r for r in self.api.get(base_url).json()["reward_tasks"]}
        self.assertEqual(rows_after[t2]["status"], "pending")
        self.assertEqual(rows_after[t2]["evidences"], [])

    def test_bug02_legacy_single_pk_migration_preserves_existing_row(self):
        import main as srv_main
        with tempfile.TemporaryDirectory() as td:
            db_file = Path(td) / "legacy.db"
            with closing(sqlite3.connect(db_file)) as conn:
                conn.execute("CREATE TABLE reward_tasks (id VARCHAR(32) PRIMARY KEY)")
                conn.execute("CREATE TABLE children (id INTEGER PRIMARY KEY)")
                conn.execute("CREATE TABLE devices (id INTEGER PRIMARY KEY)")
                conn.execute("""
                    CREATE TABLE reward_evidence (
                        task_id VARCHAR(32) PRIMARY KEY,
                        child_id INTEGER NOT NULL,
                        device_id INTEGER NOT NULL,
                        original_filename TEXT NOT NULL,
                        stored_name VARCHAR(80) NOT NULL UNIQUE,
                        content_type VARCHAR(64) NOT NULL,
                        size_bytes INTEGER NOT NULL,
                        sha256 VARCHAR(64) NOT NULL,
                        created_at DATETIME NOT NULL
                    )
                """)
                conn.execute(
                    "INSERT INTO reward_evidence VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("taskabc" + "0" * 25, 1, 2, "old.png", "stored.png", "image/png", 12,
                     hashlib.sha256(b"x").hexdigest(), "2026-12-28T00:00:00+00:00"),
                )
                conn.commit()
            eng = create_engine(f"sqlite:///{db_file.as_posix()}")
            try:
                with patch.object(srv_main, "engine", eng):
                    srv_main.ensure_reward_evidence_schema()
                with closing(sqlite3.connect(db_file)) as conn:
                    cols = [r[1] for r in conn.execute("PRAGMA table_info(reward_evidence)").fetchall()]
                    self.assertIn("id", cols)
                    rows = conn.execute("SELECT id, task_id, original_filename, stored_name FROM reward_evidence").fetchall()
                    self.assertEqual(len(rows), 1)
                    self.assertEqual(len(rows[0][0]), 32)
                    self.assertEqual(rows[0][2], "old.png")
            finally:
                eng.dispose()


if __name__ == "__main__":
    unittest.main()
