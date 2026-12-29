"""RC1 Server regression suite: UX-05 session/CSRF, BUG-08 purge, BUG-04 reset filter,
FEAT-01 detected apps, and FEAT-02 reward completion evidence.
"""

import asyncio
import base64
from datetime import datetime, timedelta, timezone
import importlib
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import Mock

from fastapi.testclient import TestClient


class Rc1ServerFeaturesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = Path(tempfile.mkdtemp(prefix="ogk-rc1-server-"))
        cls._orig_cwd = os.getcwd()
        os.chdir(cls._tmpdir)
        server_dir = Path(__file__).resolve().parents[2] / "server" / "ogk_server"
        root_dir = Path(__file__).resolve().parents[2]
        sys.path[:0] = [str(root_dir), str(server_dir)]
        os.environ["SERVER_AES_GCM_KEY"] = "aa" * 32
        os.environ["DEVICE_JWT_SECRET"] = "bb" * 32
        os.environ["POLICY_HMAC_SECRET"] = "cc" * 32
        os.environ["COMMAND_HMAC_MASTER_KEY"] = "dd" * 32
        os.environ["OGK_REQUIRE_TLS"] = "0"
        for mod in ("database", "models", "schemas", "command_delivery", "main"):
            sys.modules.pop(mod, None)
        cls.database = importlib.import_module("database")
        cls.models = importlib.import_module("models")
        cls.main = importlib.import_module("main")
        cls.client = TestClient(cls.main.app, base_url="https://testserver")

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        cls.database.engine.dispose()
        os.chdir(cls._orig_cwd)
        shutil.rmtree(cls._tmpdir, ignore_errors=True)

    def _register_and_pair(self, suffix: str):
        u = f"parent_{suffix}"
        p = "StrongPass!123"
        r = self.client.post("/parents", json={"username": u, "password": p})
        self.assertEqual(r.status_code, 201, r.text)
        login = self.client.post("/auth/login", json={"username": u, "password": p})
        self.assertEqual(login.status_code, 200, login.text)
        csrf = login.json()["csrf_token"]
        headers = {"X-CSRF-Token": csrf}
        child = self.client.post("/parents/1/children" if False else f"/parents/{login.json()['parent_id']}/children",
                                 json={"display_name": f"Kid {suffix}", "age": 9}, headers=headers)
        self.assertEqual(child.status_code, 201, child.text)
        child_id = child.json().get("child_id") or child.json()["id"]
        code_res = self.client.post("/enrollment-codes", json={"child_id": child_id}, headers=headers)
        self.assertEqual(code_res.status_code, 201, code_res.text)
        dev_res = self.client.post("/devices/enroll", json={
            "enrollment_code": code_res.json()["enrollment_code"],
            "device_name": f"Máy {suffix}",
            "fingerprint": f"fp-{suffix}",
        })
        self.assertEqual(dev_res.status_code, 201, dev_res.text)
        dev_id = dev_res.json()["device_id"]
        dev_token = dev_res.json()["access_token"]
        return login.json()["parent_id"], child_id, dev_id, csrf, dev_token

    def test_ux05_session_restore_and_csrf_across_reload(self):
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/auth/session").status_code, 401)
        parent_id, child_id, _, csrf1, _ = self._register_and_pair("ux05")
        sess = self.client.get("/auth/session")
        self.assertEqual(sess.status_code, 200)
        body = sess.json()
        self.assertTrue(body["authenticated"])
        self.assertEqual(body["parent_id"], parent_id)
        self.assertEqual(body["csrf_token"], csrf1)
        self.assertIn("no-store", sess.headers.get("cache-control", ""))

        # Logout revokes session so /auth/session fails afterward
        out = self.client.post("/auth/logout", json={}, headers={"X-CSRF-Token": csrf1})
        self.assertEqual(out.status_code, 200)
        self.assertEqual(self.client.get("/auth/session").status_code, 401)

    def test_feat01_detected_apps_rbac_and_purge(self):
        self.client.cookies.clear()
        _, child_a, dev_a, csrf_a, tok_a = self._register_and_pair("fa")
        h_dev = {"Authorization": f"Bearer {tok_a}"}
        digest = "1" * 64
        r = self.client.post("/devices/apps/detected", headers=h_dev, json={
            "apps": [{"process_name": "Notepad.exe", "display_name": "Notepad", "sha256": digest}]
        })
        self.assertEqual(r.status_code, 200, r.text)
        listed = self.client.get(f"/children/{child_a}/detected-apps")
        self.assertEqual(listed.status_code, 200)
        items = listed.json()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["process_name"], "notepad.exe")
        self.assertEqual(items[0]["sha256"], digest)

        # Path traversal in process_name rejected
        bad = self.client.post("/devices/apps/detected", headers=h_dev, json={
            "apps": [{"process_name": r"C:\Windows\notepad.exe", "display_name": "Bad"}]
        })
        self.assertEqual(bad.status_code, 422)

        # Other parent cannot read child_a's detected apps (IDOR)
        self.client.cookies.clear()
        self._register_and_pair("fb")
        self.assertEqual(self.client.get(f"/children/{child_a}/detected-apps").status_code, 404)

    def test_bug08_purge_filters_revoked_and_shows_friendly_names(self):
        self.client.cookies.clear()
        _, child_id, dev_active, csrf, _ = self._register_and_pair("p_act")
        # Pair a second device then revoke it
        h = {"X-CSRF-Token": csrf}
        code2 = self.client.post("/enrollment-codes", json={"child_id": child_id}, headers=h).json()["enrollment_code"]
        dev_revoked = self.client.post("/devices/enroll", json={
            "enrollment_code": code2, "device_name": "Máy cũ đã gỡ", "fingerprint": "fp-rev-old"
        }).json()["device_id"]
        self.assertEqual(self.client.post(f"/devices/{dev_revoked}/revoke", json={}, headers=h).status_code, 200)

        purge_res = self.client.delete(f"/children/{child_id}/data?include_requests=true", headers=h)
        self.assertEqual(purge_res.status_code, 202, purge_res.text)
        body = purge_res.json()
        self.assertEqual(body["pending_device_ids"], [dev_active])
        self.assertEqual(body["pending_devices"], [{"id": dev_active, "device_name": "Máy p_act"}])

    def test_feat02_reward_evidence_validation_idor_download_reject_purge(self):
        self.client.cookies.clear()
        _, child_id, dev_id, csrf, dev_tok = self._register_and_pair("ev")
        h_parent = {"X-CSRF-Token": csrf}
        h_dev = {"Authorization": f"Bearer {dev_tok}"}
        task_id = self.client.post(
            f"/children/{child_id}/devices/{dev_id}/rewards",
            json={"title": "Chụp bài tập", "reward_min": 15},
            headers=h_parent,
        ).json()["id"]

        # Reject spoofed executable pretending to be PNG
        spoof = self.client.post(
            f"/devices/rewards/{task_id}/complete",
            headers=h_dev,
            json={"evidence": {"filename": "baitap.png", "content_base64": base64.b64encode(b"MZ-fake-exe").decode()}},
        )
        self.assertEqual(spoof.status_code, 422)

        # Reject >5MB payload
        huge = b"%PDF-1.4\n" + (b"0" * (5 * 1024 * 1024))
        over = self.client.post(
            f"/devices/rewards/{task_id}/complete",
            headers=h_dev,
            json={"evidence": {"filename": "big.pdf", "content_base64": base64.b64encode(huge).decode()}},
        )
        self.assertEqual(over.status_code, 422)

        # Accept valid PNG with sanitized filename
        png = b"\x89PNG\r\n\x1a\n" + b"PNGDATA"
        ok = self.client.post(
            f"/devices/rewards/{task_id}/complete",
            headers=h_dev,
            json={"evidence": {"filename": r"..\..\bai tap.png", "content_base64": base64.b64encode(png).decode()}},
        )
        self.assertEqual(ok.status_code, 200, ok.text)

        # Parent sees metadata & downloads safely with nosniff + sandbox CSP
        tasks = self.client.get(f"/children/{child_id}/devices/{dev_id}/rewards").json()["reward_tasks"]
        ev_meta = next(t for t in tasks if t["id"] == task_id)["evidence"]
        self.assertEqual(ev_meta["filename"], "bai tap.png")
        self.assertEqual(ev_meta["content_type"], "image/png")

        dl = self.client.get(f"/children/{child_id}/devices/{dev_id}/rewards/{task_id}/evidence")
        self.assertEqual(dl.status_code, 200)
        self.assertEqual(dl.content, png)
        self.assertEqual(dl.headers.get("x-content-type-options"), "nosniff")
        self.assertIn("sandbox", dl.headers.get("content-security-policy", ""))
        self.assertIn("no-store", dl.headers.get("cache-control", ""))

        # IDOR: another parent gets 404
        self.client.cookies.clear()
        self._register_and_pair("ev_other")
        self.assertEqual(self.client.get(f"/children/{child_id}/devices/{dev_id}/rewards/{task_id}/evidence").status_code, 404)

        # Re-login as owner, reject task -> deletes evidence & allows resubmit
        self.client.cookies.clear()
        login = self.client.post("/auth/login", json={"username": "parent_ev", "password": "StrongPass!123"})
        h_owner = {"X-CSRF-Token": login.json()["csrf_token"]}
        rej = self.client.post(f"/children/{child_id}/devices/{dev_id}/rewards/{task_id}/reject", headers=h_owner)
        self.assertEqual(rej.status_code, 200)
        self.assertEqual(rej.json()["status"], "pending")
        self.assertEqual(self.client.get(f"/children/{child_id}/devices/{dev_id}/rewards/{task_id}/evidence").status_code, 404)

    def test_bug04_proactor_reset_filter_keeps_real_exceptions(self):
        captured = []
        loop = Mock()
        loop.get_exception_handler.return_value = lambda _l, ctx: captured.append(ctx)
        self.main._install_win_proactor_reset_filter(loop)
        handler = loop.set_exception_handler.call_args.args[0]

        benign = ConnectionResetError("reset")
        benign.winerror = 10054
        handler(loop, {"exception": benign, "message": "_ProactorBasePipeTransport._call_connection_lost"})
        self.assertEqual(captured, [])

        real_err = RuntimeError("database corrupted")
        handler(loop, {"exception": real_err, "message": "task failed"})
        self.assertEqual(len(captured), 1)
        self.assertIs(captured[0]["exception"], real_err)


if __name__ == "__main__":
    unittest.main()
