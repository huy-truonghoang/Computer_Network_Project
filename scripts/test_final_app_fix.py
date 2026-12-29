"""Run focused tests without an unrelated site-packages/tests package shadowing ours."""
import os
from pathlib import Path
import secrets
import sys
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
local_tests = types.ModuleType("tests")
local_tests.__path__ = [str(ROOT / "tests")]
sys.modules["tests"] = local_tests
for name in ("SERVER_AES_GCM_KEY", "POLICY_HMAC_SECRET", "COMMAND_HMAC_MASTER_KEY", "DEVICE_JWT_SECRET"):
    os.environ[name] = secrets.token_hex(32)
os.environ["OGK_REQUIRE_HTTPS"] = "0"

if __name__ == "__main__":
    names = sys.argv[1:] or [
        "tests.agent.test_final_app_fix",
        "tests.server.test_final_app_fix",
        "tests.agent.test_app_control",
        "tests.agent.test_rc1_apps_and_tray",
        "tests.agent.test_rc3_dns_tray_apps",
        "tests.agent.test_rc4_watchdog_and_rename",
        "tests.agent.test_urgent_demo_fix",
        "tests.server.test_rc3_reports_and_apps",
        "tests.server.test_rc4_ux02_ux03",
        "tests.server.test_demo_hotfix_unblock_and_evidence",
        "tests.integration.test_t04_t05.T04T05IntegrationTests.test_remote_purge_offline_restart_expiry_lost_ack_and_multiple_devices",
    ]
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromNames(names))
    sys.exit(not result.wasSuccessful())
