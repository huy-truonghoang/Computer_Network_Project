"""Integration check: telemetry version must identify the heartbeat, not WS acknowledgement."""
from datetime import datetime, timezone
import unittest
from tests.server import test_bug12_pending_requests as fixture


class Merge2712TelemetryTests(unittest.TestCase):
    setUp = fixture.Bug12PendingTimeRequestTests.setUp

    def test_family_telemetry_uses_measurement_version(self):
        stamp = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        self.server.record_device_telemetry(self.device_id, now=stamp, applied_policy_version=5,
                                            quota_used_sec=42, bonus_sec=60)
        self.server.record_device_telemetry(self.device_id, applied_policy_version=6)
        response = self.api.get("/family/devices")
        self.assertEqual(response.status_code, 200, response.text)
        item = next(x for x in response.json()["items"] if x["device_id"] == self.device_id)
        self.assertEqual(item["applied_policy_version"], 6)
        self.assertEqual(item["telemetry_policy_version"], 5)
        self.assertEqual(datetime.fromisoformat(item["telemetry_at"].replace("Z","+00:00")), stamp)
        self.assertEqual(item["quota_used_sec"], 42)
        self.assertEqual(item["bonus_sec"], 60)
