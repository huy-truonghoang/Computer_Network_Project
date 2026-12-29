from __future__ import annotations

import json
import tkinter as tk
from datetime import datetime
from contracts.daily_quota import DEFAULT_TIMEZONE
from contracts.display_time import display_zone, format_timestamp
from tkinter import messagebox, ttk

from agent.ogk_agent.tray.activity import send_command
from contracts.app_names import APP_FRIENDLY_NAMES as _SHARED_APP_NAMES, friendly_app_name as _shared_friendly_app_name

DAY_NAMES_VI = ("Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật")

FRIENDLY_APP_NAMES = dict(_SHARED_APP_NAMES)

AUDIT_ACTION_LABELS = {
    "UPDATE_POLICY": "Cập nhật quy định",
    "APPROVE_CHILD_REQUEST": "Duyệt yêu cầu của em",
    "REJECT_CHILD_REQUEST": "Từ chối yêu cầu của em",
    "ASSIGN_REWARD": "Giao nhiệm vụ thưởng giờ",
    "APPROVE_REWARD": "Duyệt thưởng nhiệm vụ",
    "ENABLE_TOTP": "Bật xác thực hai bước",
    "DISABLE_TOTP": "Tắt xác thực hai bước",
    "REVOKE_DEVICE": "Thu hồi quyền thiết bị",
    "PURGE_CHILD_DATA": "Xóa dữ liệu hoạt động",
    "DEVICE_COMMAND_LOCK": "Khóa máy từ xa",
    "DEVICE_COMMAND_UNLOCK": "Mở khóa khẩn",
    "DEVICE_COMMAND_ADD_TIME": "Cộng thêm thời gian",
}


def format_duration_vi(seconds: int | float | None) -> str:
    """Định dạng thời lượng thân thiện (VD: 7466 giây -> 2 giờ 4 phút)."""
    total = max(0, int(round(seconds or 0)))
    if total < 60:
        return f"{total} giây"
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours} giờ {minutes} phút" if minutes > 0 else f"{hours} giờ"
    if minutes < 3 and secs > 0:
        return f"{minutes} phút {secs} giây"
    return f"{minutes} phút"


def friendly_app_name(subject: str | None) -> str:
    if not subject:
        return "Không rõ"
    text = str(subject).strip()
    if text.lower() in FRIENDLY_APP_NAMES or text.lower().endswith(".exe"):
        return _shared_friendly_app_name(text, None, fallback_stem=False)
    return _shared_friendly_app_name(None, text, fallback_stem=False)


def format_request_status_vi(status: str | None) -> str:
    """Nhãn trạng thái nhất quán (BUG-03)."""
    s = str(status or "pending").strip().lower()
    if s in ("approved", "accepted", "đã duyệt", "đã được duyệt"):
        return "Đã được duyệt"
    if s in ("rejected", "denied", "chưa được duyệt", "không được duyệt", "từ chối"):
        return "Không được duyệt"
    return "Đang chờ duyệt"


def _slot_to_time(idx: int) -> str:
    return f"{idx // 2:02d}:{30 if idx % 2 else 0:02d}"


def _format_slot_ranges(indices: list[int]) -> str:
    if not indices:
        return ""
    ranges: list[str] = []
    start = prev = indices[0]
    for cur in indices[1:]:
        if cur == prev + 1:
            prev = cur
        else:
            ranges.append(f"{_slot_to_time(start)}–{_slot_to_time(prev + 1)}")
            start = prev = cur
    ranges.append(f"{_slot_to_time(start)}–{_slot_to_time(prev + 1)}")
    return ", ".join(ranges)


def _safe_json_dict(raw: object) -> dict | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except (ValueError, TypeError):
        return None


