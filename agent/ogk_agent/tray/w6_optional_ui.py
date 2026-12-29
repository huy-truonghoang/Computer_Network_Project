from __future__ import annotations

import math
import tkinter as tk
from typing import Callable
from contracts.daily_quota import DEFAULT_TIMEZONE
from contracts.display_time import format_timestamp

BG_MAIN = "#FBF8EF"
CARD_BG = "#FFFDF8"
BORDER_COLOR = "#E6E4D5"
TEXT_PRIMARY = "#243020"
TEXT_MUTED = "#6F7D6A"

GREEN_SOFT = "#F3F7CB"
GREEN_DARK = "#355210"
BLUE_SOFT = "#DFF4F7"
BLUE_TEXT = "#1B5461"
PURPLE_SOFT = "#FFE6EB"
PURPLE_TEXT = "#9E2A45"
AMBER_SOFT = "#FFF2D6"
AMBER_TEXT = "#9A5B0A"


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


class _RoundedCard(tk.Canvas):
    def __init__(
        self,
        parent: tk.Misc,
        radius: int = 16,
        bg: str = CARD_BG,
        border_color: str = BORDER_COLOR,
        border_width: float = 1.2,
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

    def _target_inner_width(self) -> int:
        avail = self.winfo_width() - self._padx * 2
        if avail > 10:
            return avail
        req = self.inner.winfo_reqwidth()
        return max(120, req)

    def _redraw(self) -> None:
        w = max(self.winfo_width(), 2)
        h = max(self.winfo_height(), 2)
        self.delete("bg_shape")
        bw = self.border_width
        offset = bw / 2.0 if bw > 0 else 0.0
        _draw_rounded_rect(
            self, offset, offset, w - offset, h - offset,
            self.radius, fill=self.fill_color, outline=self.border_color, width=bw, tag="bg_shape",
        )
        self.tag_lower("bg_shape")

    def _on_inner_configure(self, _event: tk.Event) -> None:
        req_h = self.inner.winfo_reqheight()
        self.configure(height=max(24, req_h + self._pady * 2))
        self.itemconfigure(self._win_id, width=self._target_inner_width())
        self._redraw()

    def _on_self_configure(self, event: tk.Event) -> None:
        inner_w = max(1, event.width - self._padx * 2)
        self.itemconfigure(self._win_id, width=inner_w)
        req_h = self.inner.winfo_reqheight()
        if req_h > 0:
            self.configure(height=max(24, req_h + self._pady * 2))
        self._redraw()

    def set_palette(self, bg: str | None = None, border_color: str | None = None, border_width: float | None = None) -> None:
        if bg is not None:
            self.fill_color = bg
            self.inner.configure(bg=bg)
            for child in self.inner.winfo_children():
                if "bg" in child.keys() and not isinstance(child, (tk.Canvas, _RoundedProgressBar)):
                    child.configure(bg=bg)
        if border_color is not None:
            self.border_color = border_color
        if border_width is not None:
            self.border_width = border_width
        self._redraw()

    def bind_click(self, callback: Callable) -> None:
        def _bind_recursive(widget: tk.Misc) -> None:
            widget.bind("<Button-1>", callback)
            for child in widget.winfo_children():
                _bind_recursive(child)

        _bind_recursive(self)


class _RoundedProgressBar(tk.Canvas):
    def __init__(
        self,
        parent: tk.Misc,
        height: int = 8,
        track_color: str = "#E2E8F0",
        fill_color: str = GREEN_DARK,
        bg: str = CARD_BG,
    ) -> None:
        super().__init__(parent, height=height, bg=bg, highlightthickness=0, bd=0)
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


def _make_header(win: tk.Toplevel, title: str, tag_text: str, accent_bg: str, accent_fg: str) -> None:
    win.title(title)
    win.geometry("410x540")
    win.minsize(370, 470)
    win.configure(bg=BG_MAIN)

    top_bar = tk.Frame(win, bg=CARD_BG, padx=14, pady=12)
    top_bar.pack(fill="x")

    left = tk.Frame(top_bar, bg=CARD_BG)
    left.pack(side="left", fill="x", expand=True)
    tk.Label(left, text=title, bg=CARD_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 12, "bold")).pack(anchor="w")
    tk.Label(left, text=tag_text, bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 8)).pack(anchor="w", pady=(1, 0))

    close_pill = _RoundedCard(
        top_bar, radius=10, bg=accent_bg, border_color=accent_bg, border_width=0, padx=12, pady=5, cursor="hand2"
    )
    close_pill.pack(side="right")
    tk.Label(close_pill.inner, text="Đóng", bg=accent_bg, fg=accent_fg, font=("Segoe UI", 9, "bold")).pack()
    close_pill.bind_click(lambda _e: win.destroy())

    tk.Frame(win, bg=BORDER_COLOR, height=1).pack(fill="x")


