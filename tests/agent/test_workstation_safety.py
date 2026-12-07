"""Mọi kiểm thử đều thay API khóa thật bằng mock."""

import unittest
from unittest.mock import patch
from agent.ogk_agent.service import workstation


class WorkstationSafetyTests(unittest.TestCase):
    def setUp(self):
        workstation.configure_locking(False)

    def tearDown(self):
        workstation.configure_locking(False)

    def test_default_does_not_call_windows_lock(self):
        with patch.object(workstation.user32, "LockWorkStation") as native:
            self.assertFalse(workstation.lock_workstation())
            native.assert_not_called()

    def test_explicit_enable_and_disable(self):
        with patch.object(workstation.user32, "LockWorkStation", return_value=True) as native:
            workstation.configure_locking(True)
            self.assertTrue(workstation.lock_workstation())
            workstation.configure_locking(False)
            self.assertFalse(workstation.lock_workstation())
            native.assert_called_once()

    def test_real_api_failure_is_reported_only_when_enabled(self):
        workstation.configure_locking(True)
        with patch.object(workstation.user32, "LockWorkStation", return_value=False), \
             patch.object(workstation.ctypes, "get_last_error", return_value=5):
            with self.assertRaises(OSError):
                workstation.lock_workstation()

    def test_string_cannot_accidentally_enable_locking(self):
        with self.assertRaises(TypeError):
            workstation.configure_locking("false")
        self.assertFalse(workstation.is_locking_enabled())


if __name__ == "__main__":
    unittest.main()
