"""
tray_demo.py - Tray UI mẫu cho OpenGuard Kids (phần của Nam Bảo), theo IPC v1.

- NT1: icon khay hệ thống luôn hiển thị + thông báo khi khởi động
- Một luồng nền hỏi Agent mỗi 2 giây: {"type": "get_status"}
- Cửa sổ tkinter hiển thị trạng thái; lỗi kết nối / timeout 3 giây được báo rõ

Cài thư viện:  pip install pywin32 pystray pillow
Chạy:          python tray_demo.py   (chạy Agent của Huy hoặc fake_service.py trước)
"""
import json
import threading
import tkinter as tk
from multiprocessing.connection import Client

import pystray
from PIL import Image, ImageDraw

PIPE_ADDRESS = r"\\.\pipe\ogk_agent"
TIMEOUT_SEC = 3        # quá 3 giây không trả lời -> timeout
POLL_SEC = 2           # chu kỳ hỏi Agent
UI_REFRESH_MS = 500    # chu kỳ cập nhật giao diện

CONNECT_ERRORS = {
    "agent_not_running": "Agent chưa chạy (không thấy pipe)",
    "timeout": f"Agent không trả lời sau {TIMEOUT_SEC} giây",
    "connection_lost": "Kết nối tới Agent bị ngắt giữa chừng",
    "connect_error": "Không kết nối được tới Agent",
    "bad_response": "Phản hồi của Agent không phải JSON hợp lệ",
}


# ---------------------------------------------------------------- IPC client
def send_command(cmd_type: str):
    """
    Gửi {"type": cmd_type}. Trả về (response_dict, None) nếu có phản hồi JSON,
    hoặc (None, mã_lỗi) nếu lỗi kết nối / timeout (khi đó Agent không trả JSON).
    """
    try:
        conn = Client(PIPE_ADDRESS, family="AF_PIPE")
    except FileNotFoundError:
        return None, "agent_not_running"
    except OSError:
        return None, "connect_error"

    try:
        with conn:
            conn.send_bytes(json.dumps({"type": cmd_type}).encode("utf-8"))
            if not conn.poll(TIMEOUT_SEC):
                return None, "timeout"
            raw = conn.recv_bytes()
        return json.loads(raw.decode("utf-8")), None
    except (EOFError, OSError):
        return None, "connection_lost"
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, "bad_response"


class AgentPoller(threading.Thread):
    """Luồng nền hỏi get_status định kỳ, giữ kết quả mới nhất cho giao diện đọc."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self._lock = threading.Lock()
        self._latest = (None, "agent_not_running")
        self._stop_event = threading.Event()

    def run(self) -> None:
        while not self._stop_event.is_set():
            result = send_command("get_status")
            with self._lock:
                self._latest = result
            self._stop_event.wait(POLL_SEC)

    def latest(self):
        with self._lock:
            return self._latest

    def stop(self) -> None:
        self._stop_event.set()


# ---------------------------------------------------------------- Icon
def make_icon_image(color: str = "#2e8b57") -> Image.Image:
    img = Image.new("RGB", (64, 64), "white")
    draw = ImageDraw.Draw(img)
    draw.ellipse((6, 6, 58, 58), fill=color)
    draw.text((24, 22), "OG", fill="white")
    return img


# ---------------------------------------------------------------- App
class TrayApp:
    def __init__(self) -> None:
        self.poller = AgentPoller()

        self.root = tk.Tk()
        self.root.title("OpenGuard Kids")
        self.root.geometry("360x190")
        self.root.resizable(False, False)
        # bấm X chỉ ẩn cửa sổ, icon vẫn còn ở khay (NT1: luôn hiển thị)
        self.root.protocol("WM_DELETE_WINDOW", self.root.withdraw)

        self.title_label = tk.Label(self.root, text="...", font=("Segoe UI", 16, "bold"))
        self.title_label.pack(pady=(20, 8))
        self.detail_label = tk.Label(self.root, text="", font=("Segoe UI", 10), justify="left")
        self.detail_label.pack()

        menu = pystray.Menu(
            pystray.MenuItem("Mở", self.on_open, default=True),
            pystray.MenuItem("Thử lệnh lạ (test lỗi)", self.on_test_unknown),
            pystray.MenuItem("Thoát", self.on_quit),
        )
        self.icon = pystray.Icon("openguard", make_icon_image(), "OpenGuard Kids", menu)

    # ---- menu callbacks (chạy ở thread của pystray -> đẩy sang thread Tk)
    def on_open(self, icon=None, item=None) -> None:
        self.root.after(0, self._show)

    def on_test_unknown(self, icon=None, item=None) -> None:
        def worker():
            print("[test] gửi lệnh 'ping_test' ->", send_command("ping_test"))
        threading.Thread(target=worker, daemon=True).start()

    def on_quit(self, icon=None, item=None) -> None:
        self.poller.stop()
        self.icon.stop()
        self.root.after(0, self.root.destroy)

    def _show(self) -> None:
        self.root.deiconify()
        self.root.lift()

    # ---- thông báo khi khởi động (NT1)
    def _setup(self, icon) -> None:
        icon.visible = True
        try:
            icon.notify(
                "Ứng dụng đang hỗ trợ bạn quản lý thời gian dùng máy.",
                "OpenGuard Kids đang chạy",
            )
        except Exception:
            pass  # một số máy tắt thông báo, bỏ qua

    # ---- cập nhật giao diện từ kết quả mới nhất của luồng nền
    def refresh(self) -> None:
        response, err = self.poller.latest()

        if err is not None:                       # lỗi kết nối / timeout
            self.title_label.config(text="Chưa kết nối", fg="#b22222")
            self.detail_label.config(text=CONNECT_ERRORS.get(err, err))
            self.icon.title = "OpenGuard Kids - mất kết nối Agent"
        elif not response.get("ok"):              # Agent trả lỗi (vd unknown_command)
            code = (response.get("error") or {}).get("code", "unknown")
            self.title_label.config(text="Agent báo lỗi", fg="#b22222")
            self.detail_label.config(text=f"Mã lỗi: {code}")
            self.icon.title = "OpenGuard Kids - Agent báo lỗi"
        else:                                     # get_status thành công
            data = response.get("data") or {}
            state = data.get("agent_state", "?")
            policy = data.get("policy_version")
            dns = data.get("dns_state", "?")
            self.title_label.config(text=f"Agent: {state}", fg="black")
            self.detail_label.config(
                text=(
                    f"Policy version: {policy if policy is not None else 'chưa có'}\n"
                    f"DNS proxy: {dns}"
                )
            )
            self.icon.title = f"OpenGuard Kids - Agent {state}"

        self.root.after(UI_REFRESH_MS, self.refresh)

    def run(self) -> None:
        self.poller.start()
        self.icon.run_detached(setup=self._setup)   # icon chạy thread riêng
        self.refresh()
        self.root.mainloop()                        # Tk chạy ở thread chính


if __name__ == "__main__":
    TrayApp().run()
