from __future__ import annotations

import logging
import threading
import time
import tkinter as tk
from tkinter import messagebox
from uuid import uuid4

import pystray
from PIL import Image, ImageDraw

from agent.ogk_agent.tray.activity import POLL_SEC, AgentPoller, icon_registered, send_command
from agent.ogk_agent.tray.w4_report_sync import build_synced_report, request_rows

try:
    from agent.ogk_agent.tray.w6_optional_ui import (
        build_optional_section,
        open_app_budget_sheet,
        open_reward_sheet,
        open_totp_sheet,
    )
except ImportError:
    try:
        from w6_optional_ui import (
            build_optional_section,
            open_app_budget_sheet,
            open_reward_sheet,
            open_totp_sheet,
        )
    except ImportError:
        build_optional_section = None
        open_app_budget_sheet = None
        open_reward_sheet = None
        open_totp_sheet = None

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


def _draw_rounded_rect(
    canvas: tk.Canvas,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    r: float,
    fill: str,
    outline: str = "",
    width: float = 1.5,
    tag: str = "rrect",
) -> None:
    """Vẽ khung bo tròn 4 góc sắc nét, liền mạch (4 góc oval + 2 rect nền + 4 arc/line viền)."""
    inset = max(1.5, float(width))
    left = x1 + inset
    top = y1 + inset
    right = x2 - inset
    bottom = y2 - inset

    w = right - left
    h = bottom - top
    if w <= 2.0 or h <= 2.0:
        return

    rad = max(1.0, min(float(r), w / 2.0, h / 2.0))
    diam = 2.0 * rad

    # 1. Nền đặc khép kín (không dùng B-spline)
    if w > diam:
        canvas.create_rectangle(left + rad, top, right - rad, bottom, fill=fill, outline="", tags=tag)
    if h > diam:
        canvas.create_rectangle(left, top + rad, right, bottom - rad, fill=fill, outline="", tags=tag)

    canvas.create_oval(left, top, left + diam, top + diam, fill=fill, outline="", tags=tag)
    canvas.create_oval(right - diam, top, right, top + diam, fill=fill, outline="", tags=tag)
    canvas.create_oval(left, bottom - diam, left + diam, bottom, fill=fill, outline="", tags=tag)
    canvas.create_oval(right - diam, bottom - diam, right, bottom, fill=fill, outline="", tags=tag)

    # 2. Viền bo tròn liền nét
    if width > 0 and outline:
        lw = max(1.2, float(width))
        canvas.create_arc(
            left, top, left + diam, top + diam,
            start=90, extent=90, style="arc", outline=outline, width=lw, tags=tag
        )
        canvas.create_arc(
            right - diam, top, right, top + diam,
            start=0, extent=90, style="arc", outline=outline, width=lw, tags=tag
        )
        canvas.create_arc(
            left, bottom - diam, left + diam, bottom,
            start=180, extent=90, style="arc", outline=outline, width=lw, tags=tag
        )
        canvas.create_arc(
            right - diam, bottom - diam, right, bottom,
            start=270, extent=90, style="arc", outline=outline, width=lw, tags=tag
        )

        if right - left > diam:
            canvas.create_line(left + rad, top, right - rad, top, fill=outline, width=lw, capstyle="round", tags=tag)
            canvas.create_line(left + rad, bottom, right - rad, bottom, fill=outline, width=lw, capstyle="round", tags=tag)
        if bottom - top > diam:
            canvas.create_line(left, top + rad, left, bottom - rad, fill=outline, width=lw, capstyle="round", tags=tag)
            canvas.create_line(right, top + rad, right, bottom - rad, fill=outline, width=lw, capstyle="round", tags=tag)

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


def send_request(kind: str, minutes: int, subject: str, note: str, request_key: str) -> None:
    if kind == "time_extension":
        response, error = send_command("submit_time_request", payload={
            "minutes": minutes, "note": note, "request_key": request_key,
        })
    else:
        response, error = send_command("submit_unblock_request", payload={
            "target": subject, "note": note, "request_key": request_key,
        })
    if error or not response or not response.get("ok"):
        raise OSError(error or "Agent could not submit the request")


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
        detail = {
            "outside_schedule": "Ngoài lịch cho phép",
            "emergency_lock": "Khóa khẩn theo lệnh phụ huynh",
            "policy_expired": "Chính sách đã hết hạn",
            "policy_unconfirmed": "Chính sách chưa được máy chủ xác nhận",
            "policy_clock_rollback": "Đồng hồ hệ thống đã bị lùi",
        }.get(reason, "Đã hết hạn mức")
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


class RoundedCard(tk.Canvas):
    """Khung chữ nhật bo tròn 4 góc đều nhau, tự điều chỉnh chiều cao theo nội dung."""

    def __init__(
        self,
        parent: tk.Misc,
        radius: int = 16,
        bg: str = CARD_BG,
        border_color: str = BORDER_COLOR,
        border_width: int = 1,
        padx: int = 14,
        pady: int = 12,
        cursor: str = "",
    ) -> None:
        parent_bg = parent.cget("bg") if "bg" in parent.keys() else BG_MAIN
        super().__init__(parent, bg=parent_bg, highlightthickness=0, bd=0, cursor=cursor)
        self.radius = radius
        self.fill_color = bg
        self.border_color = border_color
        self.border_width = border_width
        self._padx = padx
        self._pady = pady

        self.inner = tk.Frame(self, bg=bg, bd=0, highlightthickness=0, cursor=cursor)
        self._win_id = self.create_window(padx, pady, window=self.inner, anchor="nw")

        self.inner.bind("<Configure>", self._on_inner_configure)
        self.bind("<Configure>", self._on_self_configure)

    def _redraw(self) -> None:
        w = max(self.winfo_width(), 2)
        h = max(self.winfo_height(), 2)
        self.delete("bg_shape")
        bw = self.border_width
        offset = bw / 2.0 if bw > 0 else 0.0
        _draw_rounded_rect(
            self,
            offset,
            offset,
            w - offset,
            h - offset,
            self.radius,
            fill=self.fill_color,
            outline=self.border_color,
            width=bw,
            tag="bg_shape",
        )
        self.tag_lower("bg_shape")

    def _on_inner_configure(self, _event: tk.Event) -> None:
        req_w = self.inner.winfo_reqwidth()
        req_h = self.inner.winfo_reqheight()
        self.configure(height=max(24, req_h + self._pady * 2))
        cur_w = max(self.winfo_width(), req_w + self._padx * 2)
        self.itemconfigure(self._win_id, width=max(1, cur_w - self._padx * 2))
        self._redraw()

    def _on_self_configure(self, event: tk.Event) -> None:
        self.itemconfigure(self._win_id, width=max(1, event.width - self._padx * 2))
        self._redraw()

    def set_palette(
        self,
        bg: str | None = None,
        border_color: str | None = None,
        border_width: int | None = None,
    ) -> None:
        if bg is not None:
            self.fill_color = bg
            self.inner.configure(bg=bg)
            for child in self.inner.winfo_children():
                if "bg" in child.keys() and not isinstance(child, (tk.Canvas, RoundedProgressBar, RoundedBadge)):
                    child.configure(bg=bg)
        if border_color is not None:
            self.border_color = border_color
        if border_width is not None:
            self.border_width = border_width
        self._redraw()

    def bind_click(self, callback) -> None:
        def _bind_recursive(widget: tk.Misc) -> None:
            widget.bind("<Button-1>", callback)
            for child in widget.winfo_children():
                _bind_recursive(child)

        _bind_recursive(self)