def summarize_policy_diff(before_obj: dict, after_obj: dict) -> list[str]:
    """Tóm tắt thay đổi chính sách cũ -> mới dễ hiểu, không in mảng lịch 336 phần tử."""
    changes: list[str] = []
    bq = before_obj.get("daily_quota_minutes") or {}
    aq = after_obj.get("daily_quota_minutes") or {}
    if bq.get("weekday") != aq.get("weekday"):
        changes.append(f"Hạn mức ngày thường: {bq.get('weekday', '—')} → {aq.get('weekday', '—')} phút")
    if bq.get("weekend") != aq.get("weekend"):
        changes.append(f"Hạn mức cuối tuần: {bq.get('weekend', '—')} → {aq.get('weekend', '—')} phút")
    bo = before_obj.get("daily_quota_overrides") or {}
    ao = after_obj.get("daily_quota_overrides") or {}
    for day in sorted(set(bo.keys()) | set(ao.keys())):
        if bo.get(day) != ao.get(day):
            bv = "mặc định" if bo.get(day) is None else f"{bo.get(day)} phút"
            av = "mặc định" if ao.get(day) is None else f"{ao.get(day)} phút"
            changes.append(f"Hạn mức riêng {day}: {bv} → {av}")
    bss = (before_obj.get("dns_rules") or {}).get("safesearch", True) is not False
    ass = (after_obj.get("dns_rules") or {}).get("safesearch", True) is not False
    if bss != ass:
        changes.append(f"SafeSearch cưỡng chế: {'Bật' if bss else 'Tắt'} → {'Bật' if ass else 'Tắt'}")
    if before_obj.get("grace_period_sec") != after_obj.get("grace_period_sec"):
        changes.append(
            f"Thời gian ân hạn: {before_obj.get('grace_period_sec', '—')} → {after_obj.get('grace_period_sec', '—')} giây"
        )

    bs = before_obj.get("schedule")
    as_ = after_obj.get("schedule")
    if isinstance(bs, list) and isinstance(as_, list) and len(bs) == 7 and len(as_) == 7:
        for d in range(7):
            opened = [s for s in range(48) if not bs[d][s] and as_[d][s]]
            closed = [s for s in range(48) if bs[d][s] and not as_[d][s]]
            if opened:
                changes.append(f"{DAY_NAMES_VI[d]}: mở thêm {_format_slot_ranges(opened)}")
            if closed:
                changes.append(f"{DAY_NAMES_VI[d]}: đóng {_format_slot_ranges(closed)}")

    def _fmt_app_rules(rules: list | None) -> set[str]:
        out: set[str] = set()
        for r in rules or []:
            tag = "[Cho phép]" if r.get("action") == "allow" else "[Chặn]"
            target = r.get("process_name") or r.get("sha256") or ""
            out.add(f"{tag} {friendly_app_name(target)}")
        return out

    b_apps, a_apps = _fmt_app_rules(before_obj.get("app_rules")), _fmt_app_rules(after_obj.get("app_rules"))
    if a_apps - b_apps:
        changes.append("Thêm quy tắc ứng dụng: " + ", ".join(sorted(a_apps - b_apps)))
    if b_apps - a_apps:
        changes.append("Gỡ quy tắc ứng dụng: " + ", ".join(sorted(b_apps - a_apps)))

    for key, label in (("blacklist", "web bị chặn"), ("whitelist", "web cho phép")):
        b_dom = {r.get("domain", "") for r in (before_obj.get("dns_rules") or {}).get(key, []) if r.get("domain")}
        a_dom = {r.get("domain", "") for r in (after_obj.get("dns_rules") or {}).get(key, []) if r.get("domain")}
        if a_dom - b_dom:
            changes.append(f"Thêm {label}: " + ", ".join(sorted(a_dom - b_dom)))
        if b_dom - a_dom:
            changes.append(f"Gỡ {label}: " + ", ".join(sorted(b_dom - a_dom)))

    b_bud = {g.get("group_id"): g for g in (before_obj.get("app_budgets") or []) if isinstance(g, dict)}
    a_bud = {g.get("group_id"): g for g in (after_obj.get("app_budgets") or []) if isinstance(g, dict)}
    for gid, gname in (("study", "Học tập"), ("game", "Trò chơi")):
        if b_bud.get(gid) != a_bud.get(gid):
            def _fmt_g(g: dict | None) -> str:
                if not g:
                    return "Tắt"
                names = ", ".join(friendly_app_name(a.get("process_name") or a.get("sha256")) for a in g.get("apps", []))
                lim = "không giới hạn" if g.get("limit_minutes") is None else f"{g.get('limit_minutes')} phút"
                return f"{names} ({lim})"
            changes.append(f"Ngân sách {gname}: {_fmt_g(b_bud.get(gid))} → {_fmt_g(a_bud.get(gid))}")

    return changes or ["Đã lưu lại chính sách (không có thay đổi giá trị)."]


def summarize_audit_entry(row: dict) -> tuple[str, list[str], str]:
    """Trả về (tên hành động, danh sách thay đổi dễ hiểu, văn bản chi tiết gốc)."""
    action = str(row.get("action") or "")
    title = AUDIT_ACTION_LABELS.get(action, action or "Thay đổi quy định")
    b_raw = row.get("before_value")
    a_raw = row.get("after_value")
    b_obj = _safe_json_dict(b_raw)
    a_obj = _safe_json_dict(a_raw)

    if action == "UPDATE_POLICY" and b_obj is not None and a_obj is not None:
        lines = summarize_policy_diff(b_obj, a_obj)
    else:
        lines = []
        if a_obj is not None:
            if a_obj.get("status"):
                lines.append(f"Trạng thái: {format_request_status_vi(a_obj.get('status'))}")
            if a_obj.get("granted_minutes"):
                lines.append(f"Thời gian cộng thêm: +{a_obj.get('granted_minutes')} phút")
            if a_obj.get("reward_min"):
                lines.append(f"Phút thưởng: +{a_obj.get('reward_min')} phút")
            if a_obj.get("review_note"):
                lines.append(f"Phản hồi: {a_obj.get('review_note')}")
        if not lines and (b_raw or a_raw):
            lines.append(f"{b_raw or '—'} → {a_raw or '—'}")
        if not lines:
            lines.append("Đã ghi nhận thao tác.")

    raw_detail = f"Trước: {b_raw or '—'}\nSau: {a_raw or '—'}"
    return title, lines, raw_detail


def _format_iso_vi(ts: object, zone: str = DEFAULT_TIMEZONE) -> str:
    return format_timestamp(ts, zone)


def request_rows(rows: list[dict], zone: str = DEFAULT_TIMEZONE) -> list[dict]:
    return [{
        **row,
        "kind": "time_extension" if row.get("request_type") == "extra_time" else "unblock",
        "minutes": row.get("requested_minutes"),
        "subject": row.get("target") or "Quota",
        "note": row.get("reason"),
        "parent_reply": row.get("review_note"),
        "display_created_at": format_timestamp(row.get("created_at"), zone),
    } for row in rows]