def _is_connected(state: dict | None) -> bool:
    if not isinstance(state, dict) or not state:
        return False
    if "connected" in state:
        return bool(state["connected"])
    return True


def open_app_budget_sheet(parent: tk.Misc, state: dict | None = None,
                          latest: Callable[[], dict] | None = None) -> tk.Toplevel:
    """F1.07 — Ngân sách thời gian độc lập theo nhóm ứng dụng."""
    win = tk.Toplevel(parent)
    win.transient(parent)
    _make_header(win, "Ngân sách nhóm ứng dụng", "Mục phụ · F1.07", BLUE_SOFT, BLUE_TEXT)

    body = tk.Frame(win, bg=BG_MAIN, padx=14, pady=12)
    body.pack(fill="both", expand=True)

    budgets = (state or {}).get("app_budgets")

    widgets = {}
    if not budgets:
        offline_card = _RoundedCard(body, radius=16, bg=CARD_BG, border_color=BORDER_COLOR, border_width=1.2, padx=14, pady=14)
        offline_card.pack(fill="x", pady=(0, 10))
        tk.Label(
            offline_card.inner,
            text="Chưa có ngân sách ứng dụng",
            bg=CARD_BG,
            fg=AMBER_TEXT,
            font=("Segoe UI", 10, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            offline_card.inner,
            text="Ba/Mẹ có thể đặt hạn mức trên Dashboard.",
            bg=CARD_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9),
            wraplength=330,
            justify="left",
            anchor="w",
        ).pack(fill="x", pady=(4, 0))
    else:
        for key, item in budgets.items():
            group = {"study": "Học tập", "game": "Trò chơi"}[key]
            color = item.get("color", BLUE_TEXT)
            track = item.get("track", BLUE_SOFT)

            card = _RoundedCard(body, radius=16, bg=CARD_BG, border_color=BORDER_COLOR, border_width=1.2, padx=14, pady=12)
            card.pack(fill="x", pady=(0, 10))

            row = tk.Frame(card.inner, bg=CARD_BG)
            row.pack(fill="x")
            tk.Label(row, text=group, bg=CARD_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 10, "bold")).pack(side="left")
            value = tk.Label(row, bg=CARD_BG, fg=color, font=("Segoe UI", 9, "bold"))
            value.pack(side="right")

            bar = _RoundedProgressBar(card.inner, height=9, track_color=track, fill_color=color, bg=CARD_BG)
            bar.pack(fill="x", pady=(8, 4))
            detail = tk.Label(card.inner, bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 8))
            detail.pack(anchor="w")
            widgets[key] = value, bar, detail

    def render():
        current = ((latest() if latest else state) or {}).get("app_budgets") or {}
        if current.keys() != widgets.keys():
            note_text.set("Nhóm ứng dụng đã thay đổi. Mở lại để cập nhật.")
            return
        for key, (value, bar, detail) in widgets.items():
            item = current[key]
            used = int(item["used_seconds"])
            limit = item["limit_seconds"]
            remaining = item["remaining_seconds"]
            cap = "∞" if limit is None else str(limit // 60) + " phút"
            value.configure(text=f"{used // 60}:{used % 60:02d} / {cap}")
            bar.set_progress(0 if limit is None else 1 if limit == 0 else min(1, used / limit))
            detail.configure(text="Không giới hạn theo nhóm" if remaining is None else f"Còn {math.ceil(remaining)} giây")
        if latest:
            win.after(1000, render)

    note_text = tk.StringVar(win, "Hạn mức chung và lịch sử dụng vẫn áp dụng.")
    render()
    note = _RoundedCard(body, radius=14, bg=BLUE_SOFT, border_color="#C7DCFC", border_width=1, padx=12, pady=10)
    note.pack(fill="x", pady=(4, 0))
    tk.Label(
        note.inner,
        textvariable=note_text,
        bg=BLUE_SOFT,
        fg=BLUE_TEXT,
        font=("Segoe UI", 9),
        wraplength=330,
        justify="left",
        anchor="w",
    ).pack(fill="x")
    return win


def open_reward_sheet(parent: tk.Misc, state: dict | None = None, on_notify: Callable[[str], bool] | None = None) -> tk.Toplevel:
    """F1.08 — Nhiệm vụ và thưởng thêm thời gian từ Ba/Mẹ."""
    win = tk.Toplevel(parent)
    win.transient(parent)
    _make_header(win, "Nhiệm vụ & Thưởng giờ", "Mục phụ · F1.08", GREEN_SOFT, GREEN_DARK)

    body = tk.Frame(win, bg=BG_MAIN, padx=14, pady=12)
    body.pack(fill="both", expand=True)

    connected = _is_connected(state)
    tasks = (state or {}).get("reward_tasks") if connected else None

    if not connected or not tasks:
        offline_card = _RoundedCard(body, radius=16, bg=CARD_BG, border_color=BORDER_COLOR, border_width=1.2, padx=14, pady=14)
        offline_card.pack(fill="x", pady=(0, 10))
        tk.Label(
            offline_card.inner,
            text="Chưa có nhiệm vụ",
            bg=CARD_BG,
            fg=AMBER_TEXT,
            font=("Segoe UI", 10, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            offline_card.inner,
            text="Ba/Mẹ có thể giao nhiệm vụ trên Dashboard.",
            bg=CARD_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9),
            wraplength=330,
            justify="left",
            anchor="w",
        ).pack(fill="x", pady=(4, 0))
        return win

    if len(tasks) >= 2:
        canvas = tk.Canvas(body, bg=BG_MAIN, highlightthickness=0)
        scroll = tk.Scrollbar(body, command=canvas.yview)
        scroll.pack(side="right", fill="y")
        canvas.configure(yscrollcommand=scroll.set)
        canvas.pack(fill="both", expand=True)
        body = tk.Frame(canvas, bg=BG_MAIN)
        panel = canvas.create_window(0, 0, anchor="nw", window=body)
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(panel, width=e.width))
        body.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))

    _MAX_EVIDENCE_FILES = 5
    _MAX_EVIDENCE_BYTES = 5 * 1024 * 1024
    selected_by_task_id: dict[str, list[dict[str, object]]] = {}
    file_frames: dict[str, tk.Frame] = {}
    count_labels: dict[str, tk.Label] = {}
    card_bg_by_tid: dict[str, str] = {}

    def _render_files_for_task(task_id: str) -> None:
        frame = file_frames.get(task_id)
        if frame is None:
            return
        for child in frame.winfo_children():
            child.destroy()
        items = selected_by_task_id.get(task_id, [])
        bg = card_bg_by_tid.get(task_id, CARD_BG)
        cnt_lbl = count_labels.get(task_id)
        if cnt_lbl is not None:
            cnt_lbl.configure(text=f"({len(items)}/{_MAX_EVIDENCE_FILES} tệp)" if items else "")
        for idx, item in enumerate(items):
            size_kb = int(item.get("size_bytes") or 0) / 1024
            line = tk.Frame(frame, bg=bg)
            line.pack(fill="x", pady=(2, 0))
            tk.Label(
                line,
                text=f"📎 {item['filename']} ({size_kb:.1f} KB)",
                bg=bg,
                fg=TEXT_MUTED,
                font=("Segoe UI", 8),
                wraplength=220,
                justify="left",
                anchor="w",
            ).pack(side="left", fill="x", expand=True)
            tk.Button(
                line,
                text="✕",
                bg=PURPLE_SOFT,
                fg=PURPLE_TEXT,
                relief="flat",
                bd=0,
                font=("Segoe UI", 8, "bold"),
                padx=5,
                pady=1,
                cursor="hand2",
                command=lambda tid=task_id, fi=idx: _remove_file_for_task(tid, fi),
            ).pack(side="right", padx=(4, 0))

    def _remove_file_for_task(task_id: str, file_idx: int) -> bool:
        items = selected_by_task_id.get(task_id)
        if items is None or not 0 <= file_idx < len(items):
            return False
        items.pop(file_idx)
        _render_files_for_task(task_id)
        return True

    def _add_files_for_task(task_id: str, paths: list[str] | tuple[str, ...], *, show_dialogs: bool = True) -> tuple[int, str | None]:
        import base64
        from pathlib import Path
        from tkinter import messagebox

        items = selected_by_task_id.setdefault(task_id, [])
        chosen = [str(p) for p in paths if str(p).strip()]
        if not chosen:
            return 0, None
        if len(items) >= _MAX_EVIDENCE_FILES or len(items) + len(chosen) > _MAX_EVIDENCE_FILES:
            msg = f"Mỗi nhiệm vụ chỉ được đính kèm tối đa {_MAX_EVIDENCE_FILES} tệp minh chứng."
            if show_dialogs:
                messagebox.showwarning("Minh chứng", msg, parent=win)
            return 0, msg
        staged: list[dict[str, object]] = []
        for chosen_path in chosen:
            p = Path(chosen_path)
            try:
                raw = p.read_bytes()
            except OSError:
                msg = f"Không đọc được tệp: {p.name}"
                if show_dialogs:
                    messagebox.showwarning("Minh chứng", msg, parent=win)
                return 0, msg
            if not 1 <= len(raw) <= _MAX_EVIDENCE_BYTES:
                msg = f"Tệp '{p.name}' phải có dung lượng từ 1 byte đến 5 MB."
                if show_dialogs:
                    messagebox.showwarning("Minh chứng", msg, parent=win)
                return 0, msg
            if not (raw.startswith(b"\xff\xd8\xff") or raw.startswith(b"\x89PNG\r\n\x1a\n") or raw.startswith(b"%PDF-")):
                msg = f"Tệp '{p.name}' không đúng định dạng JPG, PNG hoặc PDF."
                if show_dialogs:
                    messagebox.showwarning("Minh chứng", msg, parent=win)
                return 0, msg
            staged.append({
                "filename": p.name[:120],
                "content_base64": base64.b64encode(raw).decode("ascii"),
                "size_bytes": len(raw),
            })
        items.extend(staged)
        _render_files_for_task(task_id)
        return len(staged), None

    def _pick_files_for_task(task_id: str) -> None:
        from tkinter import filedialog
        chosen = filedialog.askopenfilenames(
            parent=win,
            title="Chọn tối đa 5 tệp minh chứng (JPG, PNG, PDF ≤ 5 MB mỗi tệp)",
            filetypes=[("Ảnh & PDF", "*.jpg *.jpeg *.png *.pdf")],
        )
        if chosen:
            _add_files_for_task(task_id, chosen, show_dialogs=True)

    def _submit_task_by_id(task_id: str) -> bool:
        if not callable(on_notify):
            return False
        items = selected_by_task_id.get(task_id, [])
        payload_items = [
            {"filename": str(it["filename"]), "content_base64": str(it["content_base64"])}
            for it in items
        ]
        if payload_items:
            try:
                ok = bool(on_notify(task_id, payload_items))
            except TypeError:
                ok = bool(on_notify(task_id))
        else:
            ok = bool(on_notify(task_id))
        if ok and win.winfo_exists():
            win.destroy()
        return ok

    win._selected_by_task_id = selected_by_task_id  # type: ignore[attr-defined]
    win._add_files_for_task = _add_files_for_task  # type: ignore[attr-defined]
    win._remove_file_for_task = _remove_file_for_task  # type: ignore[attr-defined]
    win._submit_task = _submit_task_by_id  # type: ignore[attr-defined]

    for task in tasks:
        tid = str(task.get("id") or "")
        status = str(task.get("status", "pending")).lower()
        is_done = status in ("acked", "done", "đã thưởng")
        card_bg = GREEN_SOFT if is_done else CARD_BG
        border_c = "#C9E6D4" if is_done else BORDER_COLOR
        card_bg_by_tid[tid] = card_bg

        card = _RoundedCard(body, radius=16, bg=card_bg, border_color=border_c, border_width=1.2, padx=14, pady=12)
        card.pack(fill="x", pady=(0, 10))

        top_row = tk.Frame(card.inner, bg=card_bg)
        top_row.pack(fill="x")
        tk.Label(top_row, text=str(task.get("title", "Nhiệm vụ")), wraplength=200, justify="left", bg=card_bg, fg=TEXT_PRIMARY, font=("Segoe UI", 10, "bold")).pack(side="left")
        tk.Label(top_row, text=f"+{int(task.get('reward_min', 15))} phút", bg=card_bg, fg=GREEN_DARK, font=("Segoe UI", 9, "bold")).pack(side="right")

        state_txt = {"pending": "Chờ em hoàn thành", "submitted": "Chờ Ba/Mẹ duyệt",
                     "approved": "Đã duyệt · chờ thiết bị xác nhận", "acked": "Đã cộng thưởng",
                     "failed": "Chưa xác nhận được thưởng"}.get(status, status)
        tk.Label(card.inner, text=state_txt, bg=card_bg, fg=TEXT_MUTED, font=("Segoe UI", 8)).pack(anchor="w", pady=(4, 0))
        zone = (state or {}).get("timezone", DEFAULT_TIMEZONE)
        for label, field in (("Giao", "created_at"), ("Hoàn thành", "completed_at"), ("Duyệt", "approved_at")):
            if task.get(field):
                tk.Label(card.inner, text=f"{label}: {format_timestamp(task[field], zone)}", bg=card_bg, fg=TEXT_MUTED, font=("Segoe UI", 8)).pack(anchor="w")

        if status == "pending" and callable(on_notify) and tid:
            selected_by_task_id[tid] = []
            ev_row = tk.Frame(card.inner, bg=card_bg)
            ev_row.pack(fill="x", pady=(6, 0))
            cnt_lbl = tk.Label(ev_row, text="", bg=card_bg, fg=TEXT_MUTED, font=("Segoe UI", 8))
            count_labels[tid] = cnt_lbl

            attach_btn = tk.Button(
                ev_row,
                text="Đính kèm minh chứng",
                bg=BLUE_SOFT,
                fg=BLUE_TEXT,
                relief="flat",
                bd=0,
                font=("Segoe UI", 8, "bold"),
                padx=8,
                pady=3,
                cursor="hand2",
                command=lambda task_id=tid: _pick_files_for_task(task_id),
            )
            attach_btn.pack(side="left")
            cnt_lbl.pack(side="left", padx=(6, 0))

            files_box = tk.Frame(card.inner, bg=card_bg)
            files_box.pack(fill="x", pady=(2, 0))
            file_frames[tid] = files_box

            btn = _RoundedCard(card.inner, radius=10, bg=GREEN_SOFT, border_color=GREEN_DARK, border_width=1, padx=8, pady=5, cursor="hand2")
            btn.pack(anchor="w", pady=(8, 0))
            tk.Label(btn.inner, text="Báo đã hoàn thành", bg=GREEN_SOFT, fg=GREEN_DARK, font=("Segoe UI", 8, "bold")).pack()
            btn.bind_click(lambda _e, task_id=tid: _submit_task_by_id(task_id))

    return win