class RoundedBadge(tk.Canvas):
    """Ô icon vuông bo góc, căn giữa chính xác (hỗ trợ vẽ khiên chuẩn cho mục Quyền riêng tư)."""

    def __init__(
        self,
        parent: tk.Misc,
        size: int = 42,
        radius: int = 14,
        bg: str = GREEN_SOFT,
        text: str = "🐻",
        fg: str = GREEN_DARK,
        font: tuple = ("Segoe UI Emoji", 16),
        kind: str = "text",
    ) -> None:
        parent_bg = parent.cget("bg") if "bg" in parent.keys() else CARD_BG
        super().__init__(parent, width=size, height=size, bg=parent_bg, highlightthickness=0, bd=0)
        _draw_rounded_rect(self, 0, 0, size, size, radius, fill=bg, outline="", width=0, tag="badge_bg")

        if kind == "shield":
            cx = size / 2.0
            top = size * 0.24
            mid = size * 0.52
            bot = size * 0.78
            left = size * 0.28
            right = size * 0.72
            pts = [
                cx, top,
                right, top + size * 0.08,
                right - size * 0.02, mid,
                cx, bot,
                left + size * 0.02, mid,
                left, top + size * 0.08,
            ]
            self.create_polygon(pts, fill=fg, outline=fg, width=1, smooth=False)
        else:
            self.create_text(size / 2.0, size / 2.0, text=text, fill=fg, font=font, anchor="center")


class RoundedProgressBar(tk.Canvas):
    """Thanh tiến trình bo tròn hai đầu."""

    def __init__(
        self,
        parent: tk.Misc,
        height: int = 10,
        track_color: str = "#D4E8DC",
        fill_color: str = GREEN_DARK,
        bg: str | None = None,
    ) -> None:
        parent_bg = bg or (parent.cget("bg") if "bg" in parent.keys() else GREEN_SOFT)
        super().__init__(parent, height=height, bg=parent_bg, highlightthickness=0, bd=0)
        self.bar_h = height
        self.track_color = track_color
        self.fill_color = fill_color
        self._ratio = 0.0
        self.bind("<Configure>", lambda _e: self._draw())

    def set_progress(self, ratio: float, fill_color: str | None = None) -> None:
        self._ratio = max(0.0, min(1.0, float(ratio)))
        if fill_color:
            self.fill_color = fill_color
        self._draw()

    def _draw(self) -> None:
        self.delete("bar")
        w = max(self.winfo_width(), 2)
        h = max(self.winfo_height(), self.bar_h)
        y_top = (h - self.bar_h) / 2.0
        y_bot = y_top + self.bar_h
        r = self.bar_h / 2.0
        _draw_rounded_rect(self, 0, y_top, w, y_bot, r, fill=self.track_color, width=0, tag="bar")
        if self._ratio > 0:
            fill_w = max(self.bar_h, w * self._ratio)
            _draw_rounded_rect(self, 0, y_top, min(w, fill_w), y_bot, r, fill=self.fill_color, width=0, tag="bar")


