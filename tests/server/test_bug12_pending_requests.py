"""Focused tests for BUG-12: at most one pending extra_time request per device."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone
import os
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from tests.server.test_family_and_t20 import server_app


class Bug12PendingTimeRequestTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="ogk-bug12-")))
        self.key = secrets.token_hex(32)
        stack.enter_context(patch.dict(os.environ, {
            "SERVER_AES_GCM_KEY": secrets.token_hex(32),
            "COMMAND_HMAC_MASTER_KEY": secrets.token_hex(32),
            "OGK_REQUIRE_HTTPS": "0",
        }))
        self.server, self.api = stack.enter_context(server_app(folder, self.key))
        self.server.rate_limiter.configure(max_requests=200, window_seconds=60)
        self.server.auth_rate_limiter.configure(max_requests=50, window_seconds=60)

        account = {"username": "parent-b12", "password": "StrongPassword123!"}
        self.assertEqual(self.api.post("/parents", json=account).status_code, 201)
        login = self.api.post("/auth/login", json=account)
        self.assertEqual(login.status_code, 200)
        self.parent_id = login.json()["parent_id"]
        self.csrf = {"X-CSRF-Token": login.json()["csrf_token"]}

        child = self.api.post(
            f"/parents/{self.parent_id}/children",
            headers=self.csrf,
            json={"display_name": "Kid B12"},
        )
        self.assertEqual(child.status_code, 201)
        self.child_id = child.json()["id"]

        code = self.api.post("/enrollment-codes", headers=self.csrf, json={"child_id": self.child_id})
        self.assertEqual(code.status_code, 201)
        enrolled = self.api.post(
            "/devices/enroll",
            json={
                "enrollment_code": code.json()["enrollment_code"],
                "device_name": "VM B12",
                "fingerprint": secrets.token_hex(16),
            },
        )
        self.assertEqual(enrolled.status_code, 201)
        self.device_id = enrolled.json()["device_id"]
        self.device_headers = {"Authorization": f"Bearer {enrolled.json()['access_token']}"}

    def test_single_pending_extra_time_per_device_and_reopen_after_approve_or_reject(self):
        key1 = str(uuid4())
        payload = {"request_type": "extra_time", "requested_minutes": 15, "reason": "Học tiếp"}
        first = self.api.post(
            "/devices/requests",
            headers={**self.device_headers, "Idempotency-Key": key1},
            json=payload,
        )
        self.assertEqual(first.status_code, 201, first.text)
        first_id = first.json()["id"]

        # Duplicate with a fresh key must be blocked with 409.
        dup = self.api.post(
            "/devices/requests",
            headers={**self.device_headers, "Idempotency-Key": str(uuid4())},
            json=payload,
        )
        self.assertEqual(dup.status_code, 409, dup.text)

        # Idempotent retry with the same key must still return the original 201.
        retry = self.api.post(
            "/devices/requests",
            headers={**self.device_headers, "Idempotency-Key": key1},
            json=payload,
        )
        self.assertEqual(retry.status_code, 201, retry.text)
        self.assertEqual(retry.json()["id"], first_id)

        # False-positive unblock requests remain unaffected while extra_time is pending.
        unblock = self.api.post(
            "/devices/requests",
            headers={**self.device_headers, "Idempotency-Key": str(uuid4())},
            json={"request_type": "unblock_mistake", "target": "example.edu.vn", "reason": "Học tập"},
        )
        self.assertEqual(unblock.status_code, 201, unblock.text)

        # After parent approves -> device may submit a new extra_time request.
        rev_ok = self.api.post(
            f"/requests/{first_id}/review",
            headers=self.csrf,
            json={"decision": "approve", "granted_minutes": 15, "review_note": "Đồng ý"},
        )
        self.assertEqual(rev_ok.status_code, 200, rev_ok.text)
        second = self.api.post(
            "/devices/requests",
            headers={**self.device_headers, "Idempotency-Key": str(uuid4())},
            json=payload,
        )
        self.assertEqual(second.status_code, 201, second.text)
        second_id = second.json()["id"]

        # After parent rejects -> device may submit another extra_time request.
        rev_no = self.api.post(
            f"/requests/{second_id}/review",
            headers=self.csrf,
            json={"decision": "reject", "review_note": "Nghỉ ngơi nhé"},
        )
        self.assertEqual(rev_no.status_code, 200, rev_no.text)
        third = self.api.post(
            "/devices/requests",
            headers={**self.device_headers, "Idempotency-Key": str(uuid4())},
            json=payload,
        )
        self.assertEqual(third.status_code, 201, third.text)

    def test_concurrent_extra_time_requests_allow_only_one_pending(self):
        def submit(_idx: int) -> int:
            res = self.api.post(
                "/devices/requests",
                headers={**self.device_headers, "Idempotency-Key": str(uuid4())},
                json={"request_type": "extra_time", "requested_minutes": 15, "reason": "Spam"},
            )
            return res.status_code

        with ThreadPoolExecutor(max_workers=6) as pool:
            statuses = list(pool.map(submit, range(6)))

        self.assertEqual(statuses.count(201), 1, statuses)
        self.assertEqual(statuses.count(409), 5, statuses)
        with self.server.SessionLocal() as db:
            pending_count = db.query(self.server.ChildRequest).filter_by(
                device_id=self.device_id,
                request_type="extra_time",
                status="pending",
                erased=0,
            ).count()
            self.assertEqual(pending_count, 1)

    def test_preexisting_multiple_pending_rows_are_not_deleted(self):
        now = datetime.now(timezone.utc)
        with self.server.SessionLocal() as db:
            for note in ("old-1", "old-2"):
                db.add(self.server.ChildRequest(
                    child_id=self.child_id,
                    device_id=self.device_id,
                    request_type="extra_time",
                    requested_minutes=15,
                    reason=note,
                    status="pending",
                    created_at=now,
                    erased=0,
                ))
            db.commit()

        blocked = self.api.post(
            "/devices/requests",
            headers={**self.device_headers, "Idempotency-Key": str(uuid4())},
            json={"request_type": "extra_time", "requested_minutes": 15, "reason": "new"},
        )
        self.assertEqual(blocked.status_code, 409, blocked.text)
        with self.server.SessionLocal() as db:
            rows = db.query(self.server.ChildRequest).filter_by(
                device_id=self.device_id,
                request_type="extra_time",
                status="pending",
                erased=0,
            ).all()
            self.assertEqual(len(rows), 2)


if __name__ == "__main__":
    unittest.main()
