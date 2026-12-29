from multiprocessing.connection import PipeConnection

import ctypes
import os
import pywintypes
import win32api
import win32con
import win32file
import win32pipe

from agent.ogk_agent.ipc.security import PIPE_CLIENT_ACCESS


LOCAL_PIPE_PREFIX = "\\\\.\\pipe\\"
PIPE_NAME = os.environ.get("OGK_PIPE_NAME", LOCAL_PIPE_PREFIX + "ogk_agent")
if not PIPE_NAME.lower().startswith(LOCAL_PIPE_PREFIX) or len(PIPE_NAME) == len(LOCAL_PIPE_PREFIX):
    raise ValueError("OGK_PIPE_NAME must name a local Windows pipe")


def connect_pipe(pipe_name: str) -> PipeConnection:
    # Giữ cùng kiểu lỗi với Client cũ để Tray và wake_ipc xử lý được.
    try:
        return _open_pipe(pipe_name)
    except pywintypes.error as exc:
        raise ctypes.WinError(exc.winerror) from exc


def _open_pipe(pipe_name: str) -> PipeConnection:
    # Open first. WaitNamedPipe may fail even for an available local pipe.
    def open_existing():
        return win32file.CreateFile(
            pipe_name, PIPE_CLIENT_ACCESS, 0, None, win32con.OPEN_EXISTING,
            win32con.FILE_FLAG_OVERLAPPED | win32con.SECURITY_SQOS_PRESENT
            | win32file.SECURITY_IDENTIFICATION, None,
        )

    try:
        handle = open_existing()
    except pywintypes.error as exc:
        if exc.winerror != 231:  # ERROR_PIPE_BUSY
            raise
        win32pipe.WaitNamedPipe(pipe_name, 750)
        handle = open_existing()

    raw_handle: int | None = None
    try:
        # Giữ chế độ truyền theo message như Pipe hiện tại.
        win32pipe.SetNamedPipeHandleState(
            int(handle),
            win32pipe.PIPE_READMODE_MESSAGE,
            None,
            None,
        )

        # Chuyển quyền quản lý handle sang PipeConnection.
        raw_handle = int(handle.Detach())
        return PipeConnection(raw_handle)
    except BaseException:
        # Khởi tạo thất bại thì đóng handle để tránh rò tài nguyên.
        if raw_handle is None:
            # Detach trước khi đóng để PyHANDLE không đóng lại khi bị hủy.
            win32api.CloseHandle(int(handle.Detach()))
        else:
            win32api.CloseHandle(raw_handle)
        raise