class DetailSheetWindow(tk.Toplevel):
    """Cửa sổ chi tiết đồng bộ giao diện bo góc với Tray cho các mục trong Góc của em."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        accent_bg: str,
        accent_fg: str,
        sections: list[tuple[str, str]],
    ) -> None:
        super().__init__(parent)
        self.title(title)
        self.geometry("390x560")
        self.minsize(360, 480)
        self.configure(bg=BG_MAIN)
        self.transient(parent)

        top_bar = tk.Frame(self, bg=CARD_BG, padx=14, pady=12)
        top_bar.pack(fill="x")
        tk.Label(top_bar, text=title, bg=CARD_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 12, "bold")).pack(side="left")

        close_pill = RoundedCard(
            top_bar,
            radius=12,
            bg=accent_bg,
            border_color=accent_bg,
            border_width=0,
            padx=10,
            pady=4,
            cursor="hand2",
        )
        close_pill.pack(side="right")
        tk.Label(close_pill.inner, text="Đóng", bg=accent_bg, fg=accent_fg, font=("Segoe UI", 9, "bold")).pack()
        close_pill.bind_click(lambda _e: self.destroy())

        tk.Frame(self, bg=BORDER_COLOR, height=1).pack(fill="x")

        body = tk.Frame(self, bg=BG_MAIN, padx=14, pady=14)
        body.pack(fill="both", expand=True)

        for heading, text_body in sections:
            card = RoundedCard(
                body,
                radius=16,
                bg=CARD_BG,
                border_color=BORDER_COLOR,
                border_width=1,
                padx=14,
                pady=12,
            )
            card.pack(fill="x", pady=(0, 10))
            tk.Label(card.inner, text=heading, bg=CARD_BG, fg=accent_fg, font=("Segoe UI", 10, "bold")).pack(
                anchor="w", pady=(0, 4)
            )
            tk.Label(
                card.inner,
                text=text_body,
                bg=CARD_BG,
                fg=TEXT_PRIMARY,
                font=("Segoe UI", 9),
                justify="left",
                anchor="w",
                wraplength=320,
            ).pack(fill="x")


class RequestDialog(tk.Toplevel):
    """Hộp thoại gửi yêu cầu bo góc liền nét, cân đối và không tràn viền."""

    KIND_LABELS = {
        "time_extension": "Xin thêm thời gian",
        "false_positive": "Báo chặn nhầm",
    }
    LABEL_TO_KIND = {v: k for k, v in KIND_LABELS.items()}

    QUICK_NOTES = {
        "time_extension": [
            "Làm nốt bài tập",
            "Tra cứu tài liệu",
            "Xin thêm ít phút",
        ],
        "false_positive": [
            "Trang học tập",
            "App học bài",
            "Mở giúp em nhé",
        ],
    }

    def __init__(
        self,
        parent: tk.Misc,
        default_kind: str = "time_extension",
        default_subject: str = "",
        on_done=None,
    ) -> None:
        super().__init__(parent)
        self.on_done = on_done
        kind_key = default_kind if default_kind in self.KIND_LABELS else "time_extension"
        self.title(self.KIND_LABELS[kind_key])
        self.geometry("410x520")
        self.minsize(380, 440)
        self.resizable(False, False)
        self.configure(bg=BG_MAIN)
        self.transient(parent)
        self.grab_set()

        top = tk.Frame(self, bg=CARD_BG, padx=16, pady=12)
        top.pack(fill="x")

        self.header_badge = RoundedBadge(
            top,
            size=40,
            radius=13,
            bg=BLUE_SOFT if kind_key == "time_extension" else PURPLE_SOFT,
            text="🕒" if kind_key == "time_extension" else "🛡️",
            fg=BLUE_TEXT if kind_key == "time_extension" else PURPLE_TEXT,
            font=("Segoe UI Emoji", 15),
            kind="text" if kind_key == "time_extension" else "shield",
        )
        self.header_badge.pack(side="left")

        title_box = tk.Frame(top, bg=CARD_BG)
        title_box.pack(side="left", padx=(10, 8), fill="x", expand=True)
        self.header_title_lbl = tk.Label(
            title_box,
            text=self.KIND_LABELS[kind_key],
            bg=CARD_BG,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 12, "bold"),
            anchor="w",
        )
        self.header_title_lbl.pack(fill="x")
        self.header_sub_lbl = tk.Label(
            title_box,
            text="Gửi đề nghị nhẹ nhàng tới Ba/Mẹ",
            bg=CARD_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9),
            anchor="w",
        )
        self.header_sub_lbl.pack(fill="x", pady=(1, 0))

        close_x = tk.Label(top, text="✕", bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 11), cursor="hand2", padx=4)
        close_x.pack(side="right")
        close_x.bind("<Button-1>", lambda _e: self.destroy())

        tk.Frame(self, bg=BORDER_COLOR, height=1).pack(fill="x")

        self.body = tk.Frame(self, bg=BG_MAIN, padx=16, pady=12)
        self.body.pack(fill="both", expand=True)

        # 1. Chọn loại yêu cầu
        type_card = RoundedCard(
            self.body, radius=16, bg=CARD_BG, border_color=BORDER_COLOR, border_width=1.2, padx=12, pady=10
        )
        type_card.pack(fill="x", pady=(0, 10))
        tk.Label(
            type_card.inner, text="Em muốn gửi gì cho Ba/Mẹ?", bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 9, "bold")
        ).pack(anchor="w", pady=(0, 6))

        self.current_kind = kind_key
        self.kind_tabs: dict[str, tuple[RoundedCard, tk.Label]] = {}
        kind_row = tk.Frame(type_card.inner, bg=CARD_BG)
        kind_row.pack(fill="x")
        kind_row.columnconfigure((0, 1), weight=1, uniform="kind_col")

        for idx, (k_id, k_label) in enumerate(
            [("time_extension", "🕒 Xin thêm phút"), ("false_positive", "🛡️ Báo chặn nhầm")]
        ):
            k_card = RoundedCard(
                kind_row,
                radius=12,
                bg=CARD_BG,
                border_color=BORDER_COLOR,
                border_width=1.2,
                padx=6,
                pady=7,
                cursor="hand2",
            )
            k_card.configure(width=150)
            k_card.grid(row=0, column=idx, sticky="ew", padx=(0 if idx == 0 else 4, 4 if idx == 0 else 0))
            k_lbl = tk.Label(k_card.inner, text=k_label, bg=CARD_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 9, "bold"))
            k_lbl.pack()
            k_card.bind_click(lambda _e, target=k_id: self._switch_kind(target))
            self.kind_tabs[k_id] = (k_card, k_lbl)

        # 2. Chọn số phút
        self.minutes_card = RoundedCard(
            self.body, radius=16, bg=CARD_BG, border_color=BORDER_COLOR, border_width=1.2, padx=12, pady=10
        )
        tk.Label(
            self.minutes_card.inner,
            text="Chọn thời gian xin thêm",
            bg=CARD_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor="w", pady=(0, 6))

        self.selected_minutes = 15
        self.minute_pills: dict[int, tuple[RoundedCard, tk.Label]] = {}
        pill_row = tk.Frame(self.minutes_card.inner, bg=CARD_BG)
        pill_row.pack(fill="x")
        pill_row.columnconfigure((0, 1, 2), weight=1, uniform="min_col")

        for idx, mins in enumerate((15, 30, 45)):
            p_card = RoundedCard(
                pill_row,
                radius=12,
                bg=CARD_BG,
                border_color=BORDER_COLOR,
                border_width=1.2,
                padx=4,
                pady=8,
                cursor="hand2",
            )
            p_card.configure(width=90)
            p_card.grid(row=0, column=idx, sticky="ew", padx=(0 if idx == 0 else 4, 0))
            p_lbl = tk.Label(p_card.inner, text=f"+{mins} phút", bg=CARD_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 9, "bold"))
            p_lbl.pack()
            p_card.bind_click(lambda _e, m=mins: self._select_minutes(m))
            self.minute_pills[mins] = (p_card, p_lbl)

        # 3. Tên trang web / ứng dụng / nội dung
        self.subj_card = RoundedCard(
            self.body, radius=16, bg=CARD_BG, border_color=BORDER_COLOR, border_width=1.2, padx=12, pady=10
        )
        self.subj_card.pack(fill="x", pady=(0, 10))
        self.subject_lbl = tk.Label(
            self.subj_card.inner,
            text="Trang web / ứng dụng liên quan",
            bg=CARD_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9, "bold"),
        )
        self.subject_lbl.pack(anchor="w", pady=(0, 5))

        subj_box = RoundedCard(
            self.subj_card.inner, radius=10, bg=BG_MAIN, border_color="#CBD8D0", border_width=1.2, padx=10, pady=6
        )
        subj_box.pack(fill="x")
        self.subject_entry = tk.Entry(
            subj_box.inner,
            bg=BG_MAIN,
            fg=TEXT_PRIMARY,
            relief="flat",
            bd=0,
            font=("Segoe UI", 10),
            insertbackground=TEXT_PRIMARY,
        )
        if default_subject:
            self.subject_entry.insert(0, default_subject)
        self.subject_entry.pack(fill="x")

        # 4. Lời nhắn + chip gợi ý nhanh (chia 3 cột đều trong note_card)
        self.note_card = RoundedCard(
            self.body, radius=16, bg=CARD_BG, border_color=BORDER_COLOR, border_width=1.2, padx=12, pady=10
        )
        self.note_card.pack(fill="x", pady=(0, 12))
        tk.Label(
            self.note_card.inner, text="Lời nhắn gửi Ba/Mẹ", bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 9, "bold")
        ).pack(anchor="w", pady=(0, 5))

        note_box = RoundedCard(
            self.note_card.inner, radius=10, bg=BG_MAIN, border_color="#CBD8D0", border_width=1.2, padx=10, pady=6
        )
        note_box.pack(fill="x")
        self.note_entry = tk.Entry(
            note_box.inner,
            bg=BG_MAIN,
            fg=TEXT_PRIMARY,
            relief="flat",
            bd=0,
            font=("Segoe UI", 10),
            insertbackground=TEXT_PRIMARY,
        )
        self.note_entry.pack(fill="x")

        self.chips_wrap = tk.Frame(self.note_card.inner, bg=CARD_BG)
        self.chips_wrap.pack(fill="x", pady=(8, 0))
        self.chips_wrap.columnconfigure((0, 1, 2), weight=1, uniform="chip_col")

        # 5. Nút hành động
        btn_row = tk.Frame(self.body, bg=BG_MAIN)
        btn_row.pack(fill="x", pady=(2, 0))
        btn_row.columnconfigure((0, 1), weight=1, uniform="dlg_btn")

        cancel_btn = RoundedCard(
            btn_row, radius=14, bg=CARD_BG, border_color="#CBD8D0", border_width=1.2, padx=8, pady=10, cursor="hand2"
        )
        cancel_btn.configure(width=140)
        cancel_btn.grid(row=0, column=0, sticky="ew", padx=(0, 5))
        tk.Label(cancel_btn.inner, text="Hủy", bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 10, "bold")).pack()
        cancel_btn.bind_click(lambda _e: self.destroy())

        self.submit_card = RoundedCard(
            btn_row, radius=14, bg=BLUE_SOFT, border_color=BLUE_TEXT, border_width=1.5, padx=8, pady=10, cursor="hand2"
        )
        self.submit_card.configure(width=140)
        self.submit_card.grid(row=0, column=1, sticky="ew", padx=(5, 0))
        self.submit_lbl = tk.Label(
            self.submit_card.inner, text="Gửi đến Ba/Mẹ", bg=BLUE_SOFT, fg=BLUE_TEXT, font=("Segoe UI", 10, "bold")
        )
        self.submit_lbl.pack()
        self.submit_card.bind_click(lambda _e: self._submit())

        self._select_minutes(15)
        self._switch_kind(kind_key)

    def _rebuild_chips(self, kind_key: str) -> None:
        for child in self.chips_wrap.winfo_children():
            child.destroy()

        chip_bg = BLUE_SOFT if kind_key == "time_extension" else PURPLE_SOFT
        chip_fg = BLUE_TEXT if kind_key == "time_extension" else PURPLE_TEXT

        for idx, text_opt in enumerate(self.QUICK_NOTES.get(kind_key, [])[:3]):
            chip = RoundedCard(
                self.chips_wrap,
                radius=10,
                bg=chip_bg,
                border_color=chip_bg,
                border_width=0,
                padx=4,
                pady=4,
                cursor="hand2",
            )
            chip.configure(width=88)
            chip.grid(row=0, column=idx, sticky="ew", padx=(0 if idx == 0 else 4, 0))
            tk.Label(chip.inner, text=text_opt, bg=chip_bg, fg=chip_fg, font=("Segoe UI", 8, "bold")).pack()
            chip.bind_click(lambda _e, txt=text_opt: self._fill_note(txt))

    def _fill_note(self, text_opt: str) -> None:
        self.note_entry.delete(0, tk.END)
        self.note_entry.insert(0, text_opt)

    def _select_minutes(self, mins: int) -> None:
        self.selected_minutes = mins
        for m_val, (p_card, p_lbl) in self.minute_pills.items():
            active = m_val == mins
            p_card.set_palette(
                bg=BLUE_SOFT if active else BG_MAIN,
                border_color=BLUE_TEXT if active else "#CBD8D0",
                border_width=1.5 if active else 1.2,
            )
            p_lbl.configure(bg=BLUE_SOFT if active else BG_MAIN, fg=BLUE_TEXT if active else TEXT_PRIMARY)

    def _switch_kind(self, kind_key: str) -> None:
        self.current_kind = kind_key
        title_txt = self.KIND_LABELS[kind_key]
        self.title(title_txt)
        self.header_title_lbl.configure(text=title_txt)

        is_time = kind_key == "time_extension"
        accent_bg = BLUE_SOFT if is_time else PURPLE_SOFT
        accent_fg = BLUE_TEXT if is_time else PURPLE_TEXT

        self.header_sub_lbl.configure(
            text="Xin thêm phút để tiếp tục học tập hoặc giải trí"
            if is_time
            else "Nhờ Ba/Mẹ mở lại trang web hoặc ứng dụng học tập"
        )

        for k_id, (k_card, k_lbl) in self.kind_tabs.items():
            sel = k_id == kind_key
            bg_c = (BLUE_SOFT if k_id == "time_extension" else PURPLE_SOFT) if sel else BG_MAIN
            fg_c = (BLUE_TEXT if k_id == "time_extension" else PURPLE_TEXT) if sel else TEXT_MUTED
            bd_c = fg_c if sel else "#CBD8D0"
            k_card.set_palette(bg=bg_c, border_color=bd_c, border_width=1.5 if sel else 1.2)
            k_lbl.configure(bg=bg_c, fg=fg_c)

        if is_time:
            self.minutes_card.pack(fill="x", pady=(0, 10), before=self.subj_card)
            self.subject_lbl.configure(text="Nội dung em cần dùng thêm (tùy chọn)")
            if not self.subject_entry.get().strip():
                self.subject_entry.insert(0, "Học tập / Tra cứu")
        else:
            self.minutes_card.pack_forget()
            self.subject_lbl.configure(text="Tên trang web hoặc ứng dụng bị chặn")
            if self.subject_entry.get().strip() in ("quota_daily", "Học tập / Tra cứu"):
                self.subject_entry.delete(0, tk.END)

        self.submit_card.set_palette(bg=accent_bg, border_color=accent_fg, border_width=1.5)
        self.submit_lbl.configure(bg=accent_bg, fg=accent_fg)
        self._rebuild_chips(kind_key)

        self.update_idletasks()
        req_h = max(420, self.body.winfo_reqheight() + 74)
        self.geometry(f"410x{req_h}")

    def _submit(self) -> None:
        kind_key = self.current_kind
        minutes = self.selected_minutes if kind_key == "time_extension" else 0
        default_subj = "nham_chan" if kind_key == "false_positive" else "quota_daily"
        subject = self.subject_entry.get().strip() or default_subj
        note = self.note_entry.get().strip()
        try:
            request_input = (kind_key, minutes, subject, note)
            if getattr(self, "_pending_input", None) != request_input:
                self._pending_input = request_input
                self._request_key = str(uuid4())
            send_request(kind_key, minutes, subject, note, self._request_key)
        except Exception as exc:
            messagebox.showerror("Chưa gửi được", f"Không gửi được yêu cầu tới Ba/Mẹ:\n{exc}", parent=self)
            return
        if callable(self.on_done):
            self.on_done()
        self.destroy()

class OpenGuardTrayUI:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.icon_ready = threading.Event()
        self.poller = AgentPoller(self.icon_ready)
        self.root.title("OpenGuard Kids")
        self.root.geometry("420x740")
        self.root.minsize(360, 620)
        self.root.configure(bg=BG_MAIN)
        self.root.protocol("WM_DELETE_WINDOW", self.root.withdraw)

        self.icon_failed = threading.Event()
        self.show_window = threading.Event()
        self.quit_requested = threading.Event()

        self.current_state: dict = {}
        self.last_blocked_subject: str = ""
        self.active_tab: str = "today"
        self._is_compact_width: bool = False

        self.total_granted_sec: int = 0
        self.remaining_sec: int = 0

        menu = pystray.Menu(
            pystray.MenuItem("Mở", lambda icon, item: self.show_window.set(), default=True),
            pystray.MenuItem("Thoát", lambda icon, item: self.quit_requested.set()),
        )
        self.tray_icon = pystray.Icon("openguard", make_bear_tray_icon(), "OpenGuard Kids", menu)

        self.agent_status_var = tk.StringVar(value="Đang hoạt động")
        self.quota_title_var = tk.StringVar(value="Thời gian hôm nay")
        self.quota_main_var = tk.StringVar(value="Chưa cấp phút")
        self.quota_sub_var = tk.StringVar(value="Cần xin phép Ba/Mẹ để sử dụng")
        self.schedule_var = tk.StringVar(value="Chờ Ba/Mẹ thiết lập")
        self.block_icon_var = tk.StringVar(value="✓")
        self.block_title_var = tk.StringVar(value="Chưa có hạn chế nào")
        self.block_reason_var = tk.StringVar(value="Ba/Mẹ chưa thiết lập chặn trang web hoặc ứng dụng nào.")
        self.sync_footer_var = tk.StringVar(value="Chưa kết nối Dashboard · Đang chờ đồng bộ")

        self._build_top_header()
        self.content_host = tk.Frame(self.root, bg=BG_MAIN)
        self.content_host.pack(fill="both", expand=True, padx=14, pady=(6, 8))

        self.page_today = tk.Frame(self.content_host, bg=BG_MAIN)
        self.page_requests = tk.Frame(self.content_host, bg=BG_MAIN)
        self.page_more = tk.Frame(self.content_host, bg=BG_MAIN)

        self._build_today_page()
        self._build_requests_page()
        self._build_more_page()
        self._build_bottom_nav()

        self.root.bind("<Configure>", self._on_root_resize)
        self.switch_tab("today")

    def _on_root_resize(self, event: tk.Event) -> None:
        if event.widget is not self.root:
            return
        compact = event.width < 395
        if compact != self._is_compact_width:
            self._is_compact_width = compact
            self._apply_nav_compact(compact)

    def _apply_nav_compact(self, compact: bool) -> None:
        if not hasattr(self, "nav_buttons"):
            return
        labels = (
            {"today": "Hôm nay", "requests": "Gửi bố mẹ", "more": "Xem thêm"}
            if compact
            else {"today": "Hôm nay", "requests": "Gửi đến bố mẹ", "more": "Xem thêm"}
        )
        font_sz = 8 if compact else 9
        for key, (_box, _lbl_icon, lbl_text, is_sel) in self.nav_buttons.items():
            lbl_text.configure(text=labels[key], font=("Segoe UI", font_sz, "bold" if is_sel else "normal"))

    def _build_top_header(self) -> None:
        header = tk.Frame(self.root, bg=CARD_BG, padx=14, pady=12)
        header.pack(fill="x")

        badge = RoundedBadge(header, size=42, radius=14, bg=GREEN_SOFT, text="🐻", font=("Segoe UI Emoji", 18))
        badge.pack(side="left")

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

        quota_card = RoundedCard(
            self.page_today,
            radius=20,
            bg=GREEN_SOFT,
            border_color="#C9E6D4",
            border_width=1,
            padx=18,
            pady=18,
        )
        quota_card.pack(fill="x", pady=(0, 14))

        tk.Label(
            quota_card.inner,
            textvariable=self.quota_title_var,
            bg=GREEN_SOFT,
            fg=TEXT_MUTED,
            font=("Segoe UI", 10),
        ).pack()

        tk.Label(
            quota_card.inner,
            textvariable=self.quota_main_var,
            bg=GREEN_SOFT,
            fg=GREEN_DARK,
            font=("Segoe UI", 22, "bold"),
        ).pack(pady=(6, 10))

        self.progress_bar = RoundedProgressBar(
            quota_card.inner,
            height=10,
            track_color="#D4E8DC",
            fill_color=GREEN_DARK,
            bg=GREEN_SOFT,
        )
        self.progress_bar.pack(fill="x", padx=8, pady=(0, 10))

        tk.Label(
            quota_card.inner,
            textvariable=self.quota_sub_var,
            bg=GREEN_SOFT,
            fg=TEXT_MUTED,
            font=("Segoe UI", 10),
        ).pack()

        sched_card = RoundedCard(
            self.page_today,
            radius=16,
            bg=CARD_BG,
            border_color=BORDER_COLOR,
            border_width=1,
            padx=14,
            pady=12,
            cursor="hand2",
        )
        sched_card.pack(fill="x", pady=(0, 14))

        tk.Label(sched_card.inner, text="🗓", bg=CARD_BG, fg=GREEN_DARK, font=("Segoe UI Emoji", 15)).pack(
            side="left", padx=(0, 10)
        )
        sched_text = tk.Frame(sched_card.inner, bg=CARD_BG)
        sched_text.pack(side="left")
        tk.Label(sched_text, text="Khung giờ được sử dụng", bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 9)).pack(
            anchor="w"
        )
        tk.Label(
            sched_text,
            textvariable=self.schedule_var,
            bg=CARD_BG,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 12, "bold"),
        ).pack(anchor="w")
        tk.Label(sched_card.inner, text="›", bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 16)).pack(side="right")
        sched_card.bind_click(lambda e: self.switch_tab("more"))

        self.block_card = RoundedCard(
            self.page_today,
            radius=16,
            bg=CARD_BG,
            border_color=BORDER_COLOR,
            border_width=1,
            padx=16,
            pady=14,
        )
        self.block_card.pack(fill="x")

        self.block_top_line = tk.Frame(self.block_card.inner, bg=CARD_BG)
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
            self.block_card.inner,
            textvariable=self.block_reason_var,
            bg=CARD_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 10),
            wraplength=320,
            justify="left",
        )
        self.block_reason_lbl.pack(anchor="w", pady=(4, 0))

        self.review_link = tk.Label(
            self.block_card.inner,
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
        if isinstance(block_info, dict) and block_info.get("reason"):
            subject = str(block_info.get("subject") or "Nội dung")
            reason = str(block_info.get("reason"))
            actor = str(block_info.get("set_by") or "Ba/Mẹ đặt")
            self.last_blocked_subject = subject

            self.block_card.set_palette(bg=AMBER_SOFT, border_color="#F6E2B8")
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
            self.block_card.set_palette(bg=CARD_BG, border_color=BORDER_COLOR)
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
            text="Gửi đến bố mẹ 💌",
            bg=BG_MAIN,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 15, "bold"),
        ).pack(anchor="w", pady=(6, 12))

        btn_ext = RoundedCard(
            self.page_requests,
            radius=16,
            bg=BLUE_SOFT,
            border_color="#C7DCFC",
            border_width=1,
            padx=16,
            pady=13,
            cursor="hand2",
        )
        btn_ext.pack(fill="x", pady=(0, 10))
        tk.Label(
            btn_ext.inner,
            text="🕒  Xin thêm thời gian",
            bg=BLUE_SOFT,
            fg=BLUE_TEXT,
            font=("Segoe UI", 11, "bold"),
        ).pack(side="left")
        tk.Label(btn_ext.inner, text="›", bg=BLUE_SOFT, fg=BLUE_TEXT, font=("Segoe UI", 14, "bold")).pack(side="right")
        btn_ext.bind_click(lambda e: self.open_request_dialog("time_extension"))

        btn_fp = RoundedCard(
            self.page_requests,
            radius=16,
            bg=PURPLE_SOFT,
            border_color="#DEC8FA",
            border_width=1,
            padx=16,
            pady=13,
            cursor="hand2",
        )
        btn_fp.pack(fill="x", pady=(0, 16))
        fp_icon = RoundedBadge(btn_fp.inner, size=24, radius=8, bg=PURPLE_SOFT, fg=PURPLE_TEXT, kind="shield")
        fp_icon.pack(side="left", padx=(0, 8))
        tk.Label(
            btn_fp.inner,
            text="Báo chặn nhầm",
            bg=PURPLE_SOFT,
            fg=PURPLE_TEXT,
            font=("Segoe UI", 11, "bold"),
        ).pack(side="left")
        tk.Label(btn_fp.inner, text="›", bg=PURPLE_SOFT, fg=PURPLE_TEXT, font=("Segoe UI", 14, "bold")).pack(side="right")
        btn_fp.bind_click(
            lambda e: self.open_request_dialog("false_positive", default_subject=self.last_blocked_subject)
        )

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
            empty_card = RoundedCard(
                self.recent_req_container,
                radius=16,
                bg=CARD_BG,
                border_color=BORDER_COLOR,
                border_width=1,
                padx=14,
                pady=14,
            )
            empty_card.pack(fill="x")
            tk.Label(
                empty_card.inner,
                text="Chưa có yêu cầu nào",
                bg=CARD_BG,
                fg=TEXT_PRIMARY,
                font=("Segoe UI", 10, "bold"),
            ).pack(anchor="w")
            tk.Label(
                empty_card.inner,
                text="Bấm 'Xin thêm thời gian' để gửi đề nghị tới Ba/Mẹ.",
                bg=CARD_BG,
                fg=TEXT_MUTED,
                font=("Segoe UI", 9),
            ).pack(anchor="w", pady=(2, 0))
            return

        for item in requests[:4]:
            status_raw = str(item.get("status", "pending")).lower()
            if status_raw in ("approved", "accepted", "đã duyệt"):
                card_bg, border_c, badge_fg, badge_text = GREEN_SOFT, "#C9E6D4", GREEN_DARK, "Đã duyệt"
            elif status_raw in ("rejected", "denied", "chưa được duyệt", "từ chối"):
                card_bg, border_c, badge_fg, badge_text = ROSE_SOFT, "#F5C6C6", ROSE_TEXT, "Chưa được duyệt"
            else:
                card_bg, border_c, badge_fg, badge_text = AMBER_SOFT, "#F6E2B8", AMBER_TEXT, "Đang chờ"

            kind = item.get("kind", "time_extension")
            mins = item.get("minutes", 15)
            subj = item.get("subject", "")
            title = f"Xin thêm {mins} phút" if kind == "time_extension" else f"Báo chặn nhầm · {subj}"
            sub_time = item.get("created_at") or "Hôm nay"

            card = RoundedCard(
                self.recent_req_container,
                radius=16,
                bg=card_bg,
                border_color=border_c,
                border_width=1,
                padx=14,
                pady=12,
            )
            card.pack(fill="x", pady=(0, 8))

            left = tk.Frame(card.inner, bg=card_bg)
            left.pack(side="left", fill="x", expand=True)
            tk.Label(left, text=title, bg=card_bg, fg=TEXT_PRIMARY, font=("Segoe UI", 10, "bold")).pack(anchor="w")
            tk.Label(left, text=str(sub_time), bg=card_bg, fg=TEXT_MUTED, font=("Segoe UI", 9)).pack(
                anchor="w", pady=(2, 0)
            )

            tk.Label(card.inner, text=badge_text, bg=card_bg, fg=badge_fg, font=("Segoe UI", 9, "bold")).pack(
                side="right"
            )

    def _build_more_page(self) -> None:
        tk.Label(
            self.page_more,
            text="Góc của em 🌱",
            bg=BG_MAIN,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 15, "bold"),
        ).pack(anchor="w", pady=(6, 12))

        items = [
            ("🗓", GREEN_SOFT, GREEN_DARK, "text", "Lịch sử dụng", "Khi nào em được dùng máy?", self._show_schedule_info),
            ("📊", BLUE_SOFT, BLUE_TEXT, "text", "Hoạt động của em", "Xem thời gian dùng máy", self._show_activity_info),
            ("🕒", AMBER_SOFT, AMBER_TEXT, "text", "Thay đổi quy định", "Ai đã thay đổi và thay đổi gì?", self._show_audit_info),
            ("🛡️", PURPLE_SOFT, PURPLE_TEXT, "shield", "Quyền riêng tư", "Ứng dụng lưu những gì?", self._show_privacy_info),
        ]

        for icon_char, icon_bg, icon_fg, badge_kind, title, subtitle, handler in items:
            card = RoundedCard(
                self.page_more,
                radius=16,
                bg=CARD_BG,
                border_color=BORDER_COLOR,
                border_width=1,
                padx=12,
                pady=12,
                cursor="hand2",
            )
            card.pack(fill="x", pady=(0, 10))

            icon_box = RoundedBadge(
                card.inner,
                size=42,
                radius=14,
                bg=icon_bg,
                text=icon_char,
                fg=icon_fg,
                font=("Segoe UI Emoji", 15),
                kind=badge_kind,
            )
            icon_box.pack(side="left")

            text_col = tk.Frame(card.inner, bg=CARD_BG)
            text_col.pack(side="left", padx=(12, 0), fill="x", expand=True)
            tk.Label(text_col, text=title, bg=CARD_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 11, "bold")).pack(anchor="w")
            tk.Label(text_col, text=subtitle, bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 9)).pack(
                anchor="w", pady=(2, 0)
            )

            arrow = tk.Label(card.inner, text="›", bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 15))
            arrow.pack(side="right")

            card.bind_click(lambda e, fn=handler: fn())
        if any(callable(fn) for fn in (open_app_budget_sheet, open_reward_sheet, open_totp_sheet)):
            tk.Label(
                self.page_more,
                text="Tính năng phụ (Tuần 6)",
                bg=BG_MAIN,
                fg=TEXT_MUTED,
                font=("Segoe UI", 9, "bold"),
            ).pack(anchor="w", pady=(8, 6))

            opt_row = tk.Frame(self.page_more, bg=BG_MAIN)
            opt_row.pack(fill="x", pady=(0, 6))
            opt_row.columnconfigure((0, 1, 2), weight=1, uniform="opt_col")

            opt_specs = [
                ("Nhóm app", BLUE_SOFT, BLUE_TEXT, open_app_budget_sheet, 0),
                ("Thưởng giờ", GREEN_SOFT, GREEN_DARK, open_reward_sheet, 1),
                ("OTP / TOTP", PURPLE_SOFT, PURPLE_TEXT, open_totp_sheet, 2),
            ]
            for label_txt, bg_c, fg_c, fn, col_i in opt_specs:
                if not callable(fn):
                    continue
                chip = RoundedCard(
                    opt_row,
                    radius=12,
                    bg=bg_c,
                    border_color=bg_c,
                    border_width=0,
                    padx=6,
                    pady=8,
                    cursor="hand2",
                )
                chip.configure(width=95)
                chip.grid(row=0, column=col_i, sticky="ew", padx=(0 if col_i == 0 else 4, 0))
                tk.Label(chip.inner, text=label_txt, bg=bg_c, fg=fg_c, font=("Segoe UI", 9, "bold")).pack()
                if fn is open_reward_sheet:
                    chip.bind_click(lambda _e: self.show_rewards())
                elif fn is open_app_budget_sheet:
                    chip.bind_click(lambda _e: open_app_budget_sheet(self.root, self.current_state,
                                                                     lambda: self.current_state))
                else:
                    chip.bind_click(lambda _e, opener=fn: opener(self.root, self.current_state))
        tk.Label(
            self.page_more,
            textvariable=self.sync_footer_var,
            bg=BG_MAIN,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9),
        ).pack(pady=(8, 0))

    def _build_bottom_nav(self) -> None:
        tk.Frame(self.root, bg=BORDER_COLOR, height=1).pack(fill="x", side="bottom")
        nav_wrap = tk.Frame(self.root, bg=CARD_BG, padx=8, pady=7)
        nav_wrap.pack(fill="x", side="bottom")
        nav_wrap.columnconfigure((0, 1, 2), weight=1, uniform="nav_col")

        self.nav_buttons: dict[str, tuple[RoundedCard, tk.Label, tk.Label, bool]] = {}
        tabs_meta = [
            ("today", "🏠", "Hôm nay", 0),
            ("requests", "✉", "Gửi đến bố mẹ", 1),
            ("more", "≡", "Xem thêm", 2),
        ]

        for key, icon_txt, label_txt, col_idx in tabs_meta:
            box = RoundedCard(
                nav_wrap,
                radius=14,
                bg=CARD_BG,
                border_color=CARD_BG,
                border_width=0,
                padx=4,
                pady=5,
                cursor="hand2",
            )
            box.grid(row=0, column=col_idx, sticky="nsew", padx=3)
            lbl_icon = tk.Label(box.inner, text=icon_txt, bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 12))
            lbl_icon.pack()
            lbl_text = tk.Label(box.inner, text=label_txt, bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 9))
            lbl_text.pack(pady=(2, 0))
            self.nav_buttons[key] = (box, lbl_icon, lbl_text, False)

            box.bind_click(lambda e, k=key: self.switch_tab(k))

    def switch_tab(self, tab_key: str) -> None:
        self.active_tab = tab_key
        for page in (self.page_today, self.page_requests, self.page_more):
            page.pack_forget()

        if tab_key == "today":
            self.page_today.pack(fill="both", expand=True)
        elif tab_key == "requests":
            self.page_requests.pack(fill="both", expand=True)
        else:
            self.page_more.pack(fill="both", expand=True)

        font_sz = 8 if self._is_compact_width else 9
        for key, (box, lbl_icon, lbl_text, _prev_sel) in self.nav_buttons.items():
            is_selected = key == tab_key
            bg = GREEN_SOFT if is_selected else CARD_BG
            fg = GREEN_DARK if is_selected else TEXT_MUTED
            box.set_palette(
                bg=bg,
                border_color="#B7DEC7" if is_selected else CARD_BG,
                border_width=1 if is_selected else 0,
            )
            lbl_icon.configure(bg=bg, fg=fg)
            lbl_text.configure(bg=bg, fg=fg, font=("Segoe UI", font_sz, "bold" if is_selected else "normal"))
            self.nav_buttons[key] = (box, lbl_icon, lbl_text, is_selected)

    def open_request_dialog(self, kind: str, default_subject: str = "") -> None:
        RequestDialog(self.root, default_kind=kind, default_subject=default_subject, on_done=self.refresh_dashboard)

    def _show_schedule_info(self) -> None:
        DetailSheetWindow(
            self.root,
            title="Lịch sử dụng",
            accent_bg=GREEN_SOFT,
            accent_fg=GREEN_DARK,
            sections=[
                ("Khung giờ hiện tại", f"{self.schedule_var.get()}"),
                ("Nguyên tắc sử dụng", "Khung giờ và thời lượng được áp dụng theo thiết lập của Ba/Mẹ."),
            ],
        )

    def _show_activity_info(self) -> None:
        synced = build_synced_report("today", 7) if callable(build_synced_report) else {}
        top_items = synced.get("top_items") or []
        if top_items:
            lines = [f"• {x.get('name', '-')} ({x.get('minutes', 0)} phút)" for x in top_items[:5]]
            act_text = "\n".join(lines)
        else:
            act_text = "Chưa có hoạt động nào được ghi nhận."

        DetailSheetWindow(
            self.root,
            title="Hoạt động của em",
            accent_bg=BLUE_SOFT,
            accent_fg=BLUE_TEXT,
            sections=[
                ("Trạng thái hôm nay", f"{self.quota_main_var.get()} — {self.quota_sub_var.get()}"),
                ("Danh sách ghi nhận", act_text),
            ],
        )

    def _show_audit_info(self) -> None:
        logs = self.current_state.get("audit_log") or []
        if not logs and callable(build_synced_report):
            logs = (build_synced_report("today", 7) or {}).get("audit_log") or []

        if logs:
            lines = [
                f"• v{row.get('policy_version', '?')}: {row.get('action', '')} ({row.get('old_val', '-')} → {row.get('new_val', '-')})"
                for row in logs[:5]
            ]
            audit_text = "\n".join(lines)
        else:
            audit_text = "Chưa có thay đổi quy định nào được ghi nhận."

        DetailSheetWindow(
            self.root,
            title="Thay đổi quy định",
            accent_bg=AMBER_SOFT,
            accent_fg=AMBER_TEXT,
            sections=[
                ("Lịch sử cập nhật", audit_text),
            ],
        )

    def _show_privacy_info(self) -> None:
        DetailSheetWindow(
            self.root,
            title="Quyền riêng tư",
            accent_bg=PURPLE_SOFT,
            accent_fg=PURPLE_TEXT,
            sections=[
                (
                    "Thông tin được ghi nhận",
                    "Tên ứng dụng, tên miền cấp hai, thời gian sử dụng và trạng thái quy định.",
                ),
                (
                    "Thông tin không thu thập",
                    "Không lưu URL đầy đủ, nội dung gõ phím, nội dung tin nhắn hay ảnh chụp màn hình.",
                ),
            ],
        )

    def _render_quota_display(self) -> None:
        status, detail = agent_status_text({**self.current_state, "remaining_seconds": self.remaining_sec})
        mins, secs = divmod(self.remaining_sec, 60)
        self.quota_main_var.set(f"{mins:02d}:{secs:02d}")
        self.quota_sub_var.set(detail)
        self.sync_footer_var.set(status)
        ratio = self.remaining_sec / self.total_granted_sec if self.total_granted_sec else 0
        self.progress_bar.set_progress(min(1.0, ratio))

    def _poll_loop(self) -> None:
        self.refresh_dashboard()
        self.root.after(10000, self._poll_loop)

    def refresh_dashboard(self) -> None:
        response, _ = send_command("get_requests")
        if response and response.get("ok"):
            self._render_recent_requests(request_rows(response["data"].get("items", [])))
        else:
            self.sync_footer_var.set("Chưa kết nối Dashboard · Đang chờ đồng bộ")

    def show_rewards(self):
        response, _ = send_command("get_rewards")
        if not response or not response.get("ok"):
            messagebox.showwarning("Thưởng giờ", "Chưa tải được nhiệm vụ từ máy chủ.")
            return
        open_reward_sheet(self.root, response["data"], self.complete_reward)

    def complete_reward(self, task_id: str):
        response, _ = send_command("complete_reward", payload={"task_id": task_id})
        if response and response.get("ok"):
            messagebox.showinfo("Thưởng giờ", "Đã gửi báo cáo hoàn thành tới Ba/Mẹ.")
            return True
        messagebox.showwarning("Thưởng giờ", "Chưa xác nhận được. Hãy tải lại nhiệm vụ.")
        return False

    def refresh_agent_status(self) -> None:
        response, _ = self.poller.latest()
        if not response or not response.get("ok") or not isinstance(response.get("data"), dict):
            self.agent_status_var.set("Chờ Agent")
            self.sync_footer_var.set("Đang chờ Agent")
            return
        data = response["data"]
        if self.current_state is data:
            # Interpolate only between polls. Never charge idle or locked time.
            if (data["time_state"] == "active" and not data.get("is_idle") and not data.get("is_locked")
                    and data.get("schedule_allowed", True)):
                elapsed = min(POLL_SEC - 1, int(time.monotonic() - self.last_countdown_tick))
                remaining = max(0, int(data["remaining_seconds"]) - elapsed)
                if remaining != self.remaining_sec:
                    self.remaining_sec = remaining
                    self._render_quota_display()
            return
        self.current_state = data
        self.last_countdown_tick = time.monotonic()
        self.total_granted_sec = int(data["quota_seconds"])
        self.remaining_sec = max(0, int(data["remaining_seconds"]))
        self.agent_status_var.set("Đang hoạt động")
        schedule = data.get("schedule_label") or data.get("schedule")
        if not schedule and "schedule_allowed" in data:
            schedule = "Trong khung giờ cho phép" if data["schedule_allowed"] else "Ngoài khung giờ cho phép"
        self.schedule_var.set(schedule or "Chờ Ba/Mẹ thiết lập")
        self._render_quota_display()
        block = data.get("last_block")
        if isinstance(block, dict):
            self._set_block_banner({**block, "reason": block.get("reason") or block.get("blocked_reason")})
        else:
            self._set_block_banner(None)

    def tick(self) -> None:
        if self.quit_requested.is_set() or self.icon_failed.is_set():
            self.root.destroy()
            return
        if self.show_window.is_set():
            self.show_window.clear()
            self.root.deiconify()
            self.root.lift()
        self.refresh_agent_status()
        self.root.after(200, self.tick)

    def _setup_tray(self, icon) -> None:
        try:
            icon.visible = True
            if not icon.visible:
                raise RuntimeError("Tray icon not visible")
            self.poller.icon_present = lambda: icon_registered(icon)
            self.icon_ready.set()
            try:
                icon.notify("OpenGuard Kids đang hoạt động", "OpenGuard Kids")
            except Exception:
                logging.warning("Tray startup notification unavailable")
        except Exception:
            self.icon_failed.set()
            logging.exception("Failed to show system tray icon")

    def run(self) -> None:
        try:
            self.poller.start()
            self.tray_icon.run_detached(setup=self._setup_tray)
            self.root.after(200, self._poll_loop)
            self.tick()
            self.root.mainloop()
        finally:
            self.icon_ready.clear()
            self.poller.stop()
            self.tray_icon.stop()


if __name__ == "__main__":
    try:
        root = tk.Tk()
        OpenGuardTrayUI(root).run()
    except KeyboardInterrupt:
        pass