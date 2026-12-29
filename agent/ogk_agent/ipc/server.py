import ctypes
from multiprocessing.connection import Connection, PipeConnection

import pywintypes
import win32api
import win32con
import win32event
import win32file
import win32pipe
import win32security
import win32ts
import winerror

from agent.ogk_agent.ipc.security import (
    build_pipe_security, close_owned_handle, detach_owned_handle, get_process_user_sid,
)


def create_pipe_handle(
    pipe_name: str,
    allowed_user_sid: str,
    first_instance: bool = True,
    server_user_sid: str | None = None,
):
    # Lấy cấu hình quyền đã xây ở bước trước.
    security = build_pipe_security(allowed_user_sid, server_user_sid)

    flags = (
        win32pipe.PIPE_ACCESS_DUPLEX
        | win32con.FILE_FLAG_OVERLAPPED
    )
    if first_instance:
        flags |= win32pipe.FILE_FLAG_FIRST_PIPE_INSTANCE
    return win32pipe.CreateNamedPipe(
        pipe_name, flags,
        win32pipe.PIPE_TYPE_MESSAGE | win32pipe.PIPE_READMODE_MESSAGE
        | win32pipe.PIPE_WAIT | win32pipe.PIPE_REJECT_REMOTE_CLIENTS,
        win32pipe.PIPE_UNLIMITED_INSTANCES, 65536, 65536, 3000, security,
    )


class SecurePipeListener:
    """Một worker IPC, giữ sẵn instance kế tiếp để không bỏ trống tên Pipe."""

    def __init__(self, pipe_name: str, allowed_user_sid: str,
                 allowed_session_id: int | None = None):
        self.address = pipe_name
        self.allowed_user_sid = win32security.ConvertSidToStringSid(
            win32security.ConvertStringSidToSid(allowed_user_sid)
        )
        self.follow_console = allowed_session_id is None
        self.allowed_session_id = (
            win32ts.WTSGetActiveConsoleSessionId()
            if allowed_session_id is None else allowed_session_id
        )
        if self.allowed_session_id == 0xFFFFFFFF:
            raise ValueError("No active console session; start Tray after login")
        self._server_sid = get_process_user_sid()
        self._closed = False
        self._handles = [self._new_handle(first=True)]

    def _new_handle(self, first=False):
        return create_pipe_handle(
            self.address, self.allowed_user_sid, first, self._server_sid
        )

    def accept(self, stop_event=None) -> PipeConnection:
        try:
            return self._accept(stop_event)
        except pywintypes.error as exc:
            raise ctypes.WinError(exc.winerror) from exc

    def _accept(self, stop_event=None) -> PipeConnection:
        if self._closed:
            raise OSError("Pipe listener is closed")
        # Chỉ lấy handle đang chờ ra sau khi tạo được handle dự phòng.
        self._handles.append(self._new_handle())
        handle = self._handles.pop(0)
        event = None
        pending = False
        raw_handle = None
        try:
            event = win32event.CreateEvent(None, True, False, None)
            overlapped = pywintypes.OVERLAPPED()
            overlapped.hEvent = int(event)
            try:
                result = win32pipe.ConnectNamedPipe(int(handle), overlapped)
                pending = result == winerror.ERROR_IO_PENDING
            except pywintypes.error as exc:
                if exc.winerror not in (winerror.ERROR_PIPE_CONNECTED, winerror.ERROR_NO_DATA):
                    raise
            if pending:
                # Nhịp ngắn để Ctrl+C được xử lý trong chế độ debug.
                while win32event.WaitForSingleObject(int(event), 100) == win32event.WAIT_TIMEOUT:
                    if stop_event is not None and stop_event.is_set():
                        # Cancel on the issuing thread in the cleanup path below.
                        raise InterruptedError("Agent stopped during Pipe accept")
                win32file.GetOverlappedResult(int(handle), overlapped, True)
                pending = False
            raw_handle = detach_owned_handle(handle)
            return PipeConnection(raw_handle)
        except BaseException:
            if pending:
                try:
                    # IO này được phát từ chính thread accept nên CancelIo phù hợp.
                    win32file.CancelIo(int(handle))
                    win32file.GetOverlappedResult(int(handle), overlapped, True)
                except pywintypes.error:
                    pass
            close_owned_handle(raw_handle if raw_handle is not None else handle)
            raise
        finally:
            close_owned_handle(event)

    @staticmethod
    def client_pid(connection):
        # Diagnostic only. SID/session checks remain mandatory even for a known PID.
        pid = ctypes.c_ulong()
        if ctypes.windll.kernel32.GetNamedPipeClientProcessId(
                ctypes.c_void_p(connection.fileno()), ctypes.byref(pid)):
            return pid.value
        return None

    def authorize(self, connection: Connection | PipeConnection) -> None:
        """Gọi SAU recv_bytes: kiểm tra token của client đã gửi message."""
        try:
            win32security.ImpersonateNamedPipeClient(connection.fileno())
            try:
                token = win32security.OpenThreadToken(
                    int(win32api.GetCurrentThread()), win32con.TOKEN_QUERY, True
                )
                try:
                    sid, _ = win32security.GetTokenInformation(token, win32security.TokenUser)
                    user_sid = win32security.ConvertSidToStringSid(sid)
                    session_id = win32security.GetTokenInformation(token, win32security.TokenSessionId)
                finally:
                    close_owned_handle(token)
            finally:
                # Luôn trở về quyền server trước khi truy cập DB hoặc xử lý luật.
                win32security.RevertToSelf()
        except pywintypes.error as exc:
            raise PermissionError("Could not verify Pipe client") from exc
        expected = win32ts.WTSGetActiveConsoleSessionId() if self.follow_console else self.allowed_session_id
        if user_sid != self.allowed_user_sid or session_id != expected or expected in (0, 0xFFFFFFFF):
            raise PermissionError("Pipe client account or session does not match")
        self.allowed_session_id = expected

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        while self._handles:
            close_owned_handle(self._handles.pop())