def open_totp_sheet(parent: tk.Misc, state: dict | None = None) -> tk.Toplevel:
    """F5.02 — Giao diện trạng thái và xác thực OTP hai yếu tố (TOTP)."""
    win = tk.Toplevel(parent)
    win.transient(parent)
    _make_header(win, "Xác thực 2 bước (TOTP)", "Mục phụ · F5.02", PURPLE_SOFT, PURPLE_TEXT)

    body = tk.Frame(win, bg=BG_MAIN, padx=14, pady=12)
    body.pack(fill="both", expand=True)

    enabled = bool((state or {}).get("totp_enabled", False))
    status_card = _RoundedCard(body, radius=16, bg=CARD_BG, border_color=BORDER_COLOR, border_width=1.2, padx=14, pady=12)
    status_card.pack(fill="x", pady=(0, 10))
    tk.Label(status_card.inner, text="Trạng thái bảo mật phụ huynh", bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 9, "bold"), anchor="w").pack(fill="x")
    tk.Label(
        status_card.inner,
        text="Đã bật xác thực OTP" if enabled else "Chưa kích hoạt (tùy chọn nâng cao)",
        bg=CARD_BG,
        fg=GREEN_DARK if enabled else PURPLE_TEXT,
        font=("Segoe UI", 10, "bold"),
        anchor="w",
        wraplength=330,
        justify="left",
    ).pack(fill="x", pady=(4, 0))

    otp_card = _RoundedCard(body, radius=16, bg=CARD_BG, border_color=BORDER_COLOR, border_width=1.2, padx=14, pady=12)
    otp_card.pack(fill="x", pady=(0, 10))
    tk.Label(otp_card.inner, text="Thử nghiệm kiểm tra mã OTP (6 số)", bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 9, "bold"), anchor="w").pack(fill="x", pady=(0, 6))

    input_box = _RoundedCard(otp_card.inner, radius=10, bg=BG_MAIN, border_color="#CBD8D0", border_width=1.2, padx=10, pady=6)
    input_box.pack(fill="x")
    otp_entry = tk.Entry(
        input_box.inner,
        bg=BG_MAIN,
        fg=TEXT_PRIMARY,
        relief="flat",
        bd=0,
        width=12,
        font=("Segoe UI", 11),
        insertbackground=TEXT_PRIMARY,
    )
    otp_entry.pack(fill="x", expand=True)

    result_lbl = tk.Label(otp_card.inner, text="", bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 9), anchor="w", wraplength=330, justify="left")
    result_lbl.pack(fill="x", pady=(6, 0))

    def _check_otp() -> None:
        code = otp_entry.get().strip()
        if len(code) == 6 and code.isdigit():
            result_lbl.configure(text="Định dạng hợp lệ (chờ server xác thực).", fg=GREEN_DARK)
        else:
            result_lbl.configure(text="Vui lòng nhập đúng 6 chữ số OTP.", fg=AMBER_TEXT)

    verify_btn = _RoundedCard(otp_card.inner, radius=12, bg=PURPLE_SOFT, border_color=PURPLE_TEXT, border_width=1.2, padx=10, pady=8, cursor="hand2")
    verify_btn.pack(fill="x", pady=(8, 0))
    tk.Label(verify_btn.inner, text="Kiểm tra định dạng OTP", bg=PURPLE_SOFT, fg=PURPLE_TEXT, font=("Segoe UI", 9, "bold")).pack(fill="x")
    verify_btn.bind_click(lambda _e: _check_otp())

    return win


