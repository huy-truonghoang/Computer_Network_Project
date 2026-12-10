from __future__ import annotations
from w4_report_sync import T12ReportWindow
import json
import logging
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pystray
from PIL import Image, ImageDraw

SERVER_URL = "http://127.0.0.1:8001"

BG_MAIN = "#F6F9F7"
CARD_BG = "#FFFFFF"
BORDER_COLOR = "#E3EBE6"
TEXT_PRIMARY = "#1E293B"
TEXT_MUTED = "#64748B"

GREEN_SOFT = "#E7F4EC"
GREEN_DARK = "#1E7A46"
BLUE_SOFT = "#E8F0FE"
BLUE_TEXT = "#1D4ED8"
PURPLE_SOFT = "#F3E8FF"
PURPLE_TEXT = "#6D28D9"
AMBER_SOFT = "#FEF5E7"
AMBER_TEXT = "#B45309"
ROSE_SOFT = "#FDF2F2"
ROSE_TEXT = "#B91C1C"


def make_bear_tray_icon() -> Image.Image:
    img = Image.new("RGBA", (64, 64), (231, 244, 236, 255))
    draw = ImageDraw.Draw(img)
    draw.ellipse((12, 10, 26, 24), fill=(154, 91, 67, 255))
    draw.ellipse((38, 10, 52, 24), fill=(154, 91, 67, 255))
    draw.ellipse((14, 15, 50, 50), fill=(168, 102, 75, 255))
    draw.ellipse((23, 29, 41, 43), fill=(247, 224, 206, 255))
    draw.ellipse((22, 25, 27, 30), fill=(30, 41, 59, 255))
    draw.ellipse((37, 25, 42, 30), fill=(30, 41, 59, 255))
    draw.ellipse((29, 31, 35, 36), fill=(30, 41, 59, 255))
    return img


def fetch_state() -> dict:
    with urlopen(f"{SERVER_URL}/api/state", timeout=2) as resp:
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


