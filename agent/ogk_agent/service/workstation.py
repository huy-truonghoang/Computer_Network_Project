import ctypes
import logging
from ctypes import wintypes

user32= ctypes.WinDLL("user32", use_last_error=True)
# LockWorkStation không nhận tham số, trả về kết quả kiểu BOOL.
user32.LockWorkStation.argtypes = []
user32.LockWorkStation.restype = wintypes.BOOL

# Prototype mặc định mô phỏng; mỗi process phải chủ động bật khóa thật.
_physical_lock_enabled = False


def configure_locking(enabled: bool = False) -> None:
    global _physical_lock_enabled
    if type(enabled) is not bool:
        raise TypeError("enabled must be a bool")
    _physical_lock_enabled = enabled


def is_locking_enabled() -> bool:
    return _physical_lock_enabled


def lock_workstation() -> bool:
    # Yêu cầu Windows khóa phiên tương tác hiện tại.
    if not _physical_lock_enabled:
        logging.info("SIMULATION: workstation lock requested; desktop unchanged")
        return False
    if not user32.LockWorkStation():
        raise ctypes.WinError(ctypes.get_last_error())
    return True


if __name__ == "__main__":
    # Chỉ chạy khi mở trực tiếp module này, không chạy khi được import.
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--allow-workstation-lock", action="store_true")
    options = parser.parse_args()
    configure_locking(options.allow_workstation_lock)
    if is_locking_enabled():
        input("Nhấn Enter để KHÓA MÀN HÌNH THẬT...")
    locked = lock_workstation()
    print("Đã yêu cầu khóa Windows." if locked else "Mô phỏng: không khóa màn hình.")
