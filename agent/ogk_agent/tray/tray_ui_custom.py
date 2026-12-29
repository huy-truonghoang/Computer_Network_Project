from __future__ import annotations

import logging
import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox
from uuid import uuid4

import pystray
from PIL import Image, ImageDraw

from agent.ogk_agent.tray.activity import POLL_SEC, AgentPoller, icon_registered, send_command
from agent.ogk_agent.tray.shell_readiness import IconMonitor, ShellNotifications
from agent.ogk_agent.tray.w4_report_sync import T12ReportWindow, request_rows
from contracts.daily_quota import DEFAULT_TIMEZONE
from contracts.display_time import format_timestamp
from contracts.app_names import APP_FRIENDLY_NAMES as _SHARED_APP_NAMES, friendly_app_name as _shared_friendly_app_name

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

BG_MAIN = "#FBF8EF"
CARD_BG = "#FFFDF8"
BORDER_COLOR = "#E6E4D5"
TEXT_PRIMARY = "#243020"
TEXT_MUTED = "#6F7D6A"

GREEN_SOFT = "#F3F7CB"
GREEN_BORDER = "#D4E29A"
GREEN_TRACK = "#DFEEF0"
GREEN_FILL = "#9EC020"
GREEN_DARK = "#355210"
LIME_BTN = "#DDE874"
LIME_BTN_ACTIVE = "#CEDC56"
BLUE_SOFT = "#DFF4F7"
BLUE_BORDER = "#A8D9E2"
BLUE_TEXT = "#1B5461"
PURPLE_SOFT = "#FFE6EB"
PURPLE_BORDER = "#FFB6C1"
PURPLE_TEXT = "#9E2A45"
AMBER_SOFT = "#FFF2D6"
AMBER_BORDER = "#F3D38C"
AMBER_TEXT = "#9A5B0A"
ROSE_SOFT = "#FFF0F3"
ROSE_TEXT = "#B32645"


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


APP_USER_MODEL_ID = "OpenGuardKids.Tray"


def register_windows_notification_identity(base_dir=None):
    """Register HKCU AppUserModelId & icon so Windows notifications show OpenGuard Kids."""
    import ctypes
    import os
    from pathlib import Path

    if os.name != "nt":
        return None
    try:
        target_dir = Path(base_dir) if base_dir is not None else Path(os.environ["LOCALAPPDATA"]) / "OpenGuardKids"
        target_dir.mkdir(parents=True, exist_ok=True)
        ico_path = target_dir / "openguard.ico"
        make_bear_tray_icon().save(ico_path, format="ICO", sizes=[(64, 64), (32, 32), (16, 16)])
    except (OSError, KeyError, ValueError):
        logging.warning("Could not write OpenGuard Kids notification icon")
        ico_path = None

    try:
        import winreg
        key_path = rf"Software\Classes\AppUserModelId\{APP_USER_MODEL_ID}"
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "OpenGuard Kids")
            winreg.SetValueEx(key, "IconBackgroundColor", 0, winreg.REG_SZ, "FFE7F4EC")
            if ico_path is not None:
                winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, str(ico_path))
    except OSError:
        logging.warning("Could not register Windows notification identity")

    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        logging.warning("Could not set process AppUserModelId")
    return ico_path


class PendingTimeRequestError(OSError):
    """Raised when the device already has a pending extra-time request."""


def send_request(kind: str, minutes: int, subject: str, note: str, request_key: str) -> None:
    if kind == "time_extension":
        response, error = send_command("submit_time_request", payload={
            "minutes": minutes, "note": note, "request_key": request_key,
            **({"target": subject} if subject in ("budget_game", "budget_study") else {}),
        })
    else:
        response, error = send_command("submit_unblock_request", payload={
            "target": subject, "note": note, "request_key": request_key,
        })
    if isinstance(response, dict) and (response.get("error") or {}).get("code") == "pending_time_request_exists":
        raise PendingTimeRequestError("Phụ huynh chưa phê duyệt yêu cầu trước đó.")
    if error or not response or not response.get("ok"):
        raise OSError(error or "Agent could not submit the request")


_APP_FRIENDLY_NAMES = dict(_SHARED_APP_NAMES)

_REASON_MAP = {
    "outside_schedule": "Ngoài khung giờ được phép sử dụng",
    "quota_exhausted": "Đã hết thời gian sử dụng hôm nay",
    "emergency_lock": "Bố/Mẹ đã tạm khóa máy",
    "policy_expired": "Chính sách đã hết hạn",
    "policy_unconfirmed": "Chính sách đang chờ máy chủ xác nhận",
    "policy_clock_rollback": "Đồng hồ máy tính cần được đồng bộ lại",
    "blocked_app": "Ứng dụng nằm trong danh sách chặn",
    "app_blocked": "Ứng dụng nằm trong danh sách chặn",
    "blocked_domain": "Trang web nằm trong danh sách chặn",
    "domain_blocked": "Trang web nằm trong danh sách chặn",
    "dns_blacklist": "Trang web nằm trong danh sách chặn của Ba/Mẹ",
    "dns_dataset": "Trang web chưa phù hợp theo bộ lọc an toàn độ tuổi",
    "blacklist": "Trang web nằm trong danh sách chặn",
    "app_budget_exhausted": "Đã hết thời gian cho nhóm ứng dụng này",
    "category_blocked": "Nội dung chưa phù hợp với độ tuổi của em",
    "termination_pending": "Ứng dụng nằm trong danh sách chặn",
}


def _friendly_actor(source: object) -> str:
    text = str(source or "").strip().lower()
    if text == "dataset":
        return "Bộ lọc theo độ tuổi"
    if text == "agent":
        return "Quy tắc an toàn"
    return "Bố/Mẹ"


def _friendly_subject(subject: object) -> str:
    text = str(subject or "").strip()
    if not text:
        return "Nội dung"
    lower = text.lower()
    if lower in _APP_FRIENDLY_NAMES or lower.endswith(".exe"):
        return _shared_friendly_app_name(text, None, fallback_stem=True)
    return _shared_friendly_app_name(None, text, fallback_stem=False)


def _reason_text(reason):
    raw = str(reason or "").strip()
    if not raw:
        return "Nội dung này chưa được phép sử dụng"
    key = raw.lower()
    if key in _REASON_MAP:
        return _REASON_MAP[key]
    if key.startswith("parent:") or key in ("terminated", "access_denied", "pending"):
        return "Ứng dụng nằm trong danh sách chặn"
    if any(ch in raw for ch in ("_", ":")) and raw.isascii():
        return "Nội dung này chưa được phép sử dụng"
    return raw


def _friendly_timer_message(data: dict, remaining_sec: int) -> str:
    state = data.get("time_state")
    if state == "blocked":
        reason = data.get("blocked_reason")
        if reason == "policy_expired":
            return "Chính sách đã hết hạn"
        return _reason_text(reason) + "."
    if state == "grace":
        grace_sec = max(0, int(data.get("grace_remaining_seconds", 0)))
        return f"Đã hết giờ! Em còn {grace_sec} giây để lưu bài."
    if data.get("is_locked"):
        return "Màn hình đang khóa."
    if data.get("is_idle"):
        return "Em đang tạm nghỉ, thời gian đang tạm dừng."
    if remaining_sec < 60:
        return "Em chỉ còn chưa đầy 1 phút. Hãy lưu bài nhé!"
    if remaining_sec <= 300:
        return "Em sắp hết thời gian sử dụng rồi."
    if remaining_sec <= 600:
        return "Sắp hết giờ rồi, em nhớ lưu bài nhé!"
    return "Em còn thời gian sử dụng máy."


def block_event_text(data: dict) -> str:
    """Internal summary kept for diagnostics; never embedded in the child's main timer card."""
    event = data.get("last_block")
    if not isinstance(event, dict):
        return ""
    reason = _reason_text(event.get("reason") or event.get("blocked_reason", ""))
    actor = _friendly_actor(event.get("set_by"))
    return f"Lý do: {reason}. Người đặt: {actor}"


