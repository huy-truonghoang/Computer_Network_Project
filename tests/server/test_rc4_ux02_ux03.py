"""Targeted RC4 server tests: UX-02 (Defender/FileCoAuth), UX-03 (SHA-256 merge & exact block counts)."""
import unittest
from datetime import datetime, timedelta, timezone

from tests.server import test_bug12_pending_requests as fixture


class RC4UX02UX03Tests(unittest.TestCase):
    setUp = fixture.Bug12PendingTimeRequestTests.setUp

    def test_ux02_defender_protected_and_filecoauth_background(self):
        # Defender helper cannot be blocked via policy
        path = f"/children/{self.child_id}/policy"
        pol = self.api.get(path).json()
        content = pol["content"]
        content["app_rules"] = [{"process_name": "DefenderSessionHelper.exe", "action": "block"}]
        r = self.api.put(path, headers=self.csrf, json={"content": content, "expected_version": pol["version"]})
        self.assertEqual(r.status_code, 422)

        # Upload Defender + FileCoAuth + user app
        res = self.api.post(
            "/devices/apps/detected",
            headers=self.device_headers,
            json={"apps": [
                {"process_name": "DefenderSessionHelper.exe", "display_name": "Microsoft Defender Session Helper"},
                {"process_name": "FileCoAuth.exe", "display_name": "Microsoft OneDriveFile Co-Authoring Executable"},
                {"process_name": "WindowsCamera.exe", "display_name": "WindowsCamera"},
            ]},
        )
        self.assertEqual(res.status_code, 200, res.text)
        items = self.api.get(f"/children/{self.child_id}/detected-apps").json()["items"]
        by_proc = {i["process_name"].lower(): i for i in items}
        self.assertNotIn("defendersessionhelper.exe", by_proc)
        self.assertIn("filecoauth.exe", by_proc)
        self.assertTrue(by_proc["filecoauth.exe"]["is_background"])
        self.assertFalse(by_proc["windowscamera.exe"]["is_background"])

    def test_ux03_sha256_merges_renamed_app_without_merging_unverified_names(self):
        t0 = datetime.now(timezone.utc) - timedelta(minutes=10)
        sha_mines = "a" * 64
        sha_other = "b" * 64
        # Post in chronological order so mines.exe is naturally earliest canonical.
        for offset_min, proc, disp, sha in [
            (0, "mines.exe", "Mine-finding puzzle", sha_mines),
            (3, "study puzzle.exe", "Mine-finding puzzle", sha_mines),
            (6, "study app.exe", "Mine-finding puzzle", sha_mines),
            (7, "fake_copy_no_hash.exe", "Mine-finding puzzle", None),
            (8, "other_puzzle.exe", "Mine-finding puzzle", sha_other),
        ]:
            r = self.api.post(
                "/devices/apps/detected",
                headers=self.device_headers,
                json={"apps": [{
                    "process_name": proc, "display_name": disp, "sha256": sha,
                    "last_seen_at": (t0 + timedelta(minutes=offset_min)).isoformat(),
                }]},
            )
            self.assertEqual(r.status_code, 200, r.text)

        apps = self.api.get(f"/children/{self.child_id}/detected-apps").json()["items"]
        mines_items = [a for a in apps if a["sha256"] == sha_mines]
        self.assertEqual(len(mines_items), 1)
        m = mines_items[0]
        self.assertEqual(m["process_name"], "mines.exe")
        self.assertEqual(m["display_name"], "Mines (Dò mìn)")
        self.assertTrue(m["rename_detected"])
        self.assertEqual(m["aliases"], ["study puzzle.exe", "study app.exe"])
        # Different hash or missing hash MUST stay separate even with identical display_name!
        self.assertEqual(len([a for a in apps if a["process_name"] == "fake_copy_no_hash.exe"]), 1)
        self.assertEqual(len([a for a in apps if a["sha256"] == sha_other]), 1)

        # Insert 3 blocked_app events (1 mines.exe, 1 study puzzle.exe, 1 study app.exe)
        with self.server.SessionLocal() as db:
            now = datetime.now(timezone.utc)
            for fn in ("mines.exe", "study puzzle.exe", "study app.exe"):
                db.add(self.server.Event(
                    ts=now, child_id=self.child_id, device_id=self.device_id,
                    type="blocked_app", subject=fn, duration_sec=0,
                ))
            db.commit()

        rep = self.api.get(f"/children/{self.child_id}/reports?period=day&timezone=UTC%2B7").json()
        blocked = [b for b in rep["blocks"]["top_blocked"] if b["type"] == "blocked_app"]
        self.assertEqual(len(blocked), 1)
        b = blocked[0]
        self.assertEqual(b["subject"], "mines.exe")
        self.assertEqual(b["display_name"], "Mines (Dò mìn)")
        self.assertEqual(b["count"], 3)
        self.assertTrue(b["rename_detected"])
        self.assertEqual(b["detected_filenames"], ["study puzzle.exe", "study app.exe"])
        self.assertEqual(rep["blocks"]["blocked_app"], 3)


if __name__ == "__main__":
    unittest.main()
