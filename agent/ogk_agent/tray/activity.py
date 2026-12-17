"""Windows Tray activity reports and Agent IPC polling."""

import json
import threading

from PIL import Image, ImageDraw

from agent.ogk_agent.ipc.client import PIPE_NAME, connect_pipe
from agent.ogk_agent.service.workstation import lock_workstation
from agent.ogk_agent.time_tracking.idle import get_idle_seconds
from agent.ogk_agent.time_tracking.session import is_session_locked


TIMEOUT_SEC = 3        # quá 3 giây không trả lời -> timeout
POLL_SEC = 2           # chu kỳ hỏi Agent
CONNECT_ERRORS = {
    "agent_not_running": "Agent chưa chạy (không thấy pipe)",
    "timeout": f"Agent không trả lời sau {TIMEOUT_SEC} giây",
    "connection_lost": "Kết nối tới Agent bị ngắt giữa chừng",
    "connect_error": "Không kết nối được tới Agent",
    "bad_response": "Phản hồi của Agent không phải JSON hợp lệ",
    "activity_error":"Không đọc được trạng thái phiên người dùng",
    "tray_not_ready": "Biểu tượng khay chưa sẵn sàng",
}


# ---------------------------------------------------------------- IPC client
def send_command(cmd_type: str, *, icon_ready: bool = False, payload: dict | None = None,
                 include_foreground: bool = False):
    """
    Gửi {"type": cmd_type}. Trả về (response_dict, None) nếu có phản hồi JSON,
    hoặc (None, mã_lỗi) nếu lỗi kết nối / timeout (khi đó Agent không trả JSON).
    """
    request:dict[str, object]={**(payload or {}), "type":cmd_type}
    if cmd_type =="get_status":
        # Chỉ báo hoạt động sau khi callback tạo icon xác nhận sẵn sàng.
        if icon_ready is not True:
            return None, "tray_not_ready"
        try:
            request["activity"]={
                "idle_seconds":get_idle_seconds(),
                "is_locked":is_session_locked(),
                "icon_ready": True,
            }
            if include_foreground and not request["activity"]["is_locked"]:
                from agent.ogk_agent.ipc.app_budget import foreground_sample
                request["activity"]["foreground"] = foreground_sample()
        except OSError:
            return None, "activity_error"
    try:
        conn = connect_pipe(PIPE_NAME)
    except FileNotFoundError:
        return None, "agent_not_running"
    except OSError:
        return None, "connect_error"

    try:
        with conn:
            conn.send_bytes(json.dumps(request).encode("utf-8"))
            if not conn.poll(16 if cmd_type == "get_report" else TIMEOUT_SEC):
                return None, "timeout"
            raw = conn.recv_bytes(65536)
        return json.loads(raw.decode("utf-8")), None
    except (EOFError, OSError):
        return None, "connection_lost"
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, "bad_response"

def handle_lock_request(response:object)->None:
    if not isinstance(response, dict):
        return
    if response.get("ok") is not True:
        return
    data=response.get("data")
    if not isinstance(data, dict):
        return
    if data.get("lock_requested") is not True:
        return
    try:
        if not is_session_locked():
            lock_workstation()
    except OSError as exc:
        print(f"[Tray] Không khóa được phiên: {exc}")
def icon_registered(icon) -> bool:
    """Query the shell registration, including icons in the overflow panel."""
    import ctypes as ct
    from ctypes import wintypes as wt

    class IconId(ct.Structure):
        _fields_ = [("size", wt.DWORD), ("hwnd", wt.HWND), ("uid", wt.UINT), ("guid", ct.c_byte * 16)]

    hwnd = getattr(icon, "_hwnd", None)
    if not icon.visible or not hwnd:
        return False
    # pystray 0.19.5 passes hID to NOTIFYICONDATAW, whose actual uID stays zero.
    key = IconId(ct.sizeof(IconId), hwnd, 0)
    rect = wt.RECT()
    return ct.windll.shell32.Shell_NotifyIconGetRect(ct.byref(key), ct.byref(rect)) >= 0


class AgentPoller(threading.Thread):
    """Luồng nền hỏi get_status định kỳ, giữ kết quả mới nhất cho giao diện đọc."""

    def __init__(self, icon_ready: threading.Event) -> None:
        super().__init__(daemon=True)
        self._icon_ready = icon_ready
        self.icon_present = None
        self._lock = threading.Lock()
        self._latest = (None, "agent_not_running")
        self._stop_event = threading.Event()

    def run(self) -> None:
        include_foreground = False
        while not self._stop_event.is_set():
            # Có thể dừng trong lúc chờ icon, không gửi IPC quá sớm.
            if not self._icon_ready.wait(0.2):
                continue
            if self._stop_event.is_set():
                break
            if self.icon_present is not None and not self.icon_present():
                with self._lock:
                    self._latest = (None, "tray_not_ready")
                self._stop_event.wait(POLL_SEC)
                continue
            result = send_command(
                "get_status", icon_ready=self._icon_ready.is_set(),
                **({"include_foreground": True} if include_foreground else {})
            )

            with self._lock:
                self._latest = result

            # Xử lý sau khi đã nhả lock của bộ lưu kết quả.
            response, error = result
            data = response.get("data") if isinstance(response, dict) else None
            include_foreground = isinstance(data, dict) and bool(data.get("app_budgets"))
            if (
                error is None
                and self._icon_ready.is_set()
                and not self._stop_event.is_set()
                and (self.icon_present is None or self.icon_present())
            ):
                handle_lock_request(response)

            self._stop_event.wait(POLL_SEC)

    def latest(self):
        with self._lock:
            return self._latest

    def stop(self) -> None:
        self._stop_event.set()
        if self.is_alive() and threading.current_thread() is not self:
            self.join(timeout=4.0)


# ---------------------------------------------------------------- Icon
def make_icon_image(color: str = "#2e8b57") -> Image.Image:
    img = Image.new("RGB", (64, 64), "white")
    draw = ImageDraw.Draw(img)
    draw.ellipse((6, 6, 58, 58), fill=color)
    draw.text((24, 22), "OG", fill="white")
    return img

def block_event_text(data: dict) -> str:
    event = data.get("last_block_event")
    if isinstance(event, dict) and event.get("reason"):
        return f"Sự kiện: {event['reason']}"
    return ""
