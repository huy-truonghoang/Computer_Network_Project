"""Real ASGI/SQLite contract: purge keeps selectors actionable, no false grouping."""
from datetime import datetime, timedelta, timezone
import unittest
from uuid import uuid4

from tests.server import test_bug12_pending_requests as fixture


class FinalAppFixTests(unittest.TestCase):
    setUp = fixture.Bug12PendingTimeRequestTests.setUp

    def upload(self, apps):
        res = self.api.post("/devices/apps/detected", headers=self.device_headers, json={"apps": apps})
        self.assertEqual(res.status_code, 200, res.text)

    def items(self):
        res = self.api.get(f"/children/{self.child_id}/detected-apps?device_id={self.device_id}")
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()["items"]

    def policy(self):
        return self.api.get(f"/children/{self.child_id}/policy").json()

    def save_rules(self, rules):
        rules = [{"rule_id": f"app-{i}", "set_by": "parent:1", **r} for i, r in enumerate(rules)]
        pol = self.policy()
        res = self.api.put(f"/children/{self.child_id}/policy", headers=self.csrf, json={
            "expected_version": pol["version"], "content": {**pol["content"], "app_rules": rules},
        })
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def test_purge_erases_history_keeps_exact_policy_and_legacy_hash_manageable(self):
        sha = "a" * 64
        before_purge = datetime.now(timezone.utc).isoformat()
        self.upload([{"process_name": name, "display_name": "Mines", "sha256": sha}
                     for name in ("mines.exe", "study puzzle.exe")])
        self.assertEqual(len(self.items()), 1)
        self.assertEqual(self.items()[0]["aliases"], ["study puzzle.exe"])
        before = self.save_rules([
            {"sha256": sha, "action": "block"},
            {"process_name": "mspaint.exe", "action": "block"},
        ])
        with self.server.SessionLocal() as db:
            db.add(self.server.Event(ts=datetime.now(timezone.utc), child_id=self.child_id,
                                    device_id=self.device_id, type="blocked_app", subject="mines.exe", duration_sec=0))
            db.commit()
        res = self.api.delete(f"/children/{self.child_id}/data?include_requests=true",
                              headers={**self.csrf, "Idempotency-Key": str(uuid4())})
        self.assertEqual(res.status_code, 202, res.text)
        self.assertEqual(self.policy(), before)
        device_pol = self.api.get("/devices/policy", headers=self.device_headers).json()
        self.assertEqual(device_pol, before)
        with self.server.SessionLocal() as db:
            self.assertEqual(db.query(self.server.DetectedApp).filter_by(child_id=self.child_id).count(), 0)
            self.assertEqual(db.query(self.server.Event).filter_by(child_id=self.child_id).count(), 0)
        after = self.items()
        self.assertEqual(len(after), 2)
        self.assertTrue(all(i["source"] == "policy" and i["last_seen_at"] is None for i in after))
        self.assertEqual(next(i for i in after if i["sha256"] == sha)["process_name"], "")
        self.assertEqual(next(i for i in after if not i["sha256"])["process_name"], "mspaint.exe")
        self.upload([{"process_name": "mines.exe", "display_name": "Mines", "sha256": sha,
                      "last_seen_at": before_purge}])
        with self.server.SessionLocal() as db:
            self.assertEqual(db.query(self.server.DetectedApp).filter_by(child_id=self.child_id).count(), 0)
        # Legacy hash-only rule is still actionable, and Paint remains unchanged.
        rules = before["content"]["app_rules"]
        allowed = self.save_rules([{**r, "action": "allow"} if r.get("sha256") == sha else r for r in rules])
        self.assertEqual(allowed["content"]["app_rules"][1], rules[1])
        self.assertEqual(self.api.get("/devices/policy", headers=self.device_headers).json(), allowed)
        self.upload([{"process_name": name, "display_name": "Mines", "sha256": sha}
                     for name in ("mines.exe", "study puzzle.exe")])
        known = [i for i in self.items() if i["sha256"] == sha]
        self.assertEqual(len(known), 1)
        self.assertEqual(known[0]["aliases"], ["study puzzle.exe"])

    def test_late_pending_and_repeated_hash_upload_do_not_recreate_duplicate(self):
        now = datetime.now(timezone.utc)
        app = {"process_name": "mines.exe", "display_name": "Mines", "sha256": "b"*64,
               "last_seen_at": now.isoformat()}
        self.upload([app])
        self.upload([{**app, "sha256": None, "last_seen_at": (now-timedelta(seconds=1)).isoformat()}])
        self.assertEqual(len(self.items()), 1)
        # A genuinely newer unresolved observation remains unverified until a hash arrives.
        self.upload([{**app, "sha256": None, "last_seen_at": (now+timedelta(seconds=1)).isoformat()}])
        self.upload([{**app, "last_seen_at": (now+timedelta(seconds=2)).isoformat()}])
        self.assertEqual(len(self.items()), 1)
        self.assertEqual(self.items()[0]["sha256"], "b"*64)


if __name__ == "__main__":
    unittest.main()
