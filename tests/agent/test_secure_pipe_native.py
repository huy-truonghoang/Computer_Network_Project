"""Native Windows IPC tests, bật riêng để tránh namespace hạn chế của runner.

Không mở UI, khóa máy, cài Service hoặc sửa dữ liệu đang dùng.
"""

import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from agent.ogk_agent.ipc.client import connect_pipe
from agent.ogk_agent.ipc.security import get_process_user_sid
from agent.ogk_agent.ipc.server import SecurePipeListener


ROOT = Path(__file__).resolve().parents[2]


def test_pipe_name():
    return chr(92) * 2 + "." + chr(92) + "pipe" + chr(92) + "ogk-native-" + uuid4().hex


@unittest.skipUnless(os.environ.get("OGK_RUN_NATIVE_TESTS") == "1", "Set OGK_RUN_NATIVE_TESTS=1 for native Windows pipes")
class SecurePipeNativeTests(unittest.TestCase):
    def test_repeated_roundtrip_and_wakeup(self):
        name = test_pipe_name()
        listener = SecurePipeListener(name, get_process_user_sid())
        errors = []

        def server():
            try:
                for index in range(3):
                    with listener.accept() as connection:
                        self.assertTrue(connection.poll(2))
                        self.assertEqual(json.loads(connection.recv_bytes()), {"type": "get_status"})
                        listener.authorize(connection)
                        connection.send_bytes(json.dumps({"ok": True, "index": index}).encode())
                with listener.accept() as connection:
                    with self.assertRaises(EOFError):
                        connection.recv_bytes()
            except BaseException as exc:
                errors.append(repr(exc))

        worker = threading.Thread(target=server, daemon=True)
        worker.start()
        try:
            for index in range(3):
                with connect_pipe(name) as connection:
                    connection.send_bytes(b'{"type":"get_status"}')
                    self.assertTrue(connection.poll(3), errors)
                    try:
                        result = json.loads(connection.recv_bytes())
                    except EOFError:
                        self.fail(str(errors))
                    self.assertEqual(result, {"ok": True, "index": index})
            with connect_pipe(name):
                pass
            worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertEqual(errors, [])
        finally:
            listener.close()

    def test_rejects_wrong_user_or_wrong_session_after_read(self):
        for wrong_user in (True, False):
            with self.subTest(wrong_user=wrong_user):
                name = test_pipe_name()
                sid = "S-1-5-21-1-2-3-1001" if wrong_user else get_process_user_sid()
                listener = SecurePipeListener(name, sid, None if wrong_user else 999999)
                errors = []

                def server():
                    try:
                        with listener.accept() as connection:
                            connection.recv_bytes()
                            with self.assertRaises(PermissionError):
                                listener.authorize(connection)
                            connection.send_bytes(b'{"rejected":true}')
                    except BaseException as exc:
                        errors.append(repr(exc))

                worker = threading.Thread(target=server, daemon=True)
                worker.start()
                try:
                    with connect_pipe(name) as connection:
                        connection.send_bytes(b'{"type":"get_status"}')
                        self.assertTrue(connection.poll(3), errors)
                        self.assertEqual(json.loads(connection.recv_bytes()), {"rejected": True})
                    worker.join(3)
                    self.assertFalse(worker.is_alive())
                    self.assertEqual(errors, [])
                finally:
                    listener.close()

    def test_agent_secure_mode_counts_and_stops_with_idle_client(self):
        # Import an toàn: initialize_state chỉ chạy khi Start.
        from agent.ogk_agent.service import console
        name = test_pipe_name()
        stop = threading.Event()
        errors = []
        with tempfile.TemporaryDirectory(prefix=".ogk-native-", dir=ROOT) as folder:
            self.assertTrue(Path(folder).resolve().is_relative_to(ROOT.resolve()))
            with patch.object(console, "PIPE_NAME", name), patch.object(console, "stop_event", stop), \
                 patch.object(console, "lock_workstation", side_effect=AssertionError("No desktop lock allowed")):
                def run():
                    try:
                        console.run_agent(True, secure_pipe=True, allowed_user_sid=get_process_user_sid(), data_dir=Path(folder))
                    except BaseException as exc:
                        errors.append(repr(exc))

                worker = threading.Thread(target=run, daemon=True)
                worker.start()
                connection = None
                try:
                    deadline = time.monotonic() + 3
                    while connection is None:
                        try:
                            connection = connect_pipe(name)
                        except FileNotFoundError:
                            if time.monotonic() >= deadline:
                                self.fail(str(errors))
                            time.sleep(0.02)
                    with connection:
                        connection.send_bytes(json.dumps({"type": "get_status", "activity": {
                            "idle_seconds": 0.0, "is_locked": False, "icon_ready": True,
                        }}).encode())
                        self.assertTrue(connection.poll(3))
                        self.assertTrue(json.loads(connection.recv_bytes())["ok"])
                    time.sleep(1.1)
                    with connect_pipe(name) as connection:
                        connection.send_bytes(b'{"type":"get_status"}')
                        self.assertTrue(connection.poll(3))
                        self.assertGreater(json.loads(connection.recv_bytes())["data"]["used_seconds"], 0)
                    # Policy -> Counter -> Pipe, mô phỏng nhịp Tray 2 giây.
                    # Chỉ kiểm tra yêu cầu chặn; không thực hiện khóa desktop.
                    from agent.ogk_agent.policy.demo_policy import get_updated_demo_policy
                    policy = get_updated_demo_policy()
                    policy["content"]["schedule"] = [[False] * 48 for _ in range(7)]
                    started = time.monotonic()
                    self.assertTrue(console.submit_policy(policy))
                    while True:
                        with connect_pipe(name) as connection:
                            connection.send_bytes(json.dumps({"type": "get_status", "activity": {
                                "idle_seconds": 0.0, "is_locked": False, "icon_ready": True,
                            }}).encode())
                            self.assertTrue(connection.poll(3))
                            data = json.loads(connection.recv_bytes())["data"]
                        delay = time.monotonic() - started
                        if data["lock_requested"]:
                            break
                        self.assertLess(delay, 5, "Outside-schedule request exceeded 5 seconds")
                        time.sleep(2)
                    self.assertLess(delay, 5)
                    self.assertEqual(data["blocked_reason"], "outside_schedule")
                    self.assertEqual(data["policy_version"], 2)
                    self.assertEqual(console.counter_store.load_policy(), policy)
                    print(f"\nNative Policy -> Counter -> IPC blocked request: {delay:.3f}s (no desktop lock)")
                    # Client kết nối nhưng không gửi vẫn không cản Stop.
                    with connect_pipe(name):
                        console.request_stop()
                        worker.join(3)
                        self.assertFalse(worker.is_alive())
                    self.assertEqual(errors, [])
                finally:
                    console.request_stop()
                    worker.join(3)


if __name__ == "__main__":
    unittest.main()
