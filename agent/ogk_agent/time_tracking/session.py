import ctypes
from ctypes import wintypes


class WTSINFOEX_LEVEL1(ctypes.Structure):
    # Các trường phải đúng thứ tự theo cấu trúc Windows.
    _fields_ = [
        ("SessionId", wintypes.DWORD),
        ("SessionState", ctypes.c_int),
        ("SessionFlags", wintypes.LONG),
        ("WinStationName", wintypes.WCHAR * 33),
        ("UserName", wintypes.WCHAR * 21),
        ("DomainName", wintypes.WCHAR * 18),
        ("LogonTime", ctypes.c_longlong),
        ("ConnectTime", ctypes.c_longlong),
        ("DisconnectTime", ctypes.c_longlong),
        ("LastInputTime", ctypes.c_longlong),
        ("CurrentTime", ctypes.c_longlong),
        ("IncomingBytes", wintypes.DWORD),
        ("OutgoingBytes", wintypes.DWORD),
        ("IncomingFrames", wintypes.DWORD),
        ("OutgoingFrames", wintypes.DWORD),
        ("IncomingCompressedBytes", wintypes.DWORD),
        ("OutgoingCompressedBytes", wintypes.DWORD),
    ]


class WTSINFOEX_LEVEL(ctypes.Union):
    _fields_ = [("Level1", WTSINFOEX_LEVEL1)]


class WTSINFOEX(ctypes.Structure):
    _fields_ = [
        ("Level", wintypes.DWORD),
        ("Data", WTSINFOEX_LEVEL),
    ]
wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)

# Hàm đọc thông tin phiên Windows.
wtsapi32.WTSQuerySessionInformationW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.POINTER(ctypes.c_void_p),
    ctypes.POINTER(wintypes.DWORD),
]
wtsapi32.WTSQuerySessionInformationW.restype = wintypes.BOOL

# Windows cấp bộ nhớ cho kết quả; đọc xong phải giải phóng.
wtsapi32.WTSFreeMemory.argtypes = [ctypes.c_void_p]
wtsapi32.WTSFreeMemory.restype = None
def is_session_locked(session_id: int = 0xFFFFFFFF) -> bool:
    buffer = ctypes.c_void_p()
    size = wintypes.DWORD()

    # 0xFFFFFFFF: phiên đang chạy chương trình.
    # 25: yêu cầu thông tin mở rộng WTSSessionInfoEx.
    success = wtsapi32.WTSQuerySessionInformationW(
        None,
        session_id,
        25,
        ctypes.byref(buffer),
        ctypes.byref(size),
    )

    if not success:
        raise ctypes.WinError(ctypes.get_last_error())

    try:
        # Kiểm tra trước khi đọc vùng nhớ Windows trả về.
        if not buffer.value or size.value < ctypes.sizeof(WTSINFOEX):
            raise OSError("Invalid session information")

        info = ctypes.cast(
            buffer, ctypes.POINTER(WTSINFOEX)
        ).contents

        if info.Level != 1 or (session_id != 0xFFFFFFFF and info.Data.Level1.SessionId != session_id):
            raise OSError("Unsupported session information level")

        flags = info.Data.Level1.SessionFlags

        if flags not in (0, 1):
            raise OSError("Session lock state is unknown")

        # Windows 10/11: 0 là khóa, 1 là mở.
        return flags == 0

    finally:
        # Luôn giải phóng kết quả, kể cả khi kiểm tra dữ liệu gặp lỗi.
        wtsapi32.WTSFreeMemory(buffer)
