from __future__ import annotations

import json
<<<<<<< HEAD
import logging
import threading
=======
>>>>>>> 1fecd98d67076a8dcb947e6e6cd103e48b614ecb
import tkinter as tk
from tkinter import messagebox, ttk
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

<<<<<<< HEAD
import pystray

from agent.ogk_agent.tray.activity import AgentPoller, make_icon_image

=======
>>>>>>> 1fecd98d67076a8dcb947e6e6cd103e48b614ecb
SERVER_URL = "http://127.0.0.1:8001"


def fetch_state() -> dict:
    with urlopen(f"{SERVER_URL}/api/state", timeout=3) as resp:
        return json.loads(resp.read().decode("utf-8"))


def sync_agent_presence(
    child_name: str,
    device_name: str,
    device_id: str,
    used_min: int,
    daily_quota_min: int,
    last_block_reason: str = "",
) -> dict:
    body = json.dumps(
        {
            "child_name": child_name,
            "device_name": device_name,
            "device_id": device_id,
            "used_min": used_min,
            "daily_quota_min": daily_quota_min,
            "last_block_reason": last_block_reason or None,
            "last_block_set_by": "Phụ huynh thiết lập" if last_block_reason else None,
            "last_block_subject": "quota_daily" if last_block_reason else None,
        }
    ).encode("utf-8")
    req = Request(
        f"{SERVER_URL}/api/agent/sync",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(req, timeout=3) as resp:
        return json.loads(resp.read().decode("utf-8"))


def send_request(kind: str, minutes: int, subject: str, note: str) -> None:
    payload = urlencode(
        {
            "kind": kind,
            "minutes": minutes,
            "subject": subject,
            "note": note,
            "source_view": "child",
        }
    ).encode("utf-8")
    req = Request(
        f"{SERVER_URL}/child/requests",
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urlopen(req, timeout=3):
        pass


<<<<<<< HEAD
def block_event_text(data: dict) -> str:
    event = data.get("last_block")
    if not isinstance(event, dict):
        candidates = [
            value.get("last_event") for key in ("dns_control", "app_control")
            if isinstance((value := data.get(key)), dict)
        ]
        events = [item for item in candidates if isinstance(item, dict)]
        event = max(events, key=lambda item: float(item.get("observed_at", 0)), default=None)
    if not isinstance(event, dict):
        return ""
    reason = event.get("reason") or event.get("blocked_reason", "")
    actor = event.get("set_by") or "Chưa có thông tin người đặt luật"
    outcome = event.get("outcome")
    result = f"Gần nhất: {reason}\nLuật: {event.get('rule_id') or '-'} · Người đặt: {actor}"
    if outcome:
        result += f" · Kết quả: {outcome}"
    return result


def agent_status_text(data: dict) -> tuple[str, str]:
    remaining = data["remaining_seconds"]
    quota = data["quota_seconds"]
    used = data["used_seconds"]
    version = data["policy_version"]
    source = " · demo" if data.get("policy_source") == "demo" else ""
    status = f"Còn {remaining:.0f}/{quota} giây · Đã dùng {used:.0f} giây · Luật v{version}{source}"
    if data["time_state"] == "blocked":
        reason = data.get("blocked_reason")
        detail = {"outside_schedule": "Ngoài lịch cho phép", "emergency_lock": "Khóa khẩn theo lệnh phụ huynh"}.get(reason, "Đã hết hạn mức")
    elif data["time_state"] == "grace":
        detail = f"Ân hạn còn {data['grace_remaining_seconds']:.0f} giây"
    elif data.get("is_locked"):
        detail = "Phiên Windows đang khóa"
    elif data.get("is_idle"):
        detail = "Tạm dừng đếm do không hoạt động"
    else:
        detail = "Đang theo dõi thời gian sử dụng"
    warning = data.get("warning") or {}
    if not isinstance(warning, dict):
        raise ValueError("Invalid Agent warning")
    if warning.get("minutes") in (10, 5, 1) and remaining > 0:
        detail += f" · Cảnh báo mốc {warning['minutes']} phút"
    event_text = block_event_text(data)
    if event_text:
        detail += "\n" + event_text
    return status, detail


=======
>>>>>>> 1fecd98d67076a8dcb947e6e6cd103e48b614ecb
class TrayCompanionApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Người Bạn Đồng Hành — Tray UI")
        self.root.geometry("450x620")

<<<<<<< HEAD
        self.status_var = tk.StringVar(value="Đang kết nối Agent…")
        self.block_var = tk.StringVar(value="")
        self.dashboard_var = tk.StringVar(value="")
        self.feedback_var = tk.StringVar(value="")
        self.icon_ready = threading.Event()
        self.icon_failed = threading.Event()
        self.show_window = threading.Event()
        self.quit_requested = threading.Event()
        self.poller = AgentPoller(self.icon_ready)
        self.last_warning = None
        menu = pystray.Menu(
            pystray.MenuItem("Mở", lambda icon, item: self.show_window.set(), default=True),
            pystray.MenuItem("Thoát", lambda icon, item: self.quit_requested.set()),
        )
        self.icon = pystray.Icon("openguard", make_icon_image(), "OpenGuard Kids", menu)
        root.protocol("WM_DELETE_WINDOW", root.withdraw)
=======
        self.status_var = tk.StringVar(value="Đang kết nối tới máy chủ cục bộ...")
        self.block_var = tk.StringVar(value="Chưa có thông báo chặn nào.")
        self.feedback_var = tk.StringVar(value="")
>>>>>>> 1fecd98d67076a8dcb947e6e6cd103e48b614ecb

        header = tk.Frame(root, bg="#2f7d73", padx=12, pady=10)
        header.pack(fill="x")
        tk.Label(
            header,
            text="🛡️ Người Bạn Đồng Hành — Đang chạy công khai (NT1)",
            bg="#2f7d73",
            fg="white",
            font=("Arial", 10, "bold"),
        ).pack(anchor="w")
        tk.Label(
            header,
            textvariable=self.status_var,
            bg="#2f7d73",
            fg="#e6f4f1",
            font=("Arial", 9),
        ).pack(anchor="w", pady=(2, 0))

        notebook = ttk.Notebook(root)
        notebook.pack(fill="both", expand=True, padx=10, pady=8)

        self.tab_action = ttk.Frame(notebook, padding=10)
        self.tab_today = ttk.Frame(notebook, padding=10)
        self.tab_connect = ttk.Frame(notebook, padding=10)
        self.tab_about = ttk.Frame(notebook, padding=10)

        notebook.add(self.tab_action, text="Lý do chặn & Xin giờ")
        notebook.add(self.tab_today, text="Hôm nay & Nhật ký")
<<<<<<< HEAD
        notebook.add(self.tab_connect, text="Kết nối Dashboard demo")
=======
        notebook.add(self.tab_connect, text="Kết nối thiết bị")
>>>>>>> 1fecd98d67076a8dcb947e6e6cd103e48b614ecb
        notebook.add(self.tab_about, text="Ghi nhận gì?")

        self._build_action_tab()
        self._build_today_tab()
        self._build_connect_tab()
        self._build_about_tab()

<<<<<<< HEAD
    def _show_icon(self, icon) -> None:
        try:
            icon.visible = True
            if not icon.visible:
                raise RuntimeError("Tray icon did not become visible")
        except Exception:
            self.icon_failed.set()
            logging.exception("Could not show Tray icon")
            return
        self.icon_ready.set()

    def run(self) -> None:
        try:
            self.icon.run_detached(setup=self._show_icon)
            self.poller.start()
            self.root.after(0, self.refresh_state)
            self.refresh_agent()
            self.root.mainloop()
        finally:
            self.icon_ready.clear()
            self.poller.stop()
            self.icon.stop()

    def refresh_agent(self) -> None:
        if self.quit_requested.is_set() or self.icon_failed.is_set():
            self.root.destroy()
            return
        if self.show_window.is_set():
            self.show_window.clear()
            self.root.deiconify()
            self.root.lift()
        response, error = self.poller.latest()
        data = response.get("data") if isinstance(response, dict) and response.get("ok") is True else None
        try:
            if error or not isinstance(data, dict):
                raise ValueError("Agent response unavailable")
            status, detail = agent_status_text(data)
        except (KeyError, TypeError, ValueError):
            self.status_var.set("Chưa kết nối được Agent")
            self.block_var.set("")
        else:
            self.status_var.set(status)
            self.block_var.set(detail)
            warning = data.get("warning") or {}
            warning_id = warning.get("id")
            if isinstance(warning_id, str) and warning_id != self.last_warning and data["remaining_seconds"] > 0:
                self.last_warning = warning_id
                try:
                    self.icon.notify(detail, "OpenGuard Kids · Sắp hết thời gian")
                except Exception:
                    logging.warning("Could not display quota warning")
        self.root.after(500, self.refresh_agent)
=======
        self.refresh_state()
>>>>>>> 1fecd98d67076a8dcb947e6e6cd103e48b614ecb

    def _build_action_tab(self) -> None:
        ttk.Label(self.tab_action, text="Giải thích lý do chặn gần nhất (NT4):", font=("Arial", 9, "bold")).pack(anchor="w")
        ttk.Label(
            self.tab_action,
            textvariable=self.block_var,
            wraplength=400,
            background="#fef7e6",
            padding=8,
        ).pack(fill="x", pady=(4, 10))

        ttk.Label(self.tab_action, text="Gửi yêu cầu tới Ba/Mẹ (NT3):", font=("Arial", 9, "bold")).pack(anchor="w")

        ttk.Label(self.tab_action, text="Loại yêu cầu:").pack(anchor="w", pady=(6, 0))
        self.kind_combo = ttk.Combobox(
            self.tab_action,
            values=["time_extension", "false_positive"],
            state="readonly",
        )
        self.kind_combo.set("time_extension")
        self.kind_combo.pack(fill="x")

        ttk.Label(self.tab_action, text="Số phút xin thêm (15 / 30 / 45):").pack(anchor="w", pady=(6, 0))
        self.min_combo = ttk.Combobox(self.tab_action, values=["15", "30", "45"], state="readonly")
        self.min_combo.set("15")
        self.min_combo.pack(fill="x")

        ttk.Label(self.tab_action, text="Tên miền / mục liên quan:").pack(anchor="w", pady=(6, 0))
        self.subject_entry = ttk.Entry(self.tab_action)
        self.subject_entry.insert(0, "quota_daily")
        self.subject_entry.pack(fill="x")

        ttk.Label(self.tab_action, text="Lời nhắn gửi Ba/Mẹ:").pack(anchor="w", pady=(6, 0))
        self.note_entry = ttk.Entry(self.tab_action)
        self.note_entry.pack(fill="x")

        btns = ttk.Frame(self.tab_action)
        btns.pack(fill="x", pady=10)
        ttk.Button(btns, text="Gửi yêu cầu", command=self.on_submit).pack(side="left", expand=True, fill="x", padx=(0, 4))
        ttk.Button(btns, text="Làm mới", command=self.refresh_state).pack(side="left", expand=True, fill="x", padx=(4, 0))

        ttk.Label(self.tab_action, textvariable=self.feedback_var, wraplength=400, font=("Arial", 9)).pack(anchor="w")

    def _build_today_tab(self) -> None:
<<<<<<< HEAD
        ttk.Label(self.tab_today, textvariable=self.dashboard_var, wraplength=400).pack(anchor="w")
=======
>>>>>>> 1fecd98d67076a8dcb947e6e6cd103e48b614ecb
        ttk.Label(self.tab_today, text="Yêu cầu & phản hồi của Ba/Mẹ:", font=("Arial", 9, "bold")).pack(anchor="w")
        self.req_list = tk.Listbox(self.tab_today, height=9)
        self.req_list.pack(fill="x", pady=(4, 10))

        ttk.Label(self.tab_today, text="Nhật ký thay đổi luật (NT5):", font=("Arial", 9, "bold")).pack(anchor="w")
        self.audit_list = tk.Listbox(self.tab_today, height=9)
        self.audit_list.pack(fill="x", pady=(4, 0))

    def _build_connect_tab(self) -> None:
        ttk.Label(self.tab_connect, text="Đồng bộ thông tin từ máy trẻ lên Dashboard:", font=("Arial", 9, "bold")).pack(anchor="w")

        ttk.Label(self.tab_connect, text="Tên trẻ:").pack(anchor="w", pady=(6, 0))
        self.child_entry = ttk.Entry(self.tab_connect)
        self.child_entry.pack(fill="x")

        ttk.Label(self.tab_connect, text="Tên máy tính:").pack(anchor="w", pady=(6, 0))
        self.dev_name_entry = ttk.Entry(self.tab_connect)
        self.dev_name_entry.pack(fill="x")

        ttk.Label(self.tab_connect, text="Mã thiết bị (device_id):").pack(anchor="w", pady=(6, 0))
        self.dev_id_entry = ttk.Entry(self.tab_connect)
        self.dev_id_entry.insert(0, "dev-win11-01")
        self.dev_id_entry.pack(fill="x")

        ttk.Label(self.tab_connect, text="Số phút đã dùng hôm nay:").pack(anchor="w", pady=(6, 0))
        self.used_entry = ttk.Entry(self.tab_connect)
        self.used_entry.insert(0, "45")
        self.used_entry.pack(fill="x")

        ttk.Label(self.tab_connect, text="Hạn mức ngày (phút):").pack(anchor="w", pady=(6, 0))
        self.quota_entry = ttk.Entry(self.tab_connect)
        self.quota_entry.insert(0, "90")
        self.quota_entry.pack(fill="x")

        ttk.Button(self.tab_connect, text="Kết nối & Đồng bộ lên Dashboard", command=self.on_sync).pack(fill="x", pady=12)

    def _build_about_tab(self) -> None:
        text = (
            "ỨNG DỤNG NÀY GHI NHẬN GÌ VỀ EM?\n\n"
            "1. Chỉ ghi nhận: tên ứng dụng, tên miền cấp hai, số phút sử dụng và thời điểm.\n"
            "2. Không bao giờ ghi nhận: địa chỉ trang đầy đủ (URL), chữ em gõ trên bàn phím, "
            "nội dung tin nhắn hay ảnh chụp màn hình.\n"
            "3. Luôn được phép mở (NT6): cổng thông tin trường học, Tổng đài 111 và dịch vụ cứu hộ khẩn cấp."
        )
        msg = tk.Message(self.tab_about, text=text, width=390, font=("Arial", 10))
        msg.pack(anchor="w")

    def on_sync(self) -> None:
        try:
            sync_agent_presence(
                child_name=self.child_entry.get().strip(),
                device_name=self.dev_name_entry.get().strip(),
                device_id=self.dev_id_entry.get().strip() or "dev-win11-01",
                used_min=int(self.used_entry.get() or "0"),
                daily_quota_min=int(self.quota_entry.get() or "90"),
            )
            self.feedback_var.set("Đã đồng bộ trạng thái thiết bị lên Dashboard.")
            self.refresh_state()
        except Exception as exc:
            messagebox.showerror("Lỗi đồng bộ", f"Không đồng bộ được: {exc}")

    def on_submit(self) -> None:
        kind = self.kind_combo.get()
        minutes = int(self.min_combo.get() or "15")
        subject = self.subject_entry.get().strip() or "quota_daily"
        note = self.note_entry.get().strip()
        try:
            send_request(kind, minutes, subject, note)
            self.feedback_var.set("Đã gửi yêu cầu tới Ba/Mẹ.")
            self.refresh_state()
        except Exception as exc:
            messagebox.showerror("Lỗi gửi yêu cầu", f"Không gửi được yêu cầu: {exc}")

    def refresh_state(self) -> None:
        try:
            data = fetch_state()
<<<<<<< HEAD
        except (URLError, OSError, ValueError):
            self.dashboard_var.set("Dashboard demo chưa kết nối (cổng 8001)")
            return

        dashboard_status = "Dashboard demo · Yêu cầu và nhật ký"
        lb = data.get("last_block")
        if lb:
            dashboard_status += (
                f"\nLý do chặn: {lb.get('reason', 'Chưa có')}\n"
                f"Ai đặt luật: {lb.get('set_by', 'Phụ huynh')}\n"
                f"Mục: {lb.get('subject', '-')}"
            )
        self.dashboard_var.set(dashboard_status)
=======
        except URLError:
            self.status_var.set("Chưa kết nối được tới máy chủ cục bộ (cổng 8001)")
            return

        total_quota = data.get("daily_quota_min", 0) + data.get("bonus_min", 0)
        rem = data.get("remaining_min", 0)
        ver = data.get("policy_version", 1)

        if total_quota == 0 and not data.get("connected"):
            self.status_var.set(f"Chờ kết nối dữ liệu từ Agent  |  Luật v{ver}")
        else:
            self.status_var.set(f"Còn lại hôm nay: {rem} phút  |  Luật v{ver}")

        lb = data.get("last_block")
        if lb:
            self.block_var.set(
                f"Lý do: {lb.get('reason', 'Chưa có')}\n"
                f"Ai đặt luật: {lb.get('set_by', 'Phụ huynh')}\n"
                f"Mục: {lb.get('subject', '-')}"
            )
        else:
            self.block_var.set("Chưa có thông báo chặn hoặc hết giờ nào.")
>>>>>>> 1fecd98d67076a8dcb947e6e6cd103e48b614ecb

        self.req_list.delete(0, tk.END)
        for r in data.get("requests", []):
            label = f"+{r['minutes']}p" if r["kind"] == "time_extension" else "Chặn nhầm"
            reply = f" -> {r['parent_reply']}" if r.get("parent_reply") else ""
            self.req_list.insert(tk.END, f"[{r['status']}] {label} ({r['subject']}){reply}")

        self.audit_list.delete(0, tk.END)
        for log in data.get("audit_log", []):
            self.audit_list.insert(
                tk.END, f"v{log['policy_version']}: {log['action']} ({log['old_val']} -> {log['new_val']})"
            )


if __name__ == "__main__":
<<<<<<< HEAD
    TrayCompanionApp(tk.Tk()).run()
=======
    root = tk.Tk()
    TrayCompanionApp(root)
    root.mainloop()
>>>>>>> 1fecd98d67076a8dcb947e6e6cd103e48b614ecb
