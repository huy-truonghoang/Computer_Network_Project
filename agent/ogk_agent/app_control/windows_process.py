"""Terminate only a revalidated, noncritical Windows process using one handle."""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os
from pathlib import Path


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    created_at: float
    exe: Path


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.IsProcessCritical.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
kernel32.IsProcessCritical.restype = wintypes.BOOL
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                              ctypes.POINTER(wintypes.DWORD)]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
kernel32.GetProcessTimes.restype = wintypes.BOOL
kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
kernel32.TerminateProcess.restype = wintypes.BOOL
kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
kernel32.GetExitCodeProcess.restype = wintypes.BOOL
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD


def process_image(pid: int) -> Path:
    """Get an absolute image path when psutil cannot map a Windows device path."""
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        image = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(image))
        if not kernel32.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        path = Path(image.value)
        if not path.is_absolute():
            raise OSError("Unable to resolve the process image drive")
        return path.resolve(strict=True)
    finally:
        kernel32.CloseHandle(handle)


def terminate_verified(identity: ProcessIdentity) -> str:
    # QUERY_LIMITED_INFORMATION | TERMINATE | SYNCHRONIZE. No debug privilege elevation.
    handle = kernel32.OpenProcess(0x1000 | 0x0001 | 0x100000, False, identity.pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        critical = wintypes.BOOL()
        if not kernel32.IsProcessCritical(handle, ctypes.byref(critical)):
            raise ctypes.WinError(ctypes.get_last_error())
        if critical.value:
            return "protected"
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel32.GetProcessTimes(handle, *(ctypes.byref(t) for t in (created, exited, kernel, user))):
            raise ctypes.WinError(ctypes.get_last_error())
        started = ((created.dwHighDateTime << 32) | created.dwLowDateTime) / 10_000_000 - 11644473600
        image = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(image))
        if not kernel32.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            resolved_image = Path(image.value).resolve()
        except OSError:
            resolved_image = Path(image.value)
        if abs(started - identity.created_at) > 0.05 or os.path.normcase(str(resolved_image)) != os.path.normcase(str(identity.exe)):
            return "identity_changed"
        if not kernel32.TerminateProcess(handle, 1):
            last_err = ctypes.get_last_error()
            if last_err == 5:  # ERROR_ACCESS_DENIED can occur if process is already exiting.
                exit_code = wintypes.DWORD()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) and exit_code.value != 259:
                    return "terminated"
            raise ctypes.WinError(last_err)
        waited = kernel32.WaitForSingleObject(handle, 1000)
        if waited == 0:
            return "terminated"
        if waited == 258:
            return "termination_pending"
        raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.CloseHandle(handle)