def agent_status_text(data: dict) -> tuple[str, str]:
    remaining = max(0, int(data["remaining_seconds"]))
    quota = int(data["quota_seconds"])
    used = int(data["used_seconds"])
    version = data["policy_version"]
    source = " · demo" if data.get("policy_source") == "demo" else ""
    status = f"Còn {remaining}/{quota} giây · Đã dùng {used} giây · Luật v{version}{source}"
    warning = data.get("warning") or {}
    if not isinstance(warning, dict):
        raise ValueError("Invalid Agent warning")
    if data.get("time_state") == "blocked" and data.get("blocked_reason") == "policy_expired":
        detail = "Chính sách đã hết hạn"
    else:
        detail = _friendly_timer_message(data, remaining)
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
        req_h = self.inner.winfo_reqheight()
        self.configure(height=max(24, req_h + self._pady * 2))
        cur_w = self.winfo_width()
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
                if "bg" in child.keys() and not isinstance(child, (tk.Canvas, RoundedProgressBar, RoundedBadge, tk.Button)):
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
        super().__init__(parent, width=1, height=height, bg=parent_bg, highlightthickness=0, bd=0)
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
        time_request_pending: bool = False,
    ) -> None:
        super().__init__(parent)
        self.on_done = on_done
        self.time_request_pending = bool(time_request_pending)
        self._submitting = False
        kind_key = default_kind if default_kind in self.KIND_LABELS else "time_extension"
        self.budget_target = default_subject if kind_key == "time_extension" and default_subject in (
            "budget_game", "budget_study") else None
        if self.budget_target:
            default_subject = ""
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
        if kind_key == "time_extension" and self.budget_target:
            title_txt = "Xin thêm giờ · " + group_name(self.budget_target[7:])
        self.title(title_txt)
        self.header_title_lbl.configure(text=title_txt)

        is_time = kind_key == "time_extension"
        accent_bg = BLUE_SOFT if is_time else PURPLE_SOFT
        accent_fg = BLUE_TEXT if is_time else PURPLE_TEXT

        self.header_sub_lbl.configure(
            text=("Tăng giới hạn hằng ngày của nhóm ứng dụng" if self.budget_target else
                  "Xin thêm phút để tiếp tục học tập hoặc giải trí")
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

        if is_time and self.time_request_pending:
            self.submit_card.set_palette(bg=AMBER_SOFT, border_color=AMBER_TEXT, border_width=1.5)
            self.submit_lbl.configure(text="Đang chờ Ba/Mẹ duyệt", bg=AMBER_SOFT, fg=AMBER_TEXT)
        else:
            self.submit_card.set_palette(bg=accent_bg, border_color=accent_fg, border_width=1.5)
            self.submit_lbl.configure(text="Gửi đến Ba/Mẹ", bg=accent_bg, fg=accent_fg)
        self._rebuild_chips(kind_key)

        self.update_idletasks()
        req_h = max(420, self.body.winfo_reqheight() + 74)
        self.geometry(f"410x{req_h}")

    def _submit(self) -> None:
        if self.__dict__.get("_submitting", False):
            return
        kind_key = self.current_kind
        if kind_key == "time_extension" and self.__dict__.get("time_request_pending", False):
            messagebox.showinfo(
                "Đang chờ Ba/Mẹ duyệt",
                "Em đã gửi yêu cầu xin thêm thời gian rồi. Hãy chờ Ba/Mẹ duyệt nhé!",
                parent=self,
            )
            return
        minutes = self.selected_minutes if kind_key == "time_extension" else 0
        default_subj = "nham_chan" if kind_key == "false_positive" else "quota_daily"
        subject = self.subject_entry.get().strip() or default_subj
        if kind_key == "time_extension":
            subject = self.__dict__.get("budget_target") or "quota_daily"
        note = self.note_entry.get().strip()
        self._submitting = True
        try:
            request_input = (kind_key, minutes, subject, note)
            if self.__dict__.get("_pending_input") != request_input:
                self._pending_input = request_input
                self._request_key = str(uuid4())
            send_request(kind_key, minutes, subject, note, self._request_key)
        except PendingTimeRequestError:
            self.time_request_pending = True
            messagebox.showinfo(
                "Đang chờ Ba/Mẹ duyệt",
                "Phụ huynh chưa phê duyệt yêu cầu trước đó.",
                parent=self,
            )
            if callable(self.on_done):
                self.on_done()
            self.destroy()
            return
        except Exception as exc:
            self._submitting = False
            messagebox.showerror("Chưa gửi được", f"Không gửi được yêu cầu tới Ba/Mẹ:\n{exc}", parent=self)
            return
        if callable(self.on_done):
            self.on_done()
        self.destroy()

def connection_text(data):
    if not data:
        return "Chưa xác định kết nối"
    net = data.get("network") or {}
    ws, hb = net.get("websocket"), net.get("heartbeat")
    valid = (data.get("policy_expiry") or {}).get("state") == "valid"
    if ws == "connected":
        return "Đã kết nối máy chủ"
    if ws == "auth_failed":
        return "Chưa xác thực được với máy chủ"
    if hb in ("offline", "error") or ws in ("disconnected", "stopped"):
        return ("Mất kết nối máy chủ — vẫn áp dụng quy định đã lưu"
                if valid else "Mất kết nối máy chủ")
    if ws == "connecting":
        return "Đang kết nối lại máy chủ"
    return "Đã kết nối máy chủ" if hb == "online" else "Đang kết nối máy chủ"


def group_name(group):
    return {"game": "Trò chơi", "study": "Học tập"}.get(group, "Ứng dụng")


def budget_warning(data, warned):
    import math
    day = data.get("budget_day")
    groups = data.get("app_budgets", {})
    for key, budget in groups.items():
        left = budget.get("remaining_seconds")
        if left is None or left > 15:
            warned.pop(key, None)
    key = data.get("foreground_budget")
    left = groups.get(key, {}).get("remaining_seconds")
    if (not key or left is None or not 0 < left <= 15 or data.get("is_locked")
            or data.get("is_idle") or data.get("time_state") == "blocked"):
        return "", False
    first = warned.get(key) != day or key not in warned
    warned[key] = day
    g_label = group_name(key)
    raw_app = data.get("foreground_budget_app")
    app_label = _friendly_subject(raw_app) if raw_app else g_label
    secs = math.ceil(left)
    return (
        f"{app_label} sắp hết thời gian sử dụng\n"
        f"Nhóm: {g_label}\n"
        f"Em còn {secs} giây. Hãy lưu nội dung trước khi ứng dụng đóng."
    ), first


class OpenGuardTrayUI:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.icon_ready = threading.Event()
        self.poller = AgentPoller(self.icon_ready)
        self.root.title("OpenGuard Kids")
        ico_path = register_windows_notification_identity()
        if ico_path is not None:
            try:
                self.root.iconbitmap(str(ico_path))
            except tk.TclError:
                pass
        width = min(410, self.root.winfo_screenwidth() - 20)
        height = min(660, self.root.winfo_screenheight() - 80)
        self.root.geometry(f"{width}x{height}")
        self.root.minsize(min(360, width), min(520, height))
        self.root.configure(bg=BG_MAIN)
        self.root.protocol("WM_DELETE_WINDOW", self.root.withdraw)

        self.icon_failed = threading.Event()
        self.show_window = threading.Event()
        self.quit_requested = threading.Event()

        self.current_state: dict = {}
        self.last_blocked_subject: str = ""
        self.has_pending_time_request: bool = False
        self.active_tab: str = "today"
        self._is_compact_width: bool = False
        self._icon_monitor = None
        self._notifications = None
        self._warned_groups: dict = {}
        self._open_windows: dict[str, tk.Misc] = {}
        self._dash_inflight = threading.Lock()
        self._ui_queue: queue.Queue = queue.Queue()
        self._reward_seeded: bool = False
        self._known_reward_ids: set[str] = set()
        self._notified_reward_ids: set[str] = set()

        self.total_granted_sec: int = 0
        self.remaining_sec: int = 0
        self.grace_total_sec: int = 60
        self.grace_remaining_sec: int = 0

        menu = pystray.Menu(
            pystray.MenuItem("Mở", lambda icon, item: self.show_window.set(), default=True),
            pystray.MenuItem("Thoát", lambda icon, item: self.quit_requested.set()),
        )
        self.tray_icon = pystray.Icon("openguard", make_bear_tray_icon(), "OpenGuard Kids", menu)

        self.agent_status_var = tk.StringVar(value="Đang kết nối...")
        self.quota_title_var = tk.StringVar(value="Thời gian hôm nay")
        self.quota_main_var = tk.StringVar(value="--:--")
        self.quota_sub_var = tk.StringVar(value="Đang chờ Ba/Mẹ thiết lập giờ dùng máy nhé")
        self.schedule_var = tk.StringVar(value="Chờ Ba/Mẹ thiết lập")
        self.block_icon_var = tk.StringVar(value="✓")
        self.block_title_var = tk.StringVar(value="Đang kiểm tra quy định")
        self.block_reason_var = tk.StringVar(value="Đang kết nối lại. Em chờ một chút nhé!")
        self.sync_footer_var = tk.StringVar(value="Đang kết nối với Ba/Mẹ...")

        self._build_top_header()
        body = tk.Frame(self.root, bg=BG_MAIN)
        self.viewport = view = tk.Canvas(body, width=1, height=1, bg=BG_MAIN, highlightthickness=0)
        scroll = tk.Scrollbar(body, command=view.yview)
        scroll.pack(side="right", fill="y")
        view.configure(yscrollcommand=scroll.set)
        view.pack(side="left", fill="both", expand=True)
        self.content_host = tk.Frame(view, bg=BG_MAIN)
        window = view.create_window(0, 0, anchor="nw", window=self.content_host)
        view.bind("<Configure>", lambda e: view.itemconfigure(window, width=e.width))
        self.content_host.bind("<Configure>", lambda e: view.configure(scrollregion=view.bbox("all")))
        self.root.bind("<MouseWheel>", lambda e: view.yview_scroll(-int(e.delta / 120), "units"))

        self.page_today = tk.Frame(self.content_host, bg=BG_MAIN)
        self.page_requests = tk.Frame(self.content_host, bg=BG_MAIN)
        self.page_more = tk.Frame(self.content_host, bg=BG_MAIN)

        self._build_today_page()
        self._build_requests_page()
        self._build_more_page()
        self._build_bottom_nav()
        body.pack(fill="both", expand=True, padx=10, pady=4)

        self.root.bind("<Configure>", self._on_root_resize)
        self.switch_tab("today")

    def _on_root_resize(self, event: tk.Event) -> None:
        if event.widget is not self.root:
            return
        for label in (self.block_title_lbl, self.block_reason_lbl, self.detail_label, self.footer_label):
            label.configure(wraplength=max(120, event.width - 126))
        compact = event.width < 395 or self.root.winfo_fpixels("1i") > 110
        if compact != self._is_compact_width:
            self._is_compact_width = compact
            self._apply_nav_compact(compact)

    def _apply_nav_compact(self, compact: bool) -> None:
        if not hasattr(self, "nav_buttons"):
            return
        font_sz = 8 if compact else 9
        for key, (_box, _lbl_icon, lbl_text, is_sel) in self.nav_buttons.items():
            lbl_text.configure(font=("Segoe UI", font_sz, "bold" if is_sel else "normal"))

    def _build_top_header(self) -> None:
        header = tk.Frame(self.root, bg=CARD_BG, padx=14, pady=12)
        header.pack(fill="x")

        badge = RoundedBadge(header, size=42, radius=14, bg=LIME_BTN, text="🐻", font=("Segoe UI Emoji", 18))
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
        self.status_dot_lbl = tk.Label(status_row, text="●", bg=CARD_BG, fg=AMBER_TEXT, font=("Segoe UI", 8))
        self.status_dot_lbl.pack(side="left", padx=(0, 4))
        self.status_text_lbl = tk.Label(
            status_row,
            textvariable=self.agent_status_var,
            bg=CARD_BG,
            fg=AMBER_TEXT,
            font=("Segoe UI", 9, "bold"),
        )
        self.status_text_lbl.pack(side="left")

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

        tk.Frame(self.root, bg=BORDER_COLOR, height=2).pack(fill="x")

    def _build_today_page(self) -> None:
        tk.Label(
            self.page_today,
            text="Chào bạn nhỏ! ☀️",
            bg=BG_MAIN,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 15, "bold"),
        ).pack(anchor="w", pady=(8, 12))

        self.quota_card = quota_card = RoundedCard(
            self.page_today,
            radius=20,
            bg=GREEN_SOFT,
            border_color=GREEN_BORDER,
            border_width=2,
            padx=18,
            pady=18,
        )
        quota_card.pack(fill="x", pady=(0, 14))

        self.quota_title_lbl = tk.Label(
            quota_card.inner,
            textvariable=self.quota_title_var,
            bg=GREEN_SOFT,
            fg=GREEN_DARK,
            font=("Segoe UI", 10, "bold"),
        )
        self.quota_title_lbl.pack()

        self.quota_main_lbl = tk.Label(
            quota_card.inner,
            textvariable=self.quota_main_var,
            bg=GREEN_SOFT,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 28, "bold"),
        )
        self.quota_main_lbl.pack(pady=(6, 8))

        self.grace_alert_lbl = tk.Label(
            quota_card.inner,
            text="Em hãy lưu bài ngay nhé!",
            bg=ROSE_SOFT,
            fg=ROSE_TEXT,
            font=("Segoe UI", 11, "bold"),
        )

        self.progress_bar = RoundedProgressBar(
            quota_card.inner,
            height=11,
            track_color=GREEN_TRACK,
            fill_color=GREEN_FILL,
            bg=GREEN_SOFT,
        )
        self.progress_bar.pack(fill="x", padx=8, pady=(0, 10))

        self.detail_label = tk.Label(
            quota_card.inner,
            wraplength=290, textvariable=self.quota_sub_var,
            bg=GREEN_SOFT,
            fg=GREEN_DARK,
            font=("Segoe UI", 10),
            justify="center",
        )
        self.detail_label.pack(fill="x")
        self.ask_time = tk.Button(
            quota_card.inner,
            text="Xin thêm thời gian",
            font=("Segoe UI", 10, "bold"),
            bg=ROSE_TEXT,
            fg="#FFFFFF",
            activebackground="#991B1B",
            activeforeground="#FFFFFF",
            highlightthickness=0,
            relief="flat",
            bd=0,
            padx=16,
            pady=7,
            cursor="hand2",
            command=lambda: self.open_request_dialog("time_extension"),
        )
        # UX-08: Bo góc mềm cho nút chờ Ba/Mẹ duyệt (trạng thái disabled)
        self.pending_badge = RoundedCard(
            quota_card.inner,
            radius=12,
            bg="#E2E5DC",
            border_color="#CBD2C3",
            border_width=1,
            padx=16,
            pady=7,
        )
        tk.Label(
            self.pending_badge.inner,
            text="Đang chờ Ba/Mẹ duyệt",
            font=("Segoe UI", 10, "bold"),
            bg="#E2E5DC",
            fg=TEXT_MUTED,
        ).pack()

        # UX-09 + UX-01: Dòng trạng thái kết nối máy chủ riêng biệt & cảnh báo ngân sách 15s
        self.server_line = tk.Label(
            self.page_today,
            text="Chưa xác định kết nối",
            bg=BG_MAIN,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        )
        self.server_line.pack(fill="x", pady=(0, 4))
        self.budget_alert = tk.Label(
            self.page_today,
            text="",
            bg=AMBER_SOFT,
            fg=AMBER_TEXT,
            font=("Segoe UI", 9, "bold"),
            wraplength=330,
            justify="left",
            padx=12,
            pady=8,
            highlightbackground=AMBER_BORDER,
            highlightthickness=1,
        )

        sched_card = RoundedCard(
            self.page_today,
            radius=18,
            bg=CARD_BG,
            border_color=BORDER_COLOR,
            border_width=2,
            padx=14,
            pady=12,
            cursor="hand2",
        )
        sched_card.pack(fill="x", pady=(0, 12))

        sched_badge = RoundedBadge(sched_card.inner, size=38, radius=12, bg=BLUE_SOFT, text="🗓", fg=BLUE_TEXT, font=("Segoe UI Emoji", 14))
        sched_badge.pack(side="left", padx=(0, 10))
        sched_text = tk.Frame(sched_card.inner, bg=CARD_BG)
        sched_text.pack(side="left")
        tk.Label(sched_text, text="Khung giờ được dùng máy", bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 9)).pack(
            anchor="w"
        )
        tk.Label(
            sched_text,
            textvariable=self.schedule_var, wraplength=200, justify="left",
            bg=CARD_BG,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 11, "bold"),
        ).pack(anchor="w")
        tk.Label(sched_card.inner, text="›", bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 16)).pack(side="right")
        sched_card.bind_click(lambda e: self.switch_tab("more"))

        self.block_card = RoundedCard(
            self.page_today,
            radius=18,
            bg=CARD_BG,
            border_color=BORDER_COLOR,
            border_width=2,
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
            text="Nhờ Ba/Mẹ xem lại →",
            bg=AMBER_SOFT,
            fg=AMBER_TEXT,
            font=("Segoe UI", 10, "bold"),
            cursor="hand2",
        )
        self.review_link.bind(
            "<Button-1>",
            lambda e: self._review_block(),
        )

        # UX-04: Hiển thị thẻ Nhiệm vụ thưởng giờ trực tiếp trên tab Hôm nay
        self._completing_rewards: set[str] = set()
        self.today_reward_card = RoundedCard(
            self.page_today,
            radius=18,
            bg=CARD_BG,
            border_color=BORDER_COLOR,
            border_width=2,
            padx=14,
            pady=12,
        )
        self.today_reward_card.pack(fill="x", pady=(12, 0))

        rw_head = tk.Frame(self.today_reward_card.inner, bg=CARD_BG)
        rw_head.pack(fill="x", pady=(0, 8))
        tk.Label(
            rw_head,
            text="🎁 Nhiệm vụ thưởng giờ",
            bg=CARD_BG,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 11, "bold"),
        ).pack(side="left")
        self.today_reward_all_link = tk.Label(
            rw_head,
            text="Xem tất cả ›",
            bg=CARD_BG,
            fg=BLUE_TEXT,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        )
        self.today_reward_all_link.pack(side="right")
        self.today_reward_all_link.bind("<Button-1>", lambda _e: self.show_rewards())

        self.today_rewards_container = tk.Frame(self.today_reward_card.inner, bg=CARD_BG)
        self.today_rewards_container.pack(fill="x")
        self._render_today_rewards([])

    def _set_block_banner(self, block_info: dict | None) -> None:
        if isinstance(block_info, dict) and block_info.get("reason"):
            raw_subject = str(block_info.get("subject") or "").strip()
            display_subject = str(block_info.get("display_name") or "").strip() or _friendly_subject(raw_subject)
            detected_fn = str(block_info.get("detected_filename") or "").strip()
            rename_detected = bool(block_info.get("rename_detected"))
            rename_note = (
                f"\nTên file phát hiện: {detected_fn}\nPhát hiện đổi tên · SHA-256 trùng khớp"
                if rename_detected and detected_fn else ""
            )
            reason = _reason_text(block_info.get("reason"))
            actor = _friendly_actor(block_info.get("set_by"))
            self.last_blocked_subject = raw_subject
            self._budget_target = None

            self.block_card.set_palette(bg=AMBER_SOFT, border_color="#F6E2B8")
            self.block_top_line.configure(bg=AMBER_SOFT)
            self.block_icon_var.set("ⓘ")
            self.block_icon_lbl.configure(bg=AMBER_SOFT, fg=AMBER_TEXT)
            if block_info.get("source") == "time":
                self.block_title_var.set("Giới hạn thời gian")
                self.block_reason_var.set(f"Lý do: {reason}.")
                self.review_link.pack_forget()
            else:
                if block_info.get("blocked_reason") == "app_budget_exhausted":
                    parts = str(block_info.get("rule_id") or "").split(":")
                    group = parts[1] if len(parts) > 1 else None
                    if group in ("study", "game"):
                        self._budget_target = "budget_" + group
                    usage = self.current_state.get("app_budgets", {}).get(group, {})
                    used, cap = usage.get("used_seconds"), usage.get("limit_seconds")
                    amount = (
                        f" · Đã dùng {int(used) // 60} phút {int(used) % 60} giây / {int(cap) // 60} phút"
                        if used is not None and cap is not None else ""
                    )
                    self.block_title_var.set(f"{display_subject} đã hết thời gian sử dụng")
                    self.block_reason_var.set(f"Nhóm: {group_name(group)}{amount}\nĐã hết hạn mức nhóm do {actor} đặt.{rename_note}")
                elif block_info.get("blocked_reason") in ("dns_blacklist", "dns_dataset"):
                    self.block_title_var.set(f"Đã chặn kết nối tới {display_subject}")
                    self.block_reason_var.set(f"Lý do: {reason}.\nNgười đặt: {actor}")
                else:
                    self.block_title_var.set(f"{display_subject} chưa được phép")
                    self.block_reason_var.set(f"Lý do: {reason}.\nNgười đặt: {actor}{rename_note}")
                self.review_link.configure(text="Xin thêm thời gian cho nhóm →" if self._budget_target else "Nhờ Ba/Mẹ xem lại →")
                if not self.review_link.winfo_ismapped():
                    self.review_link.pack(anchor="w", pady=(6, 0))
            self.block_title_lbl.configure(bg=AMBER_SOFT)
            self.block_reason_lbl.configure(bg=AMBER_SOFT)
        else:
            self.last_blocked_subject = ""
            self._budget_target = None
            self.block_card.set_palette(bg=CARD_BG, border_color=BORDER_COLOR)
            self.block_top_line.configure(bg=CARD_BG)
            online = bool(self.current_state)
            self.block_icon_var.set("✓" if online else "?")
            self.block_icon_lbl.configure(bg=CARD_BG, fg=GREEN_DARK if online else TEXT_MUTED)
            self.block_title_var.set("Mọi thứ đang sẵn sàng!" if online else "Đang kiểm tra quy định")
            self.block_title_lbl.configure(bg=CARD_BG)
            self.block_reason_var.set(
                "Chưa có trang web hay ứng dụng nào bị chặn gần đây."
                if online
                else "Đang kết nối lại. Em chờ một chút nhé!"
            )
            self.block_reason_lbl.configure(bg=CARD_BG)
            self.review_link.pack_forget()

    def _build_requests_page(self) -> None:
        tk.Label(
            self.page_requests,
            text="Nhắn gửi Ba/Mẹ 💌",
            bg=BG_MAIN,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 15, "bold"),
        ).pack(anchor="w", pady=(8, 12))

        btn_ext = RoundedCard(
            self.page_requests,
            radius=18,
            bg=BLUE_SOFT,
            border_color=BLUE_BORDER,
            border_width=2,
            padx=16,
            pady=13,
            cursor="hand2",
        )
        btn_ext.pack(fill="x", pady=(0, 10))
        self.btn_ext = btn_ext
        self.btn_ext_lbl = tk.Label(
            btn_ext.inner,
            text="🕒  Xin thêm thời gian",
            bg=BLUE_SOFT,
            fg=BLUE_TEXT,
            font=("Segoe UI", 11, "bold"),
        )
        self.btn_ext_lbl.pack(side="left")
        self.btn_ext_arrow = tk.Label(btn_ext.inner, text="›", bg=BLUE_SOFT, fg=BLUE_TEXT, font=("Segoe UI", 14, "bold"))
        self.btn_ext_arrow.pack(side="right")
        btn_ext.bind_click(lambda e: self.open_request_dialog("time_extension"))

        btn_fp = RoundedCard(
            self.page_requests,
            radius=18,
            bg=PURPLE_SOFT,
            border_color=PURPLE_BORDER,
            border_width=2,
            padx=16,
            pady=13,
            cursor="hand2",
        )
        btn_fp.pack(fill="x", pady=(0, 16))
        fp_icon = RoundedBadge(btn_fp.inner, size=24, radius=8, bg=PURPLE_SOFT, fg=PURPLE_TEXT, kind="shield")
        fp_icon.pack(side="left", padx=(0, 8))
        tk.Label(
            btn_fp.inner,
            text="Báo trang bị chặn nhầm",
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
            text="Lời nhắn gần đây của em",
            bg=BG_MAIN,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 12, "bold"),
        ).pack(anchor="w", pady=(0, 8))

        self.recent_req_container = tk.Frame(self.page_requests, bg=BG_MAIN)
        self.recent_req_container.pack(fill="both", expand=True)
        self._render_recent_requests([])

    def _sync_time_request_buttons(self) -> None:
        pending = bool(getattr(self, "has_pending_time_request", False))
        ask_time = getattr(self, "ask_time", None)
        if ask_time is not None:
            if pending:
                ask_time.configure(
                    text="Đang chờ Ba/Mẹ duyệt",
                    state="disabled",
                    bg="#64748B",
                    fg="#FFFFFF",
                    disabledforeground="#FFFFFF",
                    cursor="",
                )
            else:
                ask_time.configure(
                    text="Xin thêm thời gian",
                    state="normal",
                    bg=ROSE_TEXT,
                    fg="#FFFFFF",
                    activebackground="#991B1B",
                    activeforeground="#FFFFFF",
                    cursor="hand2",
                )
            if (getattr(self, "current_state", None) or {}).get("time_state") in ("grace", "blocked"):
                badge = getattr(self, "pending_badge", None)
                if badge is not None:
                    if pending:
                        ask_time.pack_forget()
                        badge.pack(pady=(10, 0))
                    else:
                        badge.pack_forget()
                        ask_time.pack(pady=(10, 0))
        btn_ext = getattr(self, "btn_ext", None)
        btn_ext_lbl = getattr(self, "btn_ext_lbl", None)
        btn_ext_arrow = getattr(self, "btn_ext_arrow", None)
        if btn_ext is not None and btn_ext_lbl is not None and btn_ext_arrow is not None:
            if pending:
                btn_ext.set_palette(bg=AMBER_SOFT, border_color=AMBER_BORDER)
                btn_ext_lbl.configure(text="🕒  Đang chờ Ba/Mẹ duyệt", bg=AMBER_SOFT, fg=AMBER_TEXT)
                btn_ext_arrow.configure(text="⏳", bg=AMBER_SOFT, fg=AMBER_TEXT)
            else:
                btn_ext.set_palette(bg=BLUE_SOFT, border_color=BLUE_BORDER)
                btn_ext_lbl.configure(text="🕒  Xin thêm thời gian", bg=BLUE_SOFT, fg=BLUE_TEXT)
                btn_ext_arrow.configure(text="›", bg=BLUE_SOFT, fg=BLUE_TEXT)

    def _render_recent_requests(self, requests: list[dict], *, has_pending_extra_time: bool | None = None) -> None:
        if has_pending_extra_time is not None:
            self.has_pending_time_request = bool(has_pending_extra_time)
        else:
            self.has_pending_time_request = any(
                item.get("kind") == "time_extension"
                and str(item.get("status", "")).lower() in ("pending", "đang chờ", "đang chờ duyệt")
                for item in requests
            )
        self._sync_time_request_buttons()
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
            if status_raw in ("approved", "accepted", "đã duyệt", "đã được duyệt"):
                card_bg, border_c, badge_fg, badge_text = GREEN_SOFT, GREEN_BORDER, GREEN_DARK, "Đã được duyệt"
            elif status_raw in ("rejected", "denied", "chưa được duyệt", "không được duyệt", "từ chối"):
                card_bg, border_c, badge_fg, badge_text = ROSE_SOFT, PURPLE_BORDER, ROSE_TEXT, "Không được duyệt"
            else:
                card_bg, border_c, badge_fg, badge_text = AMBER_SOFT, AMBER_BORDER, AMBER_TEXT, "Đang chờ duyệt"

            kind = item.get("kind", "time_extension")
            mins = item.get("minutes", 15)
            subj = item.get("subject", "")
            title = f"Xin thêm {mins} phút" if kind == "time_extension" else f"Báo chặn nhầm · {subj}"
            if kind == "time_extension" and subj in ("budget_study", "budget_game"):
                title += " · " + group_name(subj[7:])
            sub_time = item.get("display_created_at") or format_timestamp(item.get("created_at"))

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
            text="Góc nhỏ của em 🌼",
            bg=BG_MAIN,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 15, "bold"),
        ).pack(anchor="w", pady=(8, 12))

        items = [
            ("🗓", GREEN_SOFT, GREEN_DARK, "text", "Lịch dùng máy", "Khi nào em được mở máy hôm nay?", self._show_schedule_info),
            ("📊", BLUE_SOFT, BLUE_TEXT, "text", "Hoạt động của em", "Xem hôm nay em đã dùng máy bao lâu", self._show_activity_info),
            ("📝", AMBER_SOFT, AMBER_TEXT, "text", "Thay đổi từ Ba/Mẹ", "Xem quy định Ba/Mẹ vừa cập nhật", self._show_audit_info),
            ("🛡️", PURPLE_SOFT, PURPLE_TEXT, "shield", "Ứng dụng giữ gì cho em?", "Xem ứng dụng nhớ và không nhớ những gì", self._show_privacy_info),
        ]

        for icon_char, icon_bg, icon_fg, badge_kind, title, subtitle, handler in items:
            card = RoundedCard(
                self.page_more,
                radius=18,
                bg=CARD_BG,
                border_color=BORDER_COLOR,
                border_width=2,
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
                text="Tiện ích thêm",
                bg=BG_MAIN,
                fg=TEXT_MUTED,
                font=("Segoe UI", 9, "bold"),
            ).pack(anchor="w", pady=(8, 6))

            opt_row = tk.Frame(self.page_more, bg=BG_MAIN)
            opt_row.pack(fill="x", pady=(0, 6))
            opt_row.columnconfigure((0, 1, 2), weight=1, uniform="opt_col")

            opt_specs = [
                ("Nhóm ứng dụng", BLUE_SOFT, BLUE_TEXT, open_app_budget_sheet, 0),
                ("Thưởng giờ", GREEN_SOFT, GREEN_DARK, open_reward_sheet, 1),
                ("Bảo mật", PURPLE_SOFT, PURPLE_TEXT, open_totp_sheet, 2),
            ]
            for label_txt, bg_c, fg_c, fn, col_i in opt_specs:
                if not callable(fn):
                    continue
                chip = RoundedCard(
                    opt_row,
                    radius=12,
                    bg=bg_c,
                    border_color=BORDER_COLOR,
                    border_width=1,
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
        self.footer_label = tk.Label(
            self.page_more,
            wraplength=280, textvariable=self.sync_footer_var,
            bg=BG_MAIN,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9),
        )
        self.footer_label.pack(pady=(8, 0))

    def _build_bottom_nav(self) -> None:
        tk.Frame(self.root, bg=BORDER_COLOR, height=2).pack(fill="x", side="bottom")
        nav_wrap = tk.Frame(self.root, bg=CARD_BG, padx=8, pady=7)
        nav_wrap.pack(fill="x", side="bottom")
        nav_wrap.columnconfigure((0, 1, 2), weight=1, uniform="nav_col")
        nav_wrap.rowconfigure(0, minsize=56)

        self.nav_buttons: dict[str, tuple[RoundedCard, tk.Label, tk.Label, bool]] = {}
        tabs_meta = [
            ("today", "🏠", "Hôm nay", 0),
            ("requests", "💌", "Gửi Ba/Mẹ", 1),
            ("more", "🌼", "Góc của em", 2),
        ]

        for key, icon_txt, label_txt, col_idx in tabs_meta:
            box = RoundedCard(
                nav_wrap,
                radius=14,
                bg=CARD_BG,
                border_color=CARD_BG,
                border_width=0,
                padx=4,
                pady=6,
                cursor="hand2",
            )
            box.grid(row=0, column=col_idx, sticky="nsew", padx=4)
            lbl_icon = tk.Label(box.inner, text=icon_txt, bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI Emoji", 12))
            lbl_icon.pack(expand=True)
            lbl_text = tk.Label(box.inner, text=label_txt, bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 9))
            lbl_text.pack(pady=(2, 0))
            self.nav_buttons[key] = (box, lbl_icon, lbl_text, False)

            box.bind_click(lambda e, k=key: self.switch_tab(k))

    def switch_tab(self, tab_key: str) -> None:
        self.viewport.yview_moveto(0)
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
            bg = BLUE_SOFT if is_selected else CARD_BG
            fg = BLUE_TEXT if is_selected else TEXT_MUTED
            box.set_palette(
                bg=bg,
                border_color=BLUE_BORDER if is_selected else CARD_BG,
                border_width=2 if is_selected else 0,
            )
            lbl_icon.configure(bg=bg, fg=fg)
            lbl_text.configure(bg=bg, fg=fg, font=("Segoe UI", font_sz, "bold" if is_selected else "normal"))
            self.nav_buttons[key] = (box, lbl_icon, lbl_text, is_selected)

    def _open_single_window(self, key: str, factory):
        """UX-02: Single-instance child window registry per functional view."""
        windows = getattr(self, "_open_windows", None)
        if windows is None:
            windows = {}
            self._open_windows = windows
        existing = windows.get(key)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    existing.focus_force()
                    return existing
            except tk.TclError:
                pass
            windows.pop(key, None)
        win = factory()
        if win is not None:
            windows[key] = win
            def _cleanup(event, k=key, w=win):
                if event.widget is w and windows.get(k) is w:
                    windows.pop(k, None)
            win.bind("<Destroy>", _cleanup, add="+")
        return win

    def _review_block(self):
        if getattr(self, "_budget_target", None):
            self.open_request_dialog("time_extension", default_subject=self._budget_target)
        else:
            self.open_request_dialog("false_positive", default_subject=self.last_blocked_subject)

    def open_request_dialog(self, kind: str, default_subject: str = "") -> None:
        if kind == "time_extension" and getattr(self, "has_pending_time_request", False):
            return

        existing = getattr(self, "_open_windows", {}).get("request")
        scope = default_subject if kind == "time_extension" and default_subject in ("budget_game", "budget_study") else None
        if existing is not None and existing.winfo_exists() and (
                existing.budget_target != scope or existing.current_kind != kind):
            existing.lift()
            messagebox.showinfo("Yêu cầu đang mở", "Em hãy gửi hoặc đóng yêu cầu đang mở trước khi đổi loại.", parent=existing)
            return
        dialog_ref: list[RequestDialog] = []

        def _after_submit() -> None:
            submitted_kind = dialog_ref[0].current_kind if dialog_ref else kind
            if submitted_kind == "time_extension":
                self.has_pending_time_request = True
                self._sync_time_request_buttons()
            self.refresh_dashboard()

        def _build() -> RequestDialog:
            dlg = RequestDialog(
                self.root,
                default_kind=kind,
                default_subject=default_subject,
                on_done=_after_submit,
                time_request_pending=getattr(self, "has_pending_time_request", False),
            )
            dialog_ref.append(dlg)
            return dlg

        self._open_single_window("request", _build)

    def _show_schedule_info(self) -> None:
        self._open_single_window(
            "schedule",
            lambda: DetailSheetWindow(
                self.root,
                title="Lịch dùng máy của em",
                accent_bg=GREEN_SOFT,
                accent_fg=GREEN_DARK,
                sections=[
                    ("Khung giờ hiện tại", f"{self.schedule_var.get()}"),
                    ("Cách hoạt động", "Ba/Mẹ là người đặt giờ mở máy để em cân bằng giữa học tập, vui chơi và nghỉ ngơi. Nếu cần thêm giờ làm bài, em có thể gửi lời nhắn cho Ba/Mẹ nhé!"),
                ],
            ),
        )

    def _show_activity_info(self) -> None:
        self._open_single_window("report", lambda: T12ReportWindow(self.root))

    def _show_audit_info(self) -> None:
        self._open_single_window("audit", lambda: T12ReportWindow(self.root, audit_only=True))

    def _show_privacy_info(self) -> None:
        self._open_single_window(
            "privacy",
            lambda: DetailSheetWindow(
                self.root,
                title="Ứng dụng giữ gì cho em?",
                accent_bg=PURPLE_SOFT,
                accent_fg=PURPLE_TEXT,
                sections=[
                    (
                        "Ứng dụng chỉ nhớ những điều cơ bản",
                        "Tên ứng dụng em mở, tên trang web chính và số phút em đã dùng máy để tính thời gian cho em.",
                    ),
                    (
                        "Những điều KHÔNG BAO GIỜ bị ghi lại",
                        "Ứng dụng tuyệt đối không đọc tin nhắn, không ghi chữ em gõ trên bàn phím, không lưu từng trang nhỏ em xem và không bao giờ chụp màn hình của em.",
                    ),
                    (
                        "Luôn mở khi em cần giúp đỡ",
                        "Trang học tập của trường, Tổng đài bảo vệ trẻ em 111 và các số khẩn cấp luôn được phép truy cập.",
                    ),
                ],
            ),
        )

    def _set_header_tone(self, fg: str) -> None:
        dot = getattr(self, "status_dot_lbl", None)
        txt = getattr(self, "status_text_lbl", None)
        if dot is not None:
            dot.configure(fg=fg)
        if txt is not None:
            txt.configure(fg=fg)

    def _render_quota_display(self) -> None:
        quota_card = getattr(self, "quota_card", None)
        quota_title_var = getattr(self, "quota_title_var", None)
        quota_title_lbl = getattr(self, "quota_title_lbl", None)
        quota_main_lbl = getattr(self, "quota_main_lbl", None)
        detail_label = getattr(self, "detail_label", None)
        grace_alert = getattr(self, "grace_alert_lbl", None)

        def apply_card(bg: str, border: str, bw: int, title_fg: str, main_fg: str, sub_fg: str,
                       track: str, fill: str, main_font_size: int = 26) -> None:
            if quota_card is None:
                return
            quota_card.set_palette(bg=bg, border_color=border, border_width=bw)
            if quota_title_lbl is not None:
                quota_title_lbl.configure(bg=bg, fg=title_fg)
            if quota_main_lbl is not None:
                quota_main_lbl.configure(bg=bg, fg=main_fg, font=("Segoe UI", main_font_size, "bold"))
            if detail_label is not None:
                detail_label.configure(bg=bg, fg=sub_fg)
            if grace_alert is not None:
                grace_alert.configure(bg=bg, fg=ROSE_TEXT)
            self.progress_bar.configure(bg=bg)
            self.progress_bar.track_color = track
            self.progress_bar.fill_color = fill

        if not self.current_state:
            if quota_title_var is not None:
                quota_title_var.set("Thời gian hôm nay")
            if grace_alert is not None:
                grace_alert.pack_forget()
            self.quota_main_var.set("--:--")
            self.quota_sub_var.set("Đang kết nối lại. Em chờ một chút nhé!")
            apply_card(CARD_BG, BORDER_COLOR, 1, TEXT_MUTED, TEXT_MUTED, TEXT_MUTED, "#E2E8F0", TEXT_MUTED, 26)
            self._set_header_tone(AMBER_TEXT)
            self.progress_bar.set_progress(0)
            self.ask_time.pack_forget()
            return

        state = self.current_state["time_state"]
        status, detail = agent_status_text({**self.current_state, "remaining_seconds": self.remaining_sec})

        if state == "grace":
            grace_sec = max(0, int(getattr(self, "grace_remaining_sec", self.current_state.get("grace_remaining_seconds", 0))))
            grace_total = max(1, int(getattr(self, "grace_total_sec", max(60, grace_sec))))
            if quota_title_var is not None:
                quota_title_var.set("Thời gian ân hạn")
            g_mins, g_secs = divmod(grace_sec, 60)
            self.quota_main_var.set(f"{g_mins:02d}:{g_secs:02d}")
            apply_card(ROSE_SOFT, "#FCA5A5", 2, ROSE_TEXT, ROSE_TEXT, "#7F1D1D", "#FECACA", ROSE_TEXT, 32)
            self._set_header_tone(ROSE_TEXT)
            if grace_alert is not None and not grace_alert.winfo_ismapped():
                grace_alert.pack(before=self.progress_bar, pady=(0, 8))
            detail = (
                f"Đã hết giờ! Em còn {grace_sec} giây để lưu bài.\n"
                "Máy sẽ tự động khóa khi hết thời gian ân hạn."
            )
            self._sync_time_request_buttons()
            if getattr(self, "pending_badge", None) and self.has_pending_time_request:
                self.ask_time.pack_forget()
                self.pending_badge.pack(pady=(10, 0))
            else:
                if getattr(self, "pending_badge", None):
                    self.pending_badge.pack_forget()
                self.ask_time.pack(pady=(10, 0))
            ratio = min(1.0, grace_sec / grace_total)
        elif state == "blocked":
            if quota_title_var is not None:
                quota_title_var.set("Thời gian hôm nay")
            if grace_alert is not None:
                grace_alert.pack_forget()
            mins, secs = divmod(self.remaining_sec, 60)
            self.quota_main_var.set(f"{mins:02d}:{secs:02d}")
            apply_card(ROSE_SOFT, "#F5C6C6", 1, ROSE_TEXT, ROSE_TEXT, "#7F1D1D", "#FECACA", ROSE_TEXT, 26)
            self._set_header_tone(ROSE_TEXT)
            detail = _reason_text(self.current_state.get("blocked_reason")) + "."
            if self.current_state.get("is_locked"):
                detail += "\nMàn hình đang khóa."
            else:
                detail += "\nMáy sẽ khóa ngay để em nghỉ ngơi nhé."
            self._sync_time_request_buttons()
            if getattr(self, "pending_badge", None) and self.has_pending_time_request:
                self.ask_time.pack_forget()
                self.pending_badge.pack(pady=(10, 0))
            else:
                if getattr(self, "pending_badge", None):
                    self.pending_badge.pack_forget()
                self.ask_time.pack(pady=(10, 0))
            ratio = 0.0
        else:
            if quota_title_var is not None:
                quota_title_var.set("Thời gian hôm nay")
            if grace_alert is not None:
                grace_alert.pack_forget()
            mins, secs = divmod(self.remaining_sec, 60)
            self.quota_main_var.set(f"{mins:02d}:{secs:02d}")
            if getattr(self, "pending_badge", None):
                self.pending_badge.pack_forget()
            self.ask_time.pack_forget()
            ratio = self.remaining_sec / self.total_granted_sec if self.total_granted_sec else 0.0
            if 0 < self.remaining_sec <= 600:
                apply_card(AMBER_SOFT, AMBER_BORDER, 2, AMBER_TEXT, AMBER_TEXT, "#8A4F08", "#FDE68A", AMBER_TEXT, 26)
                self._set_header_tone(AMBER_TEXT)
            else:
                apply_card(GREEN_SOFT, GREEN_BORDER, 2, GREEN_DARK, TEXT_PRIMARY, GREEN_DARK, GREEN_TRACK, GREEN_FILL, 28)
                self._set_header_tone(AMBER_TEXT if self.current_state.get("is_idle") else GREEN_DARK)

        self.quota_sub_var.set(detail)
        self.sync_footer_var.set(status)
        self.progress_bar.set_progress(min(1.0, ratio))

    def _poll_loop(self) -> None:
        self.refresh_dashboard()
        self.root.after(10000, self._poll_loop)

    def _render_today_rewards(self, tasks: list[dict]) -> None:
        container = getattr(self, "today_rewards_container", None)
        if container is None:
            return
        for child in container.winfo_children():
            child.destroy()

        if not tasks:
            tk.Label(
                container,
                text="Chưa có nhiệm vụ mới từ Ba/Mẹ.",
                bg=CARD_BG,
                fg=TEXT_MUTED,
                font=("Segoe UI", 9),
                anchor="w",
            ).pack(fill="x")
            return

        state_map = {
            "pending": ("Chờ em hoàn thành", AMBER_SOFT, AMBER_TEXT),
            "submitted": ("Đang chờ Ba/Mẹ duyệt", BLUE_SOFT, BLUE_TEXT),
            "approved": ("Đã duyệt · chờ cộng giờ", GREEN_SOFT, GREEN_DARK),
            "acked": ("Đã cộng thưởng", GREEN_SOFT, GREEN_DARK),
            "failed": ("Chưa xác nhận được thưởng", ROSE_SOFT, ROSE_TEXT),
        }
        completing = getattr(self, "_completing_rewards", set())
        for task in tasks[:3]:
            tid = str(task.get("id", ""))
            status = str(task.get("status", "pending")).lower()
            st_text, st_bg, st_fg = state_map.get(status, (status, BG_MAIN, TEXT_MUTED))

            row = tk.Frame(container, bg=BG_MAIN, padx=10, pady=8, highlightbackground=BORDER_COLOR, highlightthickness=1)
            row.pack(fill="x", pady=(0, 6))

            top = tk.Frame(row, bg=BG_MAIN)
            top.pack(fill="x")
            tk.Label(
                top,
                text=str(task.get("title", "Nhiệm vụ")),
                bg=BG_MAIN,
                fg=TEXT_PRIMARY,
                font=("Segoe UI", 9, "bold"),
                wraplength=195,
                justify="left",
            ).pack(side="left", anchor="w")
            tk.Label(
                top,
                text=f"+{int(task.get('reward_min', 15))} phút",
                bg=BG_MAIN,
                fg=GREEN_DARK,
                font=("Segoe UI", 9, "bold"),
            ).pack(side="right")

            bottom = tk.Frame(row, bg=BG_MAIN)
            bottom.pack(fill="x", pady=(4, 0))
            tk.Label(bottom, text=st_text, bg=st_bg, fg=st_fg, font=("Segoe UI", 8, "bold"), padx=6, pady=2).pack(side="left")

            if status == "pending" and tid:
                busy = tid in completing
                btn = tk.Button(
                    bottom,
                    text="Đang gửi..." if busy else "Báo đã xong ✓",
                    state="disabled" if busy else "normal",
                    bg=LIME_BTN,
                    fg=TEXT_PRIMARY,
                    activebackground=LIME_BTN_ACTIVE,
                    activeforeground=TEXT_PRIMARY,
                    disabledforeground=TEXT_MUTED,
                    relief="flat",
                    bd=0,
                    padx=11,
                    pady=4,
                    font=("Segoe UI", 8, "bold"),
                    cursor="" if busy else "hand2",
                    command=lambda task_id=tid: self._complete_reward_from_today(task_id),
                )
                btn.pack(side="right")

    def _complete_reward_from_today(self, task_id: str) -> None:
        completing = getattr(self, "_completing_rewards", None)
        if completing is None:
            self._completing_rewards = completing = set()
        if task_id in completing:
            return
        completing.add(task_id)
        try:
            self.complete_reward(task_id)
        finally:
            completing.discard(task_id)

    def _handle_new_reward_notifications(self, tasks: list[dict]) -> None:
        """UX-03: Notify once per newly arrived pending reward task (never spam on reconnect)."""
        pending_tasks = [t for t in tasks if isinstance(t, dict) and str(t.get("status", "")).lower() == "pending" and t.get("id")]
        current_ids = {str(t["id"]) for t in pending_tasks}
        if not self._reward_seeded:
            self._known_reward_ids.update(current_ids)
            self._notified_reward_ids.update(current_ids)
            self._reward_seeded = True
            return
        for task in pending_tasks:
            tid = str(task["id"])
            if tid in self._notified_reward_ids:
                continue
            self._notified_reward_ids.add(tid)
            self._known_reward_ids.add(tid)
            title = str(task.get("title") or "Nhiệm vụ mới")
            mins = int(task.get("reward_min") or 15)
            self._notify_async(
                f"{title} (+{mins} phút thưởng)\nMở OpenGuard Kids để xem và báo hoàn thành nhé!",
                "Nhiệm vụ thưởng giờ mới",
                "reward",
            )

    def _refresh_today_rewards(self) -> None:
        if not hasattr(self, "today_rewards_container"):
            return
        response, _ = send_command("get_rewards")
        if response and response.get("ok"):
            data = response.get("data") or {}
            tasks = data.get("reward_tasks") if isinstance(data, dict) else []
            if isinstance(tasks, list):
                self._render_today_rewards(tasks)
                self._handle_new_reward_notifications(tasks)

    def refresh_dashboard(self) -> None:
        """BUG-01: Run slow dashboard IPC fetches off the Tk main thread."""
        inflight = getattr(self, "_dash_inflight", None)
        if inflight is None:
            # Support lightweight tests constructing OpenGuardTrayUI.__new__(...).
            req_res, _ = send_command("get_requests")
            if req_res and req_res.get("ok") and isinstance(req_res.get("data"), dict):
                self._render_recent_requests(
                    request_rows(req_res["data"].get("items", []), req_res["data"].get("timezone", DEFAULT_TIMEZONE)),
                    has_pending_extra_time=req_res["data"].get("has_pending_extra_time"),
                )
            else:
                self.sync_footer_var.set("Chưa kết nối Dashboard · Đang chờ đồng bộ")
            self._refresh_today_rewards()
            return
        if not inflight.acquire(blocking=False):
            return

        def worker():
            req_res = None
            rw_res = None
            try:
                req_res, _ = send_command("get_requests")
                if hasattr(self, "today_rewards_container"):
                    rw_res, _ = send_command("get_rewards")
            finally:
                inflight.release()

            def apply():
                if self.quit_requested.is_set():
                    return
                if req_res and req_res.get("ok") and isinstance(req_res.get("data"), dict):
                    self._render_recent_requests(
                        request_rows(req_res["data"].get("items", []), req_res["data"].get("timezone", DEFAULT_TIMEZONE)),
                        has_pending_extra_time=req_res["data"].get("has_pending_extra_time"),
                    )
                else:
                    self.sync_footer_var.set("Chưa kết nối Dashboard · Đang chờ đồng bộ")
                if rw_res and rw_res.get("ok") and isinstance(rw_res.get("data"), dict):
                    tasks = rw_res["data"].get("reward_tasks")
                    if isinstance(tasks, list):
                        self._render_today_rewards(tasks)
                        self._handle_new_reward_notifications(tasks)

            self._ui_queue.put(apply)

        threading.Thread(target=worker, name="Tray-dashboard-sync", daemon=True).start()

    def show_rewards(self):
        existing = self._open_windows.get("rewards")
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    existing.focus_force()
                    return existing
            except tk.TclError:
                pass
            self._open_windows.pop("rewards", None)
        response, _ = send_command("get_rewards")
        if not response or not response.get("ok"):
            messagebox.showwarning("Thưởng giờ", "Chưa tải được nhiệm vụ từ máy chủ.")
            return None
        return self._open_single_window(
            "rewards",
            lambda: open_reward_sheet(self.root, response["data"], self.complete_reward),
        )

    def complete_reward(self, task_id: str, evidence: dict | list[dict] | None = None):
        payload: dict[str, object] = {"task_id": task_id}
        if isinstance(evidence, list) and evidence:
            payload["evidences"] = evidence
        elif isinstance(evidence, dict) and evidence:
            payload["evidence"] = evidence
        response, _ = send_command("complete_reward", payload=payload)
        if response and response.get("ok"):
            messagebox.showinfo("Thưởng giờ", "Đã gửi báo cáo hoàn thành tới Ba/Mẹ.")
            self.refresh_dashboard()
            return True
        err_detail = (response.get("error") or {}).get("detail") if isinstance(response, dict) else None
        messagebox.showwarning("Thưởng giờ", err_detail or "Chưa xác nhận được. Hãy tải lại nhiệm vụ.")
        return False

    def refresh_agent_status(self) -> None:
        response, _ = self.poller.latest()
        if (not response or not response.get("ok") or not isinstance(response.get("data"), dict)
                or (response["data"].get("activity_source") == "tray" and not response["data"].get("tray_report_ready"))):
            if self.current_state:
                self.current_state = {}
                self.remaining_sec = self.total_granted_sec = 0
                self.grace_remaining_sec = 0
                self._render_quota_display()
                self._set_block_banner(None)
                self._render_recent_requests([])
                if hasattr(self, "today_rewards_container"):
                    self._render_today_rewards([])
                self.has_pending_time_request = False
                self._sync_time_request_buttons()
                self.schedule_var.set("Chờ kết nối")
                for window in self.root.winfo_children():
                    if isinstance(window, tk.Toplevel):
                        window.destroy()
            if getattr(self, "server_line", None):
                self.server_line.configure(text=connection_text(None), fg=TEXT_MUTED)
                self.budget_alert.pack_forget()
            self.agent_status_var.set("Đang chờ Agent")
            self.sync_footer_var.set("Đang kết nối lại. Em chờ một chút nhé!")
            self._set_header_tone(AMBER_TEXT)
            return
        data = response["data"]
        if self.current_state is data:
            # Interpolate only between polls. Never charge idle or locked time.
            elapsed = min(POLL_SEC, int(time.monotonic() - self.last_countdown_tick))
            if data["time_state"] == "grace":
                grace_now = max(0, int(data.get("grace_remaining_seconds", 0)) - elapsed)
                if grace_now != getattr(self, "grace_remaining_sec", grace_now):
                    self.grace_remaining_sec = grace_now
                    self._render_quota_display()
                return
            if (data["time_state"] == "active" and not data.get("is_idle") and not data.get("is_locked")
                    and data.get("schedule_allowed", True)):
                remaining = max(0, int(data["remaining_seconds"]) - elapsed)
                if remaining != self.remaining_sec:
                    self.remaining_sec = remaining
                    self._render_quota_display()
            return
        warning = data.get("warning") or {}
        previous = self.current_state.get("warning") or {}
        notice = None
        if data.get("time_state") == "grace" and self.current_state.get("time_state") != "grace":
            g_sec = max(0, int(data.get("grace_remaining_seconds", 0)))
            self.grace_total_sec = max(60, g_sec)
            notice = f"Đã hết giờ! Em còn {g_sec} giây để lưu bài. Em hãy lưu bài ngay nhé!"
        elif (warning.get("id") and warning["id"] != previous.get("id")
              and warning.get("minutes") in (10, 5, 1) and data["remaining_seconds"] > 0):
            mark = warning["minutes"]
            if mark == 10:
                notice = "Sắp hết giờ rồi, em nhớ lưu bài nhé! (Còn khoảng 10 phút)"
            elif mark == 5:
                notice = "Em sắp hết thời gian sử dụng rồi. (Còn khoảng 5 phút)"
            else:
                notice = "Em chỉ còn chưa đầy 1 phút. Hãy lưu bài nhé!"
        if notice:
            try:
                self._notify_async(notice, "OpenGuard Kids", "quota")
            except Exception:
                logging.warning("Quota notification unavailable")
        self.current_state = data
        if getattr(self, "server_line", None):
            line = connection_text(data)
            self.server_line.configure(text=line, fg=GREEN_DARK if line.startswith("Đã") else AMBER_TEXT)
            message, notify = budget_warning(data, self._warned_groups)
            if message:
                self.budget_alert.configure(text=message)
                self.budget_alert.pack(fill="x", pady=(0, 10), before=self.server_line)
                if notify:
                    try:
                        self._notify_async(message, "Sắp hết thời gian ứng dụng", "app_budget")
                    except Exception:
                        logging.warning("Budget notification unavailable")
            else:
                self.budget_alert.pack_forget()
        self.last_countdown_tick = time.monotonic()
        self.total_granted_sec = int(data["quota_seconds"])
        self.remaining_sec = max(0, int(data["remaining_seconds"]))
        self.grace_remaining_sec = max(0, int(data.get("grace_remaining_seconds", 0)))
        if data["time_state"] == "grace" and not getattr(self, "grace_total_sec", 0):
            self.grace_total_sec = max(60, self.grace_remaining_sec)
        self.agent_status_var.set("Windows đã khóa" if data.get("is_locked") else
                                  {"blocked": "Đang yêu cầu khóa", "grace": "Đang ân hạn"}.get(
                                      data["time_state"], "Tạm nghỉ" if data.get("is_idle") else "Đang hoạt động"))
        if (data.get("policy_expiry") or {}).get("state") == "expired":
            self.agent_status_var.set("Chính sách đã hết hạn")
        schedule = data.get("schedule_label") or data.get("schedule")
        if not schedule and "schedule_allowed" in data:
            schedule = "Trong khung giờ cho phép" if data["schedule_allowed"] else "Ngoài khung giờ cho phép"
        self.schedule_var.set(schedule or "Chờ Ba/Mẹ thiết lập")
        self._render_quota_display()
        block = data.get("last_block")
        if isinstance(block, dict):
            self._set_block_banner({**block, "reason": block.get("reason") or block.get("blocked_reason")})
            # A banner in a hidden Tk window does not inform the child.
            stamp = block.get("observed_at")
            if stamp and stamp != getattr(self, "_block_stamp", None):
                self._block_stamp = stamp
                now = time.monotonic()
                key = (block.get("subject"), block.get("rule_id"))
                last_key, last_time = getattr(self, "_block_notice", (None, 0))
                is_dns = block.get("blocked_reason") in ("dns_blacklist", "dns_dataset")
                notify = key != last_key or now - last_time >= 30
                if is_dns:
                    recent = {k: t for k, t in getattr(self, "_dns_notices", {}).items() if now - t < 60}
                    notify = key[0] not in recent and time.time() - stamp < 60
                    if notify:
                        recent[key[0]] = now
                    self._dns_notices = recent
                if notify:
                    self._block_notice = (key, now)
                    is_dns = block.get("blocked_reason") in ("dns_blacklist", "dns_dataset")
                    if not is_dns:
                        self.show_window.set()
                    try:
                        self._notify_async(
                            self.block_reason_var.get(),
                            self.block_title_var.get(),
                            "dns_block" if is_dns else "block",
                        )
                    except Exception:
                        logging.warning("Block notification unavailable")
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
        while True:
            try:
                callback = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                callback()
            except Exception:
                logging.exception("Tray UI queued update failed")
        try:
            self.refresh_agent_status()
        except Exception:
            self.agent_status_var.set("Lỗi cập nhật")
            logging.exception("Tray render failed")
        self.root.after(200, self.tick)

    def _notify_async(self, message, title, kind="notification"):
        notifier = getattr(self, "_notifications", None)
        if notifier is not None:
            notifier.submit(message, title, kind)

    def _setup_tray(self, icon) -> None:
        try:
            icon.visible = True
            if not icon.visible:
                raise RuntimeError("Tray icon not visible")

            def running():
                return self.icon_ready.is_set() and not self.quit_requested.is_set()

            shell_mutation = threading.Lock()

            def repair():
                with shell_mutation:
                    if running():
                        icon.visible = False
                        if running():
                            icon.visible = True

            def notify(message, title):
                with shell_mutation:
                    if running():
                        icon.notify(message, title)

            self._notifications = ShellNotifications(notify)
            monitor = IconMonitor(lambda: icon_registered(icon), repair, running)
            self._icon_monitor = monitor
            self.poller.icon_proof = monitor.proof
            self.icon_ready.set()
            monitor.start()
            self._notify_async("Đang kết nối với Agent", "OpenGuard Kids", "startup")
        except Exception:
            self.icon_failed.set()
            logging.exception("Failed to show system tray icon")

    def _run_icon(self) -> None:
        # pystray.run_detached starts another thread. Its startup exceptions
        # never reach Tk and the setup thread can wait forever on Windows.
        try:
            self.tray_icon.run(setup=self._setup_tray)
        except Exception:
            logging.exception("Windows rejected the tray icon")
        finally:
            self.icon_ready.clear()
            if not self.quit_requested.is_set():
                self.icon_failed.set()

    def _startup_deadline(self) -> None:
        if not self.icon_ready.is_set():
            self.icon_failed.set()

    def run(self) -> None:
        try:
            self.poller.start()
            threading.Thread(target=self._run_icon, name="OGK-TrayIcon", daemon=True).start()
            self.root.after(8000, self._startup_deadline)
            self.root.after(200, self._poll_loop)
            self.tick()
            self.root.mainloop()
        finally:
            self.quit_requested.set()
            self.icon_ready.clear()
            if self._icon_monitor is not None:
                self._icon_monitor.stop()
            if self._notifications is not None:
                self._notifications.stop()
            self.poller.stop()
            self.tray_icon.stop()


if __name__ == "__main__":
    try:
        import os
        import sys
        from pathlib import Path
        from logging.handlers import RotatingFileHandler
        from agent.ogk_agent.service.workstation import configure_locking
        import win32ts

        session = win32ts.ProcessIdToSessionId(os.getpid())
        installed = Path(sys.executable).resolve() == Path(os.environ["ProgramFiles"]) / "OpenGuardKids/runtime/pythonw.exe"
        configure_locking(installed and session > 0)
        log_dir = Path(os.environ["LOCALAPPDATA"]) / "OpenGuardKids"
        try:
            log_dir.mkdir(exist_ok=True)
            logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                                handlers=[RotatingFileHandler(log_dir / "tray.log", maxBytes=500000,
                                                              backupCount=2, encoding="utf8")], force=True)
        except OSError:
            logging.basicConfig(handlers=[logging.NullHandler()], force=True)
        logging.info("Tray started session=%s installed=%s", session, installed)
        register_windows_notification_identity(log_dir)
        root = tk.Tk()
        OpenGuardTrayUI(root).run()
    except KeyboardInterrupt:
        pass
