"""Kiểm tra lỗi kết nối và quyền sở hữu handle; không chạy Agent hoặc UI."""

import unittest
from contextlib import ExitStack
from unittest.mock import patch
from uuid import uuid4

import pywintypes

from agent.ogk_agent.ipc import client


class PipeClientTests(unittest.TestCase):
    def test_win32_errors_keep_existing_caller_contract(self):
        for code, expected in ((2, FileNotFoundError), (5, PermissionError), (121, OSError)):
            with self.subTest(code=code):
                error = pywintypes.error(code, "test-only", "simulated failure")
                with patch.object(client, "_open_pipe", side_effect=error):
                    with self.assertRaises(expected) as raised:
                        client.connect_pipe("test-only")
                self.assertEqual(raised.exception.winerror, code)

    def test_wait_only_on_busy_and_propagate_access_denied(self):
        busy = pywintypes.error(231, "CreateFile", "busy")
        denied = pywintypes.error(5, "CreateFile", "denied")
        with patch.object(client.win32pipe, "WaitNamedPipe") as wait, patch.object(
            client.win32file, "CreateFile", side_effect=[busy, denied, denied]
        ):
            for _ in range(2):
                with self.assertRaises(PermissionError):
                    client.connect_pipe("test-only")
            wait.assert_called_once_with("test-only", 3000)

    def test_real_missing_pipe_raises_file_not_found(self):
        prefix = chr(92) * 2 + "." + chr(92) + "pipe" + chr(92)
        with self.assertRaises(FileNotFoundError):
            client.connect_pipe(prefix + "ogk-missing-test-" + uuid4().hex)

    def test_numeric_handles_cleanup_and_ownership_transfer(self):
        class Handle:
            detached = False

            def __int__(self):
                return 123

            def Detach(self):
                self.detached = True
                return 123

        for failure in (None, "mode", "wrapper"):
            with self.subTest(failure=failure), ExitStack() as stack:
                handle = Handle()
                stack.enter_context(patch.object(client.win32pipe, "WaitNamedPipe"))
                create = stack.enter_context(patch.object(client.win32file, "CreateFile", return_value=handle))
                mode = stack.enter_context(patch.object(client.win32pipe, "SetNamedPipeHandleState"))
                close = stack.enter_context(patch.object(client.win32api, "CloseHandle"))
                connection = object()
                wrapper = stack.enter_context(patch.object(client, "PipeConnection", return_value=connection))
                if failure == "mode":
                    mode.side_effect = pywintypes.error(87, "SetNamedPipeHandleState", "test-only")
                elif failure == "wrapper":
                    wrapper.side_effect = ValueError("test-only")

                if failure is None:
                    self.assertIs(client.connect_pipe("test-only"), connection)
                    close.assert_not_called()
                    wrapper.assert_called_once_with(123)
                else:
                    with self.assertRaises(OSError if failure == "mode" else ValueError):
                        client.connect_pipe("test-only")
                    close.assert_called_once_with(123)
                self.assertTrue(handle.detached)
                self.assertEqual(create.call_args.args[1], client.PIPE_CLIENT_ACCESS)
                self.assertEqual(client.PIPE_CLIENT_ACCESS & 4, 0)
                self.assertIs(type(mode.call_args.args[0]), int)


if __name__ == "__main__":
    unittest.main()
