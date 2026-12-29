import ctypes
from ctypes import wintypes


class LASTINPUTINFO(ctypes.Structure):
    # Cấu trúc dữ liệu Windows yêu cầu để nhận thời điểm thao tác cuối.
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("dwTime", wintypes.DWORD),
    ]


# ctypes cho phép Python gọi các hàm có sẵn của Windows.
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# Khai báo kiểu tham số và kết quả của các hàm Windows.
user32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]
user32.GetLastInputInfo.restype = wintypes.BOOL

kernel32.GetTickCount.argtypes = []
kernel32.GetTickCount.restype = wintypes.DWORD


def get_idle_seconds() -> float:
    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(LASTINPUTINFO)

    # Windows ghi thời điểm thao tác cuối vào object info.
    if not user32.GetLastInputInfo(ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())

    current_tick = kernel32.GetTickCount()

    # Hai mốc đều tính bằng mili giây; xử lý cả việc bộ đếm 32-bit quay vòng.
    elapsed_ms = (current_tick - info.dwTime) & 0xFFFFFFFF
    return elapsed_ms / 1000.0