def build_synced_report(period: str = "today", tz_offset_hours: int | None = None, *, audit_only: bool = False) -> dict:
    payload: dict[str, object] = {"period": "week" if period == "week" else "day"}
    if tz_offset_hours is not None:
        payload["tz_offset"] = tz_offset_hours
    if audit_only:
        payload["audit_only"] = True
    response, ipc_error = send_command("get_report", payload=payload)
    live = bool(response and response.get("ok"))
    data = response["data"] if live and isinstance(response.get("data"), dict) else {}
    err_info = (response.get("error") if isinstance(response, dict) and isinstance(response.get("error"), dict) else {})
    error_code = ""
    error_detail = ""
    if not live:
        if ipc_error in ("agent_not_running", "timeout", "connection_lost", "connect_error"):
            error_code = "agent_offline"
            error_detail = "Chưa kết nối được với Agent trên máy tính."
        elif err_info.get("code") == "server_offline":
            error_code = "server_offline"
            error_detail = err_info.get("detail") or "Chưa kết nối được với máy chủ. Em hãy bấm 'Làm mới' sau vài giây nhé!"
        elif err_info.get("code") == "unauthorized":
            error_code = "unauthorized"
            error_detail = "Thiết bị cần xác thực lại với máy chủ. Nhờ Ba/Mẹ kiểm tra nhé!"
        else:
            error_code = "data_error"
            error_detail = err_info.get("detail") or "Không tải được dữ liệu báo cáo lúc này (lỗi truy xuất dữ liệu). Em hãy bấm 'Làm mới' nhé!"
    report = data.get("report") if isinstance(data.get("report"), dict) else {}
    zone = data.get("timezone") or report.get("timezone") or (DEFAULT_TIMEZONE if tz_offset_hours is None else f"UTC{tz_offset_hours:+d}")
    now = datetime.now(display_zone(zone))
    return {
        "period": period,
        "tz_label": zone,
        "timezone": zone,
        "generated_at": now.strftime("%H:%M:%S %d/%m/%Y"),
        "is_live": live,
        "error_code": error_code,
        "error_detail": error_detail,
        "quota_status": "Đã đồng bộ" if live else error_detail,
        "summary": {
            "seconds": report.get("total_duration_sec", 0),
            "pending": report.get("requests", {}).get("pending", 0),
            "daily": report.get("daily_breakdown", []),
            "used_minutes": report.get("total_duration_sec", 0) // 60,
            "blocks_count": report.get("blocks", {}).get("total", 0),
            "requests_count": report.get("requests", {}).get("total", 0),
        },
        "top_items": [
            {
                "name": row["subject"],
                "display_name": row.get("display_name"),
                "detected_filenames": row.get("detected_filenames") or [],
                "rename_detected": bool(row.get("rename_detected")),
                "sha256_matched": bool(row.get("sha256_matched")),
                "kind": kind,
                "count": row.get("count", 0),
                "seconds": row["duration_sec"],
                "minutes": row["duration_sec"] // 60,
            }
            for key, kind in (("top_apps", "app"), ("top_domains", "domain"))
            for row in report.get(key, [])
        ],
        "blocks": [
            {
                "subject": row["subject"],
                "display_name": row.get("display_name"),
                "detected_filenames": row.get("detected_filenames") or [],
                "rename_detected": bool(row.get("rename_detected")),
                "sha256_matched": bool(row.get("sha256_matched")),
                "count": row.get("count", 1),
                "reason": row["type"],
                "at": "",
                "set_by": "",
            }
            for row in report.get("blocks", {}).get("top_blocked", [])
        ],
        "requests": request_rows(data.get("requests", []), zone),
        "audit_log": [{**row, "at": row.get("created_at")} for row in data.get("audits", [])],
    }