def build_optional_section(
    parent: tk.Misc,
    state_getter: Callable[[], dict],
    on_notify: Callable[[str], None] | None = None,
) -> tk.Frame:
    """Tạo khối Mục phụ (Tuần 6) để gắn đồng bộ ở mọi tab."""
    wrap = tk.Frame(parent, bg=BG_MAIN)

    tk.Label(
        wrap,
        text="Mục phụ (Tuần 6)",
        bg=BG_MAIN,
        fg=TEXT_MUTED,
        font=("Segoe UI", 9, "bold"),
    ).pack(anchor="w", pady=(8, 6))

    opt_row = tk.Frame(wrap, bg=BG_MAIN)
    opt_row.pack(fill="x")
    opt_row.columnconfigure((0, 1, 2), weight=1, uniform="opt_col")

    opt_specs = [
        ("Nhóm app", BLUE_SOFT, BLUE_TEXT, lambda: open_app_budget_sheet(wrap.winfo_toplevel(), state_getter()), 0),
        ("Thưởng giờ", GREEN_SOFT, GREEN_DARK, lambda: open_reward_sheet(wrap.winfo_toplevel(), state_getter(), on_notify), 1),
        ("OTP / TOTP", PURPLE_SOFT, PURPLE_TEXT, lambda: open_totp_sheet(wrap.winfo_toplevel(), state_getter()), 2),
    ]

    for label_txt, bg_c, fg_c, opener, col_i in opt_specs:
        chip = _RoundedCard(
            opt_row,
            radius=12,
            bg=bg_c,
            border_color=bg_c,
            border_width=0,
            padx=6,
            pady=8,
            cursor="hand2",
        )
        chip.configure(width=90)
        chip.grid(row=0, column=col_i, sticky="ew", padx=(0 if col_i == 0 else 4, 0))
        tk.Label(chip.inner, text=label_txt, bg=bg_c, fg=fg_c, font=("Segoe UI", 9, "bold")).pack()
        chip.bind_click(lambda _e, fn=opener: fn())

    return wrap