class RequestDialog(tk.Toplevel):
    def __init__(self, parent: tk.Misc, default_kind: str = "time_extension", default_subject: str = "", on_done=None) -> None:
        super().__init__(parent)
        self.on_done = on_done
        self.title("Xin thêm thời gian" if default_kind == "time_extension" else "Báo chặn nhầm")
        self.geometry("380x310")
        self.configure(bg=CARD_BG)
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        pad = {"padx": 16, "pady": (10, 0)}

        tk.Label(self, text="Loại yêu cầu", bg=CARD_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 9, "bold")).pack(anchor="w", **pad)
        self.kind_var = tk.StringVar(value=default_kind)
        ttk.Combobox(
            self,
            textvariable=self.kind_var,
            values=["time_extension", "false_positive"],
            state="readonly",
        ).pack(fill="x", padx=16, pady=(4, 0))

        tk.Label(self, text="Số phút muốn xin thêm", bg=CARD_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 9, "bold")).pack(anchor="w", **pad)
        self.minutes_var = tk.StringVar(value="15")
        ttk.Combobox(
            self,
            textvariable=self.minutes_var,
            values=["15", "30", "45"],
            state="readonly",
        ).pack(fill="x", padx=16, pady=(4, 0))

        tk.Label(self, text="Tên miền / ứng dụng liên quan", bg=CARD_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 9, "bold")).pack(anchor="w", **pad)
        self.subject_entry = ttk.Entry(self)
        initial_subj = default_subject or ("quota_daily" if default_kind == "time_extension" else "")
        if initial_subj:
            self.subject_entry.insert(0, initial_subj)
        self.subject_entry.pack(fill="x", padx=16, pady=(4, 0))

        tk.Label(self, text="Lời nhắn cho Ba/Mẹ", bg=CARD_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 9, "bold")).pack(anchor="w", **pad)
        self.note_entry = ttk.Entry(self)
        self.note_entry.pack(fill="x", padx=16, pady=(4, 0))

        btn_row = tk.Frame(self, bg=CARD_BG)
        btn_row.pack(fill="x", padx=16, pady=16)

        ttk.Button(btn_row, text="Hủy", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(btn_row, text="Gửi yêu cầu", command=self._submit).pack(side="right")

    def _submit(self) -> None:
        kind = self.kind_var.get().strip() or "time_extension"
        minutes = int(self.minutes_var.get() or "15")
        subject = self.subject_entry.get().strip() or "quota_daily"
        note = self.note_entry.get().strip()
        try:
            send_request(kind, minutes, subject, note)
        except Exception as exc:
            messagebox.showerror("Chưa gửi được", f"Không gửi được yêu cầu tới Ba/Mẹ:\n{exc}", parent=self)
            return
        if callable(self.on_done):
            self.on_done()
        self.destroy()


class OpenGuardTrayUI:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("OpenGuard Kids")
        self.root.geometry("430x740")
        self.root.minsize(400, 660)
        self.root.configure(bg=BG_MAIN)
        self.root.protocol("WM_DELETE_WINDOW", self.root.withdraw)

        self.icon_failed = threading.Event()
        self.show_window = threading.Event()
        self.quit_requested = threading.Event()

        self.current_state: dict = {}
        self.last_blocked_subject: str = ""

        menu = pystray.Menu(
            pystray.MenuItem("Mở", lambda icon, item: self.show_window.set(), default=True),
            pystray.MenuItem("Thoát", lambda icon, item: self.quit_requested.set()),
        )
        self.tray_icon = pystray.Icon("openguard", make_bear_tray_icon(), "OpenGuard Kids", menu)

        self.agent_status_var = tk.StringVar(value="Đang hoạt động")
        self.quota_title_var = tk.StringVar(value="Thời gian hôm nay")
        self.quota_main_var = tk.StringVar(value="Chưa cấp phút")
        self.quota_sub_var = tk.StringVar(value="Cần xin phép Ba/Mẹ để sử dụng")
        self.schedule_var = tk.StringVar(value="19:00 – 20:00")
        self.block_icon_var = tk.StringVar(value="✓")
        self.block_title_var = tk.StringVar(value="Chưa có hạn chế nào")
        self.block_reason_var = tk.StringVar(value="Ba/Mẹ chưa thiết lập chặn trang web hoặc ứng dụng nào.")
        self.sync_footer_var = tk.StringVar(value="Đã kết nối · Quy định đã đồng bộ")

        self._build_top_header()
        self.content_host = tk.Frame(self.root, bg=BG_MAIN)
        self.content_host.pack(fill="both", expand=True, padx=16, pady=(6, 8))

        self.page_today = tk.Frame(self.content_host, bg=BG_MAIN)
        self.page_requests = tk.Frame(self.content_host, bg=BG_MAIN)
        self.page_more = tk.Frame(self.content_host, bg=BG_MAIN)

        self._build_today_page()
        self._build_requests_page()
        self._build_more_page()
        self._build_bottom_nav()

        self.switch_tab("today")

    def _build_top_header(self) -> None:
        header = tk.Frame(self.root, bg=CARD_BG, padx=16, pady=12)
        header.pack(fill="x")

        badge = tk.Frame(header, bg=GREEN_SOFT, width=42, height=42)
        badge.pack(side="left")
        badge.pack_propagate(False)
        tk.Label(badge, text="🐻", bg=GREEN_SOFT, font=("Segoe UI Emoji", 18)).place(relx=0.5, rely=0.5, anchor="center")

        title_col = tk.Frame(header, bg=CARD_BG)
        title_col.pack(side="left", padx=(10, 0))
        tk.Label(
            title_col,
            text="OpenGuard Kids",
            bg=CARD_BG,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 13, "bold"),
        ).pack(anchor="w")

        status_row = tk.Frame(title_col, bg=CARD_BG)
        status_row.pack(anchor="w", pady=(1, 0))
        tk.Label(status_row, text="●", bg=CARD_BG, fg=GREEN_DARK, font=("Segoe UI", 8)).pack(side="left", padx=(0, 4))
        tk.Label(
            status_row,
            textvariable=self.agent_status_var,
            bg=CARD_BG,
            fg=GREEN_DARK,
            font=("Segoe UI", 9),
        ).pack(side="left")

        close_btn = tk.Label(
            header,
            text="✕",
            bg=CARD_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 12),
            cursor="hand2",
            padx=6,
        )
        close_btn.pack(side="right")
        close_btn.bind("<Button-1>", lambda e: self.root.withdraw())

        tk.Frame(self.root, bg=BORDER_COLOR, height=1).pack(fill="x")

    def _build_today_page(self) -> None:
        tk.Label(
            self.page_today,
            text="Chào bạn nhỏ! 👋",
            bg=BG_MAIN,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 15, "bold"),
        ).pack(anchor="w", pady=(6, 12))

        quota_card = tk.Frame(
            self.page_today,
            bg=GREEN_SOFT,
            padx=16,
            pady=18,
            highlightbackground="#C9E6D4",
            highlightthickness=1,
        )
        quota_card.pack(fill="x", pady=(0, 14))

        tk.Label(
            quota_card,
            textvariable=self.quota_title_var,
            bg=GREEN_SOFT,
            fg=TEXT_MUTED,
            font=("Segoe UI", 10),
        ).pack()

        tk.Label(
            quota_card,
            textvariable=self.quota_main_var,
            bg=GREEN_SOFT,
            fg=GREEN_DARK,
            font=("Segoe UI", 22, "bold"),
        ).pack(pady=(6, 10))

        bar_bg = tk.Frame(quota_card, bg="#D4E8DC", height=8)
        bar_bg.pack(fill="x", padx=8, pady=(0, 10))
        self.progress_fill = tk.Frame(bar_bg, bg=GREEN_DARK, height=8, width=0)
        self.progress_fill.place(x=0, y=0, height=8)

        tk.Label(
            quota_card,
            textvariable=self.quota_sub_var,
            bg=GREEN_SOFT,
            fg=TEXT_MUTED,
            font=("Segoe UI", 10),
        ).pack()

        sched_card = tk.Frame(
            self.page_today,
            bg=CARD_BG,
            padx=14,
            pady=12,
            highlightbackground=BORDER_COLOR,
            highlightthickness=1,
            cursor="hand2",
        )
        sched_card.pack(fill="x", pady=(0, 14))
        sched_card.bind("<Button-1>", lambda e: self.switch_tab("more"))

        tk.Label(sched_card, text="🗓", bg=CARD_BG, fg=GREEN_DARK, font=("Segoe UI Emoji", 15)).pack(side="left", padx=(0, 10))
        sched_text = tk.Frame(sched_card, bg=CARD_BG)
        sched_text.pack(side="left")
        tk.Label(sched_text, text="Khung giờ được sử dụng", bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 9)).pack(anchor="w")
        tk.Label(
            sched_text,
            textvariable=self.schedule_var,
            bg=CARD_BG,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 12, "bold"),
        ).pack(anchor="w")
        tk.Label(sched_card, text="›", bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 16)).pack(side="right")

        ask_btn = tk.Frame(
            self.page_today,
            bg=BLUE_SOFT,
            pady=13,
            highlightbackground="#C7DCFC",
            highlightthickness=1,
            cursor="hand2",
        )
        ask_btn.pack(fill="x", pady=(0, 16))
        ask_label = tk.Label(
            ask_btn,
            text="🕒  Xin thêm thời gian",
            bg=BLUE_SOFT,
            fg=BLUE_TEXT,
            font=("Segoe UI", 11, "bold"),
        )
        ask_label.pack()
        for w in (ask_btn, ask_label):
            w.bind("<Button-1>", lambda e: self.open_request_dialog("time_extension"))

        # Thẻ thông báo quy định từ Ba/Mẹ (mặc định không cấm gì; chỉ chuyển vàng khi Ba/Mẹ thiết lập chặn)
        self.block_card = tk.Frame(
            self.page_today,
            bg=CARD_BG,
            padx=16,
            pady=14,
            highlightbackground=BORDER_COLOR,
            highlightthickness=1,
        )
        self.block_card.pack(fill="x")

        self.block_top_line = tk.Frame(self.block_card, bg=CARD_BG)
        self.block_top_line.pack(fill="x")
        self.block_icon_lbl = tk.Label(
            self.block_top_line,
            textvariable=self.block_icon_var,
            bg=CARD_BG,
            fg=GREEN_DARK,
            font=("Segoe UI", 10, "bold"),
        )
        self.block_icon_lbl.pack(side="left", padx=(0, 6))
        self.block_title_lbl = tk.Label(
            self.block_top_line,
            textvariable=self.block_title_var,
            bg=CARD_BG,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 11, "bold"),
        )
        self.block_title_lbl.pack(side="left")

        self.block_reason_lbl = tk.Label(
            self.block_card,
            textvariable=self.block_reason_var,
            bg=CARD_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 10),
            wraplength=350,
            justify="left",
        )
        self.block_reason_lbl.pack(anchor="w", pady=(4, 0))

        self.review_link = tk.Label(
            self.block_card,
            text="Nhờ xem xét lại →",
            bg=AMBER_SOFT,
            fg=AMBER_TEXT,
            font=("Segoe UI", 10, "bold"),
            cursor="hand2",
        )
        self.review_link.bind(
            "<Button-1>",
            lambda e: self.open_request_dialog("false_positive", default_subject=self.last_blocked_subject),
        )

    def _set_block_banner(self, block_info: dict | None) -> None:
        """Cập nhật thẻ quy định dựa trên dữ liệu thực từ phía Ba/Mẹ."""
        if isinstance(block_info, dict) and block_info.get("reason"):
            subject = str(block_info.get("subject") or "Nội dung")
            reason = str(block_info.get("reason"))
            actor = str(block_info.get("set_by") or "Ba/Mẹ đặt")
            self.last_blocked_subject = subject

            self.block_card.configure(bg=AMBER_SOFT, highlightbackground="#F6E2B8")
            self.block_top_line.configure(bg=AMBER_SOFT)
            self.block_icon_var.set("ⓘ")
            self.block_icon_lbl.configure(bg=AMBER_SOFT, fg=AMBER_TEXT)
            self.block_title_var.set(f"{subject} chưa được phép")
            self.block_title_lbl.configure(bg=AMBER_SOFT)
            self.block_reason_var.set(f"Lý do: {reason} · {actor}")
            self.block_reason_lbl.configure(bg=AMBER_SOFT)
            if not self.review_link.winfo_ismapped():
                self.review_link.pack(anchor="w", pady=(6, 0))
        else:
            self.last_blocked_subject = ""
            self.block_card.configure(bg=CARD_BG, highlightbackground=BORDER_COLOR)
            self.block_top_line.configure(bg=CARD_BG)
            self.block_icon_var.set("✓")
            self.block_icon_lbl.configure(bg=CARD_BG, fg=GREEN_DARK)
            self.block_title_var.set("Chưa có hạn chế nào")
            self.block_title_lbl.configure(bg=CARD_BG)
            self.block_reason_var.set("Ba/Mẹ chưa thiết lập chặn trang web hoặc ứng dụng nào.")
            self.block_reason_lbl.configure(bg=CARD_BG)
            if self.review_link.winfo_ismapped():
                self.review_link.pack_forget()

    def _build_requests_page(self) -> None:
        tk.Label(
            self.page_requests,
            text="Yêu cầu của mình 💌",
            bg=BG_MAIN,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 15, "bold"),
        ).pack(anchor="w", pady=(6, 12))

        btn_ext = tk.Frame(
            self.page_requests,
            bg=BLUE_SOFT,
            padx=16,
            pady=13,
            highlightbackground="#C7DCFC",
            highlightthickness=1,
            cursor="hand2",
        )
        btn_ext.pack(fill="x", pady=(0, 10))
        l_ext = tk.Label(
            btn_ext,
            text="🕒  Xin thêm thời gian",
            bg=BLUE_SOFT,
            fg=BLUE_TEXT,
            font=("Segoe UI", 11, "bold"),
        )
        l_ext.pack(side="left")
        r_ext = tk.Label(btn_ext, text="›", bg=BLUE_SOFT, fg=BLUE_TEXT, font=("Segoe UI", 14, "bold"))
        r_ext.pack(side="right")
        for w in (btn_ext, l_ext, r_ext):
            w.bind("<Button-1>", lambda e: self.open_request_dialog("time_extension"))

        btn_fp = tk.Frame(
            self.page_requests,
            bg=PURPLE_SOFT,
            padx=16,
            pady=13,
            highlightbackground="#DEC8FA",
            highlightthickness=1,
            cursor="hand2",
        )
        btn_fp.pack(fill="x", pady=(0, 16))
        l_fp = tk.Label(
            btn_fp,
            text="🛡️  Báo chặn nhầm",
            bg=PURPLE_SOFT,
            fg=PURPLE_TEXT,
            font=("Segoe UI", 11, "bold"),
        )
        l_fp.pack(side="left")
        r_fp = tk.Label(btn_fp, text="›", bg=PURPLE_SOFT, fg=PURPLE_TEXT, font=("Segoe UI", 14, "bold"))
        r_fp.pack(side="right")
        for w in (btn_fp, l_fp, r_fp):
            w.bind("<Button-1>", lambda e: self.open_request_dialog("false_positive", default_subject=self.last_blocked_subject))

        tk.Label(
            self.page_requests,
            text="Yêu cầu gần đây",
            bg=BG_MAIN,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 12, "bold"),
        ).pack(anchor="w", pady=(0, 8))

        self.recent_req_container = tk.Frame(self.page_requests, bg=BG_MAIN)
        self.recent_req_container.pack(fill="both", expand=True)
        self._render_recent_requests([])

    def _render_recent_requests(self, requests: list[dict]) -> None:
        for child in self.recent_req_container.winfo_children():
            child.destroy()

        if not requests:
            empty_card = tk.Frame(
                self.recent_req_container,
                bg=CARD_BG,
                padx=14,
                pady=14,
                highlightbackground=BORDER_COLOR,
                highlightthickness=1,
            )
            empty_card.pack(fill="x")
            tk.Label(
                empty_card,
                text="Chưa có yêu cầu nào",
                bg=CARD_BG,
                fg=TEXT_PRIMARY,
                font=("Segoe UI", 10, "bold"),
            ).pack(anchor="w")
            tk.Label(
                empty_card,
                text="Bấm 'Xin thêm thời gian' để gửi đề nghị tới Ba/Mẹ.",
                bg=CARD_BG,
                fg=TEXT_MUTED,
                font=("Segoe UI", 9),
            ).pack(anchor="w", pady=(2, 0))
            return

        for item in reversed(requests[-4:]):
            status_raw = str(item.get("status", "pending")).lower()
            if status_raw in ("approved", "accepted", "đã duyệt"):
                card_bg, badge_fg, badge_text = GREEN_SOFT, GREEN_DARK, "Đã duyệt"
            elif status_raw in ("rejected", "denied", "chưa được duyệt", "từ chối"):
                card_bg, badge_fg, badge_text = ROSE_SOFT, ROSE_TEXT, "Chưa được duyệt"
            else:
                card_bg, badge_fg, badge_text = AMBER_SOFT, AMBER_TEXT, "Đang chờ"

            kind = item.get("kind", "time_extension")
            mins = item.get("minutes", 15)
            subj = item.get("subject", "")
            title = f"Xin thêm {mins} phút" if kind == "time_extension" else f"Báo chặn nhầm · {subj}"
            sub_time = item.get("created_at") or "Hôm nay"

            card = tk.Frame(
                self.recent_req_container,
                bg=card_bg,
                padx=14,
                pady=12,
                highlightbackground=BORDER_COLOR,
                highlightthickness=1,
            )
            card.pack(fill="x", pady=(0, 8))

            left = tk.Frame(card, bg=card_bg)
            left.pack(side="left", fill="x", expand=True)
            tk.Label(left, text=title, bg=card_bg, fg=TEXT_PRIMARY, font=("Segoe UI", 10, "bold")).pack(anchor="w")
            tk.Label(left, text=str(sub_time), bg=card_bg, fg=TEXT_MUTED, font=("Segoe UI", 9)).pack(anchor="w", pady=(2, 0))

            tk.Label(card, text=badge_text, bg=card_bg, fg=badge_fg, font=("Segoe UI", 9, "bold")).pack(side="right")

    def _build_more_page(self) -> None:
        tk.Label(
            self.page_more,
            text="Góc của mình 🌱",
            bg=BG_MAIN,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 15, "bold"),
        ).pack(anchor="w", pady=(6, 12))

        items = [
            ("🗓", GREEN_SOFT, GREEN_DARK, "Lịch sử dụng", "Khi nào mình được dùng máy?", self._show_schedule_info),
            ("📊", BLUE_SOFT, BLUE_TEXT, "Hoạt động của mình", "Xem thời gian dùng máy", self._show_activity_info),
            ("🕒", AMBER_SOFT, AMBER_TEXT, "Thay đổi quy định", "Ai đã thay đổi và thay đổi gì?", self._show_audit_info),
            ("🛡️", PURPLE_SOFT, PURPLE_TEXT, "Quyền riêng tư", "Ứng dụng lưu những gì?", self._show_privacy_info),
        ]

        for icon_char, icon_bg, icon_fg, title, subtitle, handler in items:
            card = tk.Frame(
                self.page_more,
                bg=CARD_BG,
                padx=12,
                pady=12,
                highlightbackground=BORDER_COLOR,
                highlightthickness=1,
                cursor="hand2",
            )
            card.pack(fill="x", pady=(0, 10))

            icon_box = tk.Frame(card, bg=icon_bg, width=42, height=42)
            icon_box.pack(side="left")
            icon_box.pack_propagate(False)
            tk.Label(icon_box, text=icon_char, bg=icon_bg, fg=icon_fg, font=("Segoe UI Emoji", 15)).place(
                relx=0.5, rely=0.5, anchor="center"
            )

            text_col = tk.Frame(card, bg=CARD_BG)
            text_col.pack(side="left", padx=(12, 0), fill="x", expand=True)
            tk.Label(text_col, text=title, bg=CARD_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 11, "bold")).pack(anchor="w")
            tk.Label(text_col, text=subtitle, bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 9)).pack(anchor="w", pady=(2, 0))

            arrow = tk.Label(card, text="›", bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 15))
            arrow.pack(side="right")

            for w in (card, icon_box, text_col, arrow):
                w.bind("<Button-1>", lambda e, fn=handler: fn())

        tk.Label(
            self.page_more,
            textvariable=self.sync_footer_var,
            bg=BG_MAIN,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9),
        ).pack(pady=(8, 0))

    def _build_bottom_nav(self) -> None:
        tk.Frame(self.root, bg=BORDER_COLOR, height=1).pack(fill="x", side="bottom")
        nav = tk.Frame(self.root, bg=CARD_BG, padx=10, pady=8)
        nav.pack(fill="x", side="bottom")

        self.nav_buttons: dict[str, tuple[tk.Frame, tk.Label, tk.Label]] = {}
        tabs_meta = [
            ("today", "🏠", "Hôm nay"),
            ("requests", "✉", "Yêu cầu"),
            ("more", "≡", "Xem thêm"),
        ]

        for key, icon_txt, label_txt in tabs_meta:
            box = tk.Frame(nav, bg=CARD_BG, pady=6, cursor="hand2")
            box.pack(side="left", expand=True, fill="x", padx=4)
            lbl_icon = tk.Label(box, text=icon_txt, bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 12))
            lbl_icon.pack()
            lbl_text = tk.Label(box, text=label_txt, bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 9))
            lbl_text.pack(pady=(2, 0))
            self.nav_buttons[key] = (box, lbl_icon, lbl_text)

            for w in (box, lbl_icon, lbl_text):
                w.bind("<Button-1>", lambda e, k=key: self.switch_tab(k))

    def switch_tab(self, tab_key: str) -> None:
        for page in (self.page_today, self.page_requests, self.page_more):
            page.pack_forget()

        if tab_key == "today":
            self.page_today.pack(fill="both", expand=True)
        elif tab_key == "requests":
            self.page_requests.pack(fill="both", expand=True)
        else:
            self.page_more.pack(fill="both", expand=True)

        for key, (box, lbl_icon, lbl_text) in self.nav_buttons.items():
            is_selected = key == tab_key
            bg = GREEN_SOFT if is_selected else CARD_BG
            fg = GREEN_DARK if is_selected else TEXT_MUTED
            box.configure(bg=bg, highlightbackground="#B7DEC7" if is_selected else CARD_BG, highlightthickness=1 if is_selected else 0)
            lbl_icon.configure(bg=bg, fg=fg)
            lbl_text.configure(bg=bg, fg=fg, font=("Segoe UI", 9, "bold" if is_selected else "normal"))

    def open_request_dialog(self, kind: str, default_subject: str = "") -> None:
        RequestDialog(self.root, default_kind=kind, default_subject=default_subject, on_done=self.refresh_dashboard)

    def _show_schedule_info(self) -> None:
        messagebox.showinfo(
            "Lịch sử dụng",
            f"Khung giờ được phép hiện tại: {self.schedule_var.get()}\n"
            "Mọi phiên sử dụng đều cần được cấp phép / duyệt theo quy định.",
            parent=self.root,
        )

    def _show_activity_info(self) -> None:
        messagebox.showinfo(
            "Hoạt động của mình",
            f"Trạng thái hiện tại: {self.quota_main_var.get()}\n{self.quota_sub_var.get()}",
            parent=self.root,
        )

    def _show_audit_info(self) -> None:
        logs = self.current_state.get("audit_log") or []
        if not logs:
            msg = "Chưa có thay đổi quy định nào được ghi nhận."
        else:
            lines = [
                f"• v{row.get('policy_version', '?')}: {row.get('action', '')} ({row.get('old_val', '-')} → {row.get('new_val', '-')})"
                for row in logs[-5:]
            ]
            msg = "\n".join(lines)
        messagebox.showinfo("Thay đổi quy định", msg, parent=self.root)

    def _show_privacy_info(self) -> None:
        messagebox.showinfo(
            "Quyền riêng tư",
            "1. Chỉ ghi nhận: tên ứng dụng, tên miền cấp hai, thời gian sử dụng và trạng thái quy định.\n"
            "2. Không lưu: URL đầy đủ, nội dung gõ phím, tin nhắn hay ảnh chụp màn hình.\n"
            "3. Luôn mở các kênh hỗ trợ được phép theo quy định.",
            parent=self.root,
        )

    def refresh_dashboard(self) -> None:
        try:
            data = fetch_state()
        except (URLError, OSError, ValueError):
            self.sync_footer_var.set("Chưa kết nối Dashboard · Đang chờ đồng bộ")
            self._set_block_banner(None)
            return

        self.current_state = data if isinstance(data, dict) else {}
        self.sync_footer_var.set("Đã kết nối · Quy định đã đồng bộ")
        self._render_recent_requests(self.current_state.get("requests") or [])
        self._set_block_banner(self.current_state.get("last_block"))

        # Chỉ hiển thị số phút nếu phía Ba/Mẹ đã duyệt cấp phút thực tế
        bonus_min = int(self.current_state.get("bonus_min") or 0)
        rem_min = int(self.current_state.get("remaining_min") or 0)
        if bonus_min > 0 and rem_min > 0:
            self.quota_main_var.set(f"{rem_min} phút")
            self.quota_sub_var.set("Đã được Ba/Mẹ cấp phép sử dụng")
            ratio = min(1.0, max(0.0, rem_min / bonus_min))
            total_w = max(1, self.progress_fill.master.winfo_width())
            self.progress_fill.place(x=0, y=0, height=8, width=int(total_w * ratio))
        else:
            self.quota_main_var.set("Chưa cấp phút")
            self.quota_sub_var.set("Cần xin phép Ba/Mẹ để sử dụng")
            self.progress_fill.place(x=0, y=0, height=8, width=0)

    def tick(self) -> None:
        if self.quit_requested.is_set() or self.icon_failed.is_set():
            self.root.destroy()
            return
        if self.show_window.is_set():
            self.show_window.clear()
            self.root.deiconify()
            self.root.lift()
        self.root.after(200, self.tick)

    def _setup_tray(self, icon) -> None:
        try:
            icon.visible = True
            if not icon.visible:
                raise RuntimeError("Tray icon not visible")
        except Exception:
            self.icon_failed.set()
            logging.exception("Failed to show system tray icon")

    def run(self) -> None:
        try:
            self.tray_icon.run_detached(setup=self._setup_tray)
            self.root.after(200, self.refresh_dashboard)
            self.tick()
            self.root.mainloop()
        finally:
            self.tray_icon.stop()


if __name__ == "__main__":
    root = tk.Tk()
    OpenGuardTrayUI(root).run()