def _draw_smooth_round_rect(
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
    """Vẽ khung bo góc mượt mà trên Canvas (4 cung tròn + thân đặc)."""
    inset = max(1.2, float(width))
    left, top, right, bottom = x1 + inset, y1 + inset, x2 - inset, y2 - inset
    w, h = right - left, bottom - top
    if w <= 2.0 or h <= 2.0:
        return
    rad = max(1.0, min(float(r), w / 2.0, h / 2.0))
    diam = 2.0 * rad

    if w > diam:
        canvas.create_rectangle(left + rad, top, right - rad, bottom, fill=fill, outline="", tags=tag)
    if h > diam:
        canvas.create_rectangle(left, top + rad, right, bottom - rad, fill=fill, outline="", tags=tag)
    canvas.create_oval(left, top, left + diam, top + diam, fill=fill, outline="", tags=tag)
    canvas.create_oval(right - diam, top, right, top + diam, fill=fill, outline="", tags=tag)
    canvas.create_oval(left, bottom - diam, left + diam, bottom, fill=fill, outline="", tags=tag)
    canvas.create_oval(right - diam, bottom - diam, right, bottom, fill=fill, outline="", tags=tag)

    if width > 0 and outline:
        lw = max(1.2, float(width))
        canvas.create_arc(left, top, left + diam, top + diam, start=90, extent=90, style="arc", outline=outline, width=lw, tags=tag)
        canvas.create_arc(right - diam, top, right, top + diam, start=0, extent=90, style="arc", outline=outline, width=lw, tags=tag)
        canvas.create_arc(left, bottom - diam, left + diam, bottom, start=180, extent=90, style="arc", outline=outline, width=lw, tags=tag)
        canvas.create_arc(right - diam, bottom - diam, right, bottom, start=270, extent=90, style="arc", outline=outline, width=lw, tags=tag)
        if right - left > diam:
            canvas.create_line(left + rad, top, right - rad, top, fill=outline, width=lw, capstyle="round", tags=tag)
            canvas.create_line(left + rad, bottom, right - rad, bottom, fill=outline, width=lw, capstyle="round", tags=tag)
        if bottom - top > diam:
            canvas.create_line(left, top + rad, left, bottom - rad, fill=outline, width=lw, capstyle="round", tags=tag)
            canvas.create_line(right, top + rad, right, bottom - rad, fill=outline, width=lw, capstyle="round", tags=tag)


class _RoundedBox(tk.Canvas):
    """Thẻ bo góc mềm mại tự co giãn theo nội dung bên trong."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        radius: int = 18,
        bg: str = "#FFFDF8",
        border: str = "#E6E4D5",
        border_width: float = 1.6,
        padx: int = 14,
        pady: int = 12,
        cursor: str = "",
    ) -> None:
        parent_bg = parent.cget("bg") if "bg" in parent.keys() else "#FBF8EF"
        init_w = max(48, padx * 2 + 24)
        init_h = max(48, pady * 2 + 24)
        super().__init__(parent, bg=parent_bg, width=init_w, height=init_h, highlightthickness=0, bd=0, cursor=cursor)
        self._radius = radius
        self._fill = bg
        self._border = border
        self._bw = border_width
        self._padx = padx
        self._pady = pady
        self._last_h = 0

        self.inner = tk.Frame(self, bg=bg, cursor=cursor)
        self._win_id = self.create_window(padx, pady, anchor="nw", window=self.inner)
        self.bind("<Configure>", self._on_self_configure)
        self.inner.bind("<Configure>", self._sync_height)

    def set_palette(self, *, bg: str, border: str) -> None:
        self._fill = bg
        self._border = border
        self.inner.configure(bg=bg)
        self._redraw()

    def bind_click(self, handler) -> None:
        def _bind_all(widget: tk.Misc) -> None:
            widget.bind("<Button-1>", handler, add="+")
            for ch in widget.winfo_children():
                _bind_all(ch)
        self.bind("<Button-1>", handler, add="+")
        _bind_all(self.inner)

    def _on_self_configure(self, event: tk.Event) -> None:
        if not self.winfo_exists():
            return
        self.itemconfigure(self._win_id, width=max(1, int(event.width) - self._padx * 2))
        self._redraw()
        self.after_idle(self._sync_height)

    def _sync_height(self, _event=None) -> None:
        if not self.winfo_exists():
            return
        req_h = max(24, self.inner.winfo_reqheight() + self._pady * 2)
        if self._last_h != req_h:
            self._last_h = req_h
            self.configure(height=req_h)
        self._redraw()

    def _redraw(self, _event=None) -> None:
        if not self.winfo_exists():
            return
        w = self.winfo_width()
        h = self.winfo_height()
        if w <= 2 or h <= 2:
            return
        self.itemconfigure(self._win_id, width=max(1, w - self._padx * 2))
        self.delete("rrect")
        _draw_smooth_round_rect(self, 0, 0, w, h, self._radius, self._fill, self._border, self._bw, tag="rrect")
        self.tag_lower("rrect")


class _RoundedBar(tk.Canvas):
    """Thanh tiến độ bo tròn mềm mại 2 đầu."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        ratio: float = 0.0,
        fill_color: str = "#9EC020",
        track_color: str = "#E6EFF0",
        height: int = 8,
    ) -> None:
        parent_bg = parent.cget("bg") if "bg" in parent.keys() else "#FFFDF8"
        super().__init__(parent, bg=parent_bg, height=height, highlightthickness=0, bd=0)
        self._ratio = max(0.0, min(1.0, float(ratio)))
        self._fill = fill_color
        self._track = track_color
        self._h = height
        self.bind("<Configure>", self._draw)

    def _draw(self, _event=None) -> None:
        w = self.winfo_width()
        if w <= 6:
            return
        self.delete("all")
        r = self._h / 2.0
        _draw_smooth_round_rect(self, 0, 0, w, self._h, r, self._track, "", 0, tag="trk")
        fill_w = max(self._h, w * self._ratio) if self._ratio > 0 else 0
        if fill_w > 0:
            _draw_smooth_round_rect(self, 0, 0, min(w, fill_w), self._h, r, self._fill, "", 0, tag="bar")


