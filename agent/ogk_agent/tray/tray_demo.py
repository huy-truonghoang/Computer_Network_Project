"""
tray_demo.py - Tray UI mẫu cho OpenGuard Kids (phần của Nam Bảo), theo IPC v1.

- NT1: icon khay hệ thống luôn hiển thị + thông báo khi khởi động
- Một luồng nền hỏi Agent mỗi 2 giây: {"type": "get_status"}
- Cửa sổ tkinter hiển thị trạng thái; lỗi kết nối / timeout 3 giây được báo rõ

Cài thư viện:  pip install pywin32 pystray pillow
Chạy từ gốc repo: python -m agent.ogk_agent.tray.tray_demo
"""
import logging
import threading
import tkinter as tk

from agent.ogk_agent.service.workstation import (
    configure_locking, is_locking_enabled,
)
import pystray

from agent.ogk_agent.tray.activity import (
    AgentPoller, CONNECT_ERRORS, make_icon_image, send_command,
)
from agent.ogk_agent.tray.tray_ui import block_event_text

UI_REFRESH_MS = 500    # chu kỳ cập nhật giao diện


# ---------------------------------------------------------------- App
class TrayApp:
    def __init__(self) -> None:
        self._icon_ready = threading.Event()
        self._icon_failed = threading.Event()
        self.poller = AgentPoller(self._icon_ready)
        self.last_warning_id:str|None= None
        self.root = tk.Tk()
        self.root.title("OpenGuard Kids")
        self.root.geometry("440x380")
        self.root.resizable(False, False)
        # bấm X chỉ ẩn cửa sổ, icon vẫn còn ở khay (NT1: luôn hiển thị)
        self.root.protocol("WM_DELETE_WINDOW", self.root.withdraw)

        self.title_label = tk.Label(self.root, text="...", font=("Segoe UI", 16, "bold"))
        self.title_label.pack(pady=(20, 8))
        self.detail_label = tk.Label(self.root, text="", font=("Segoe UI", 10), justify="left", wraplength=420)
        self.detail_label.pack()
        self.warning_label=tk.Label(self.root, text="", fg="#b22222",  font=("Segoe UI", 10, "bold"),)
        self.warning_label.pack(pady=(10,0))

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
        self._icon_ready.clear()
        self.poller.stop()
        self.icon.stop()
        self.root.after(0, self.root.destroy)

    def _show(self) -> None:
        self.root.deiconify()
        self.root.lift()

    # ---- thông báo khi khởi động (NT1)
    def _setup(self, icon) -> None:
        self._icon_ready.clear()
        try:
            icon.visible = True
            if not icon.visible:
                raise RuntimeError("Tray icon did not become visible")
        except Exception:
            logging.exception("Could not show Tray icon; stopping Tray")
            self._icon_failed.set()
            self.poller.stop()
            return

        # Chỉ phát tín hiệu sau khi thư viện đã bật icon thành công.
        self._icon_ready.set()
        try:
            icon.notify(
                "Ứng dụng đang hỗ trợ bạn quản lý thời gian dùng máy.",
                "OpenGuard Kids đang chạy",
            )
        except Exception:
            # Thông báo có thể bị Windows tắt; icon vẫn đang hiển thị.
            logging.warning("Could not display startup notification", exc_info=True)
    def show_warning(self, warning: dict[str, object], remaining:float, )->None:
        warning_id=warning.get("id")
        minutes=warning.get("minutes")
        # ID là chuỗi; số phút Agent gửi là số nguyên (10, 5 hoặc 1).
        if not isinstance(warning_id, str) or not isinstance(minutes, int):
            return
        #cảnh báo này đã dược xử lý ở lần request trước
        if warning_id == self.last_warning_id:
            return
        self.last_warning_id=warning_id
        #không phát thông báo sắp hết giờ khi quota đã hết
        if remaining <=0:
            return
        self.warning_label.config(text=f"Đã cảnh báo mốc {minutes} phút.")
        try:
           # Dùng thời gian hiện tại vì Tray có thể nhận cảnh báo hơi muộn.
           self.icon.notify(
                f"Còn khoảng {remaining:.0f} giây. Hãy lưu công việc của bạn.",
                "OpenGuard Kids — sắp hết thời gian",
           )
        except Exception as exc:
             # Giữ giao diện tiếp tục chạy nếu không gửi được thông báo.
            print(f"[Tray] Không hiển thị được thông báo: {exc}")
    # ---- cập nhật giao diện từ kết quả mới nhất của luồng nền
    def refresh(self) -> None:
        # Xử lý đóng cửa sổ ở luồng Tk khi callback tạo icon thất bại.
        if self._icon_failed.is_set():
            self.on_quit()
            return
        response, err = self.poller.latest()

        # Có thể chưa nhận được phản hồi; phải kiểm tra trước khi gọi .get().
        if err is not None or response is None:
            code = err or "bad_response"
            self.title_label.config(text="Chưa kết nối", fg="#b22222")
            self.detail_label.config(text=CONNECT_ERRORS.get(code, code))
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
            used= data.get("used_seconds", 0.0)
            remaining=data.get("remaining_seconds", 0.0)
            self.title_label.config(text=f"Agent: {state}", fg="black")
            # Tray đọc trạng thái đã được Agent tính và gửi qua IPC.
            time_state = data.get("time_state", "active")
            grace_remaining = data.get("grace_remaining_seconds", 0.0)
            blocked_reason = data.get("blocked_reason")
            is_idle =data.get("is_idle", False )
            is_locked=data.get("is_locked", False)
            if time_state == "grace":
                time_text = f"Cho thêm: {grace_remaining:.1f} giây"
            elif time_state == "blocked":
                # Cùng trạng thái cần khóa nhưng có thể khác nguyên nhân.
                if blocked_reason == "outside_schedule":
                    time_text = "Ngoài lịch cho phép — cần khóa phiên"
                elif blocked_reason == "emergency_lock":
                    time_text = "Khóa khẩn theo lệnh phụ huynh"
                else:
                    time_text = "Hết ân hạn — cần khóa phiên"
            elif is_locked:
                time_text= "Đang tạm dừng tính giờ - phiên đang khóa"
            elif is_idle:
                time_text = "Tạm dừng tính giờ - Không có hoạt động trên màn hình"
            else:
                time_text = "Đang dùng quota"
            if not is_locking_enabled():
                time_text += "\nChế độ thử — không khóa màn hình"
            event_text = block_event_text(data)
            if event_text:
                time_text += "\n" + event_text
            self.detail_label.config(
                text=(
                    f"Policy version: {policy if policy is not None else 'chưa có'}\n"
                    f"DNS proxy: {dns}\n"
                    f"Đã dùng: {used:.1f} giây\n"
                    f"Còn lại: {remaining:.1f} giây\n"
                    f"{time_text}"
                )
            )
            self.icon.title = f"OpenGuard Kids - Agent {state}"
            warning = data.get("warning") or{}
            self.show_warning(warning, remaining)

        self.root.after(UI_REFRESH_MS, self.refresh)

    def run(self) -> None:
        try:
            self.poller.start()
            self.icon.run_detached(setup=self._setup)
            self.refresh()
            self.root.mainloop()
        finally:
            # Kể cả lỗi khởi động, không tiếp tục gửi báo cáo sau khi đóng UI.
            self._icon_ready.clear()
            self.poller.stop()
            self.icon.stop()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="OpenGuard Tray prototype")
    parser.add_argument("--allow-workstation-lock", action="store_true",
                        help="Enable REAL desktop locking; default is simulation")
    options = parser.parse_args()
    configure_locking(options.allow_workstation_lock)
    TrayApp().run()