class T12ReportWindow(tk.Toplevel):
    """Cửa sổ Báo cáo & Lịch sử quy định T12 (dùng chung dữ liệu cho Child & Parent, rộng >= 360px)."""

    BG_PAGE = "#FBF8EF"
    BG_CARD = "#FFFDF8"
    BG_HERO = "#F3F7CB"
    BG_SKY = "#DFF4F7"
    BG_PINK = "#FFE6EB"
    BG_SUN = "#FFF2D6"
    BORDER = "#E6E4D5"
    BORDER_HERO = "#D4E29A"
    BORDER_SKY = "#A8D9E2"
    BORDER_PINK = "#FFB6C1"
    INK = "#243020"
    INK_2 = "#4A5A47"
    MUTED = "#6F7D6A"
    LIME_BTN = "#DDE874"
    LIME_BORDER = "#C2D14E"
    SKY_TEXT = "#1B5461"
    PINK_TEXT = "#9E2A45"
    SUN_TEXT = "#9A5B0A"
    BAR_COLORS = ("#9EC020", "#58B4C4", "#F27E94", "#9C88DB")

    def __init__(self, parent: tk.Misc, *, audit_only: bool = False) -> None:
        super().__init__(parent)
        self.title("OpenGuard Kids — Góc hoạt động của em")
        self.geometry("412x680")
        self.minsize(368, 540)
        self.configure(bg=self.BG_PAGE)

        self.audit_only = audit_only
        self.period_var = tk.StringVar(value="today")
        self.tz_var = tk.StringVar(value="system")
        self.meta_var = tk.StringVar(value="")
        self.report_data: dict = {}
        self._period_pills: dict[str, tuple[_RoundedBox, tk.Label]] = {}
        self._tz_lbl: tk.Label | None = None

        self._build_ui()
        self.reload_data()

    def _make_pill_button(
        self,
        parent: tk.Misc,
        text: str,
        *,
        bg: str,
        border: str,
        fg: str,
        command,
        padx: int = 12,
        pady: int = 6,
        radius: int = 14,
    ) -> tuple[_RoundedBox, tk.Label]:
        pill = _RoundedBox(parent, radius=radius, bg=bg, border=border, border_width=1.5, padx=padx, pady=pady, cursor="hand2")
        lbl = tk.Label(pill.inner, text=text, bg=bg, fg=fg, font=("Segoe UI", 9, "bold"), cursor="hand2")
        lbl.pack()
        pill.bind_click(lambda _e: command())
        return pill, lbl

    def _build_ui(self) -> None:
        head = tk.Frame(self, bg=self.BG_CARD, padx=16, pady=14)
        head.pack(fill="x")

        head_top = tk.Frame(head, bg=self.BG_CARD)
        head_top.pack(fill="x")
        title_box = tk.Frame(head_top, bg=self.BG_CARD)
        title_box.pack(side="left", fill="x", expand=True)

        title_row = tk.Frame(title_box, bg=self.BG_CARD)
        title_row.pack(anchor="w")
        badge = tk.Canvas(title_row, width=22, height=22, bg=self.BG_CARD, highlightthickness=0, bd=0)
        badge.pack(side="left", padx=(0, 7))
        if self.audit_only:
            _draw_smooth_round_rect(badge, 1, 1, 21, 21, 7, self.BG_SKY, self.BORDER_SKY, 1.4, tag="ic")
            badge.create_line(6, 8, 16, 8, fill=self.SKY_TEXT, width=1.6, capstyle="round")
            badge.create_line(6, 12, 14, 12, fill=self.SKY_TEXT, width=1.6, capstyle="round")
            badge.create_line(6, 16, 12, 16, fill=self.SKY_TEXT, width=1.6, capstyle="round")
        else:
            badge.create_oval(5, 5, 17, 17, fill="#FCE07A", outline="#E8B838", width=1.4)
            for x1, y1, x2, y2 in ((11, 1, 11, 3), (11, 19, 11, 21), (1, 11, 3, 11), (19, 11, 21, 11), (4, 4, 5, 5), (17, 17, 18, 18), (18, 4, 17, 5), (5, 17, 4, 18)):
                badge.create_line(x1, y1, x2, y2, fill="#E8B838", width=1.5, capstyle="round")

        tk.Label(
            title_row,
            text="Thay đổi từ Ba/Mẹ" if self.audit_only else "Hoạt động của em",
            bg=self.BG_CARD,
            fg=self.INK,
            font=("Segoe UI", 14, "bold"),
        ).pack(side="left")
        tk.Label(
            title_box,
            text=(
                "Xem các quy định Ba/Mẹ vừa điều chỉnh cho em"
                if self.audit_only
                else "Xem thời gian và ứng dụng em đã dùng gần đây"
            ),
            bg=self.BG_CARD,
            fg=self.MUTED,
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(2, 0))

        refresh_pill, _ = self._make_pill_button(
            head_top,
            "↻ Làm mới",
            bg=self.LIME_BTN,
            border=self.LIME_BORDER,
            fg=self.INK,
            command=self.reload_data,
            padx=11,
            pady=6,
            radius=14,
        )
        refresh_pill.configure(width=94)
        refresh_pill.pack(side="right", anchor="n")

        tk.Frame(self, bg=self.BORDER, height=2).pack(fill="x")

        if not self.audit_only:
            flt = tk.Frame(self, bg=self.BG_PAGE, padx=14, pady=10)
            flt.pack(fill="x")

            seg = tk.Frame(flt, bg=self.BG_PAGE)
            seg.pack(side="left")
            for p_key, p_lbl in (("today", "Hôm nay"), ("week", "7 ngày qua")):
                pill, lbl = self._make_pill_button(
                    seg,
                    p_lbl,
                    bg=self.BG_CARD,
                    border=self.BORDER,
                    fg=self.INK_2,
                    command=lambda k=p_key: self._select_period(k),
                    padx=12,
                    pady=6,
                    radius=14,
                )
                pill.configure(width=86 if p_key == "today" else 96)
                pill.pack(side="left", padx=(0, 6))
                self._period_pills[p_key] = (pill, lbl)

            tz_pill, tz_lbl = self._make_pill_button(
                flt,
                "Giờ hệ thống",
                bg=self.BG_CARD,
                border=self.BORDER,
                fg=self.MUTED,
                command=self._cycle_tz,
                padx=10,
                pady=6,
                radius=14,
            )
            tz_pill.configure(width=94)
            tz_pill.pack(side="right")
            self._tz_lbl = tz_lbl
            self._sync_period_pills()

        scroll_wrap = tk.Frame(self, bg=self.BG_PAGE)
        scroll_wrap.pack(fill="both", expand=True, padx=14, pady=(4, 0))

        self.canvas = tk.Canvas(scroll_wrap, bg=self.BG_PAGE, highlightthickness=0, bd=0)
        sb = ttk.Scrollbar(scroll_wrap, orient="vertical", command=self.canvas.yview)
        self.content = tk.Frame(self.canvas, bg=self.BG_PAGE)

        self._content_win = self.canvas.create_window((0, 0), window=self.content, anchor="nw")
        self.content.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.configure(yscrollcommand=sb.set)
        self.bind("<MouseWheel>", self._on_mousewheel)

        self.canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y", padx=(4, 0))

        tk.Frame(self, bg=self.BORDER, height=2).pack(fill="x", side="bottom")
        foot = tk.Frame(self, bg=self.BG_CARD, padx=14, pady=10)
        foot.pack(fill="x", side="bottom")
        tk.Label(foot, textvariable=self.meta_var, bg=self.BG_CARD, fg=self.MUTED, font=("Segoe UI", 8)).pack(anchor="w", pady=(0, 6))

        clear_pill, _ = self._make_pill_button(
            foot,
            "Ẩn tạm danh sách này",
            bg=self.BG_PAGE,
            border=self.BORDER,
            fg=self.INK_2,
            command=self.clear_current_view,
            padx=12,
            pady=6,
            radius=13,
        )
        clear_pill.pack(fill="x")

    def _on_canvas_configure(self, event: tk.Event) -> None:
        self.canvas.itemconfigure(self._content_win, width=event.width)
        self.after_idle(self._refresh_layout)

    def _on_mousewheel(self, event: tk.Event) -> None:
        bbox = self.canvas.bbox("all")
        if bbox and (bbox[3] - bbox[1]) > self.canvas.winfo_height():
            self.canvas.yview_scroll(-int(event.delta / 120), "units")

    def _refresh_layout(self) -> None:
        if not self.winfo_exists():
            return
        boxes: list[_RoundedBox] = []

        def _collect(widget: tk.Misc) -> None:
            for ch in widget.winfo_children():
                _collect(ch)
                if isinstance(ch, _RoundedBox):
                    boxes.append(ch)

        _collect(self.content)
        for box in boxes:
            box._sync_height()
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _sync_period_pills(self) -> None:
        cur = "week" if self.period_var.get() in ("week", "7 ngày qua") else "today"
        for k, (pill, lbl) in self._period_pills.items():
            active = k == cur
            bg = self.BG_SKY if active else self.BG_CARD
            border = self.BORDER_SKY if active else self.BORDER
            fg = self.SKY_TEXT if active else self.INK_2
            pill.set_palette(bg=bg, border=border)
            lbl.configure(bg=bg, fg=fg)

    def _select_period(self, period_key: str) -> None:
        self.period_var.set(period_key)
        self._sync_period_pills()
        self.reload_data()

    def _cycle_tz(self) -> None:
        order = ["system", "+7", "+0", "+9"]
        cur = self.tz_var.get()
        nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else "system"
        self.tz_var.set(nxt)
        if self._tz_lbl is not None:
            self._tz_lbl.configure(text="Giờ hệ thống" if nxt == "system" else f"Giờ UTC{nxt}")
        self.reload_data()

    def reload_data(self) -> None:
        import queue
        import threading
        tz_hours = None if self.tz_var.get() == "system" else int(self.tz_var.get())
        raw_period = self.period_var.get()
        period_key = "week" if raw_period in ("week", "7 ngày qua") else "today"
        seq = getattr(self, "_load_seq", 0) + 1
        self._load_seq = seq
        q: queue.Queue = getattr(self, "_result_queue", None) or queue.Queue()
        self._result_queue = q
        self.meta_var.set("Đang tải dữ liệu...")
        for child in self.content.winfo_children():
            child.destroy()
        loading = self._card("Đang tải dữ liệu...")
        tk.Label(
            loading,
            text="Đang đồng bộ báo cáo mới nhất. Em chờ một chút nhé!",
            bg=self.BG_CARD, fg=self.MUTED, font=("Segoe UI", 9),
        ).pack(anchor="w")

        def worker():
            data = build_synced_report(period_key, tz_hours, audit_only=self.audit_only)
            q.put((seq, data))

        def poll_result():
            try:
                if not self.winfo_exists():
                    return
            except tk.TclError:
                return
            try:
                item_seq, data = q.get_nowait()
            except queue.Empty:
                if getattr(self, "_load_seq", 0) == seq:
                    self.after(80, poll_result)
                return
            if item_seq != getattr(self, "_load_seq", 0):
                return
            self.report_data = data
            if data.get("is_live"):
                src = "Đã cập nhật cùng Ba/Mẹ"
            elif data.get("error_code") == "data_error":
                src = "Lỗi tải dữ liệu"
            elif data.get("error_code") == "unauthorized":
                src = "Cần xác thực thiết bị"
            else:
                src = "Đang chờ kết nối lại"
            self.meta_var.set(f"{src} · {data.get('tz_label')} · {data.get('generated_at')}")
            self._render_content()

        threading.Thread(target=worker, name="Tray-report-load", daemon=True).start()
        self.after(80, poll_result)

    def clear_current_view(self) -> None:
        if not messagebox.askyesno(
            "Làm sạch khung xem",
            "Ẩn tạm danh sách đang hiển thị trên cửa sổ này nhé?",
            parent=self,
        ):
            return
        self.report_data["quota_status"] = "Chưa có dữ liệu"
        self.report_data["summary"] = {"seconds": 0, "used_minutes": 0, "blocks_count": 0, "requests_count": 0, "pending": 0, "daily": []}
        self.report_data["top_items"] = []
        self.report_data["blocks"] = []
        self.report_data["requests"] = []
        self.report_data["audit_log"] = []
        self.report_data["is_live"] = False
        self._render_content()

    def _card(self, title: str, bg: str | None = None, border: str | None = None, radius: int = 18) -> tk.Frame:
        card_bg = bg or self.BG_CARD
        box = _RoundedBox(
            self.content,
            radius=radius,
            bg=card_bg,
            border=border or self.BORDER,
            border_width=1.6,
            padx=14,
            pady=12,
        )
        box.pack(fill="x", pady=(0, 11))
        tk.Label(box.inner, text=title, bg=card_bg, fg=self.INK, font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(0, 8))
        return box.inner

    def _render_content(self) -> None:
        for child in self.content.winfo_children():
            child.destroy()

        if not self.report_data.get("is_live"):
            err_code = self.report_data.get("error_code", "")
            title = "Không tải được dữ liệu" if err_code == "data_error" else "Chưa tải được dữ liệu"
            msg = self.report_data.get("error_detail") or "Hiện chưa kết nối được với máy chủ. Em hãy bấm 'Làm mới' sau vài giây nhé!"
            c_err = self._card(title)
            tk.Label(
                c_err,
                text=msg,
                bg=self.BG_CARD,
                fg=self.MUTED,
                font=("Segoe UI", 9),
                wraplength=316,
                justify="left",
            ).pack(anchor="w")
            self.after_idle(self._refresh_layout)
            return
        if self.audit_only:
            self._render_audits()
            return
        summary = self.report_data.get("summary") or {}
        period_lbl = "Hôm nay" if self.report_data.get("period") != "week" else "7 ngày qua"
        total_sec = int(summary.get("seconds", 0) or 0)

        # Thẻ tóm tắt bo tròn với 3 ô KPI mềm mại
        c_sum = self._card(f"Tóm tắt · {period_lbl}", bg=self.BG_HERO, border=self.BORDER_HERO, radius=20)
        tk.Label(c_sum, text="Hoạt động đã đồng bộ của hồ sơ. Xóa lịch sử không hoàn lại giờ máy.",
                 wraplength=440, bg=self.BG_HERO, fg=self.MUTED).pack(anchor="w")
        kpi_row = tk.Frame(c_sum, bg=self.BG_HERO)
        kpi_row.pack(fill="x", pady=(0, 8))
        kpi_row.columnconfigure((0, 1, 2), weight=1, uniform="kpi_c")

        kpis = [
            ("Thời gian", format_duration_vi(total_sec), self.BG_CARD, self.BORDER, self.INK),
            ("Bị chặn", f"{summary.get('blocks_count', 0)} lần", self.BG_PINK, self.BORDER_PINK, self.PINK_TEXT),
            ("Lời nhắn", f"{summary.get('requests_count', 0)} mục", self.BG_SKY, self.BORDER_SKY, self.SKY_TEXT),
        ]
        for col_idx, (k_lbl, k_val, k_bg, k_bd, k_fg) in enumerate(kpis):
            tile = _RoundedBox(kpi_row, radius=13, bg=k_bg, border=k_bd, border_width=1.4, padx=8, pady=8)
            tile.grid(row=0, column=col_idx, sticky="nsew", padx=(0 if col_idx == 0 else 5, 0))
            tk.Label(tile.inner, text=k_lbl, bg=k_bg, fg=self.MUTED, font=("Segoe UI", 8, "bold")).pack(anchor="w")
            tk.Label(tile.inner, text=k_val, bg=k_bg, fg=k_fg, font=("Segoe UI", 10, "bold"), wraplength=92, justify="left").pack(anchor="w", pady=(2, 0))

        daily_rows = summary.get("daily", [])
        max_day = max([1] + [int(d.get("total_duration_sec", 0) or 0) for d in daily_rows])
        for day in daily_rows:
            d_sec = int(day.get("total_duration_sec", 0) or 0)
            row_top = tk.Frame(c_sum, bg=self.BG_HERO)
            row_top.pack(fill="x", pady=(4, 3))
            tk.Label(row_top, text=day["date"], bg=self.BG_HERO, fg=self.INK_2, font=("Segoe UI", 8, "bold")).pack(side="left")
            tk.Label(row_top, text=format_duration_vi(d_sec), bg=self.BG_HERO, fg=self.INK, font=("Segoe UI", 8, "bold")).pack(side="right")
            _RoundedBar(c_sum, ratio=d_sec / max_day, fill_color="#9EC020", track_color="#DFEEF0", height=8).pack(fill="x", pady=(0, 2))

        for kind, title in (("app", "Ứng dụng em dùng nhiều nhất"), ("domain", "Truy vấn DNS được phép · đã gộp")):
            card = self._card(title)
            rows = [r for r in self.report_data["top_items"] if r["kind"] == kind]
            if not rows:
                tk.Label(card, text="Chưa có hoạt động nào trong khoảng thời gian này.", bg=self.BG_CARD, fg=self.MUTED, font=("Segoe UI", 9)).pack(anchor="w")
                continue
            max_item = max(1, max(int(r.get("seconds", 0) or r.get("count", 0) or 0) for r in rows))
            for idx, row in enumerate(rows):
                disp = row.get("display_name") or (friendly_app_name(row["name"]) if kind == "app" else row["name"])
                sec_val = int(row.get("seconds", 0) or 0)
                val_for_bar = sec_val if sec_val > 0 else int(row.get("count", 0) or 0)
                metric_txt = (
                    f"{format_duration_vi(sec_val)}"
                    if sec_val > 0
                    else f"{row['count']} bản ghi"
                )
                row_top = tk.Frame(card, bg=self.BG_CARD)
                row_top.pack(fill="x", pady=(4 if idx else 0, 4))
                tk.Label(row_top, text=disp, bg=self.BG_CARD, fg=self.INK, font=("Segoe UI", 9, "bold")).pack(side="left")
                tk.Label(row_top, text=metric_txt, bg=self.BG_CARD, fg=self.MUTED, font=("Segoe UI", 9)).pack(side="right")
                if kind == "app" and row.get("rename_detected") and row.get("detected_filenames"):
                    tk.Label(
                        card,
                        text=f"Tên file phát hiện: {', '.join(row['detected_filenames'])} · Phát hiện đổi tên · SHA-256 trùng khớp",
                        bg=self.BG_CARD, fg=self.SUN_TEXT, font=("Segoe UI", 8), wraplength=380, justify="left",
                    ).pack(anchor="w", pady=(0, 3))
                bar_col = self.BAR_COLORS[idx % len(self.BAR_COLORS)] if kind == "app" else "#58B4C4"
                _RoundedBar(card, ratio=val_for_bar / max_item, fill_color=bar_col, track_color="#EFF2EA", height=7).pack(fill="x", pady=(0, 6))

        if self.report_data["blocks"]:
            card = self._card("Các mục bị chặn")
            for row in self.report_data["blocks"]:
                disp = row.get("display_name") or (friendly_app_name(row["subject"]) if row["reason"] == "blocked_app" else row["subject"])
                cnt = row.get("count", 1)
                prefix = "Ứng dụng · " if row["reason"] == "blocked_app" else "Kết nối DNS · "
                label = f"{prefix}{disp} — {cnt} đợt chặn"
                if row.get("rename_detected") and row.get("detected_filenames"):
                    label += f"\nTên file phát hiện: {', '.join(row['detected_filenames'])}\nPhát hiện đổi tên · SHA-256 trùng khớp"
                tk.Label(card, text=label, bg=self.BG_CARD, fg=self.INK, wraplength=390, justify="left").pack(anchor="w", pady=(0, 4))
        card = self._card("Lời nhắn gửi Ba/Mẹ gần đây")
        if not self.report_data["requests"]:
            tk.Label(card, text="Em chưa gửi lời nhắn nào.", bg=self.BG_CARD, fg=self.MUTED, font=("Segoe UI", 9)).pack(anchor="w")
        for row in self.report_data["requests"]:
            subj = f"Xin thêm {row.get('minutes') or 15} phút" if row.get("kind") == "time_extension" else f"Báo chặn nhầm · {row.get('subject')}"
            if row.get("kind") == "time_extension" and row.get("target") in ("budget_game", "budget_study"):
                subj += " · " + ("Học tập" if row["target"] == "budget_study" else "Trò chơi")
            st_lbl = format_request_status_vi(row.get("status"))
            if st_lbl == "Đã được duyệt":
                st_bg, st_bd, st_fg = self.BG_HERO, self.BORDER_HERO, "#355210"
            elif st_lbl == "Không được duyệt":
                st_bg, st_bd, st_fg = self.BG_PINK, self.BORDER_PINK, self.PINK_TEXT
            else:
                st_bg, st_bd, st_fg = self.BG_SUN, "#F3D38C", self.SUN_TEXT

            item_box = _RoundedBox(card, radius=13, bg=self.BG_PAGE, border=self.BORDER, border_width=1.2, padx=10, pady=8)
            item_box.pack(fill="x", pady=(0, 7))
            top_line = tk.Frame(item_box.inner, bg=self.BG_PAGE)
            top_line.pack(fill="x")
            tk.Label(top_line, text=subj, bg=self.BG_PAGE, fg=self.INK, font=("Segoe UI", 9, "bold"), wraplength=195, justify="left").pack(side="left", anchor="w")
            tk.Label(top_line, text=st_lbl, bg=st_bg, fg=st_fg, font=("Segoe UI", 8, "bold"), padx=7, pady=2).pack(side="right")
            tk.Label(item_box.inner, text=row.get("display_created_at", "-"), bg=self.BG_PAGE, fg=self.MUTED, font=("Segoe UI", 8)).pack(anchor="w")

            reply = row.get("parent_reply")
            if reply:
                tk.Label(item_box.inner, text=f"Ba/Mẹ nhắn: {reply}", wraplength=300, justify="left", bg=self.BG_PAGE, fg=self.INK_2, font=("Segoe UI", 8)).pack(anchor="w", pady=(4, 0))

        self.after_idle(self._refresh_layout)

    def _render_audits(self) -> None:
        if not self.report_data["audit_log"]:
            c_empty = self._card("Lịch sử thay đổi từ Ba/Mẹ")
            tk.Label(c_empty, text="Chưa có thay đổi quy định nào.", bg=self.BG_CARD, fg=self.MUTED, font=("Segoe UI", 9)).pack(anchor="w")
            self.after_idle(self._refresh_layout)
            return
        for row in self.report_data["audit_log"]:
            title, changes, raw_detail = summarize_audit_entry(row)
            card = self._card(title)
            meta = f"{_format_iso_vi(row.get('at'), self.report_data.get('timezone', DEFAULT_TIMEZONE))} · Ba/Mẹ (#{row.get('actor_id')})"
            if row.get("ip_address"):
                meta += f" · IP {row.get('ip_address')}"
            tk.Label(card, text=meta, bg=self.BG_CARD, fg=self.MUTED, font=("Segoe UI", 8), wraplength=316, justify="left").pack(anchor="w", pady=(0, 6))

            for line in changes:
                tk.Label(
                    card,
                    text=f"• {line}",
                    wraplength=316,
                    justify="left",
                    bg=self.BG_CARD,
                    fg=self.INK,
                    font=("Segoe UI", 9),
                ).pack(anchor="w", pady=(1, 2))

            raw_box = _RoundedBox(card, radius=12, bg="#F6F6EC", border=self.BORDER, border_width=1.2, padx=9, pady=7)
            tk.Label(
                raw_box.inner,
                text=raw_detail,
                wraplength=296,
                justify="left",
                bg="#F6F6EC",
                fg=self.INK_2,
                font=("Consolas", 8),
            ).pack(anchor="w")

            toggle_pill = _RoundedBox(card, radius=11, bg=self.BG_SKY, border=self.BORDER_SKY, border_width=1.2, padx=10, pady=4, cursor="hand2")
            toggle_pill.configure(width=152)
            toggle_lbl = tk.Label(
                toggle_pill.inner,
                text="Xem chi tiết kỹ thuật ▾",
                bg=self.BG_SKY,
                fg=self.SKY_TEXT,
                font=("Segoe UI", 8, "bold"),
                cursor="hand2",
            )
            toggle_lbl.pack()
            toggle_pill.pack(anchor="w", pady=(8, 0))

            def _toggle(_e=None, box=raw_box, lbl=toggle_lbl):
                if box.winfo_ismapped():
                    box.pack_forget()
                    lbl.configure(text="Xem chi tiết kỹ thuật ▾")
                else:
                    box.pack(fill="x", pady=(6, 0))
                    lbl.configure(text="Ẩn chi tiết kỹ thuật ▴")
                self.after_idle(self._refresh_layout)

            toggle_pill.bind_click(_toggle)

        self.after_idle(self._refresh_layout)
