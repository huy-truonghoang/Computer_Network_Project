from __future__ import annotations

import tkinter as tk
from datetime import datetime, timedelta, timezone
from tkinter import messagebox, ttk

from agent.ogk_agent.tray.activity import send_command


def request_rows(rows: list[dict]) -> list[dict]:
    return [{
        **row,
        "kind": "time_extension" if row.get("request_type") == "extra_time" else "unblock",
        "minutes": row.get("requested_minutes"),
        "subject": row.get("target") or "Quota",
        "note": row.get("reason"),
        "parent_reply": row.get("review_note"),
    } for row in rows]


def build_synced_report(period: str = "today", tz_offset_hours: int = 7) -> dict:
    response, _ = send_command("get_report", payload={"period": "week" if period == "week" else "day", "tz_offset": tz_offset_hours})
    live = bool(response and response.get("ok"))
    data = response["data"] if live else {}
    report = data.get("report", {})
    now = datetime.now(timezone(timedelta(hours=tz_offset_hours)))
    return {
        "period": period,
        "tz_label": f"UTC{tz_offset_hours:+d}",
        "generated_at": now.strftime("%H:%M:%S %d/%m/%Y"),
        "is_live": live,
        "quota_status": "Đã đồng bộ" if live else "Chưa kết nối Agent",
        "summary": {
            "used_minutes": report.get("total_duration_sec", 0) // 60,
            "blocks_count": report.get("blocks", {}).get("total", 0),
            "requests_count": report.get("requests", {}).get("total", 0),
        },
        "top_items": [
            {"name": row["subject"], "kind": kind, "minutes": row["duration_sec"] // 60}
            for key, kind in (("top_apps", "app"), ("top_domains", "domain"))
            for row in report.get(key, [])
        ],
        "blocks": [
            {"subject": row["subject"], "reason": row["type"], "at": "", "set_by": ""}
            for row in report.get("blocks", {}).get("top_blocked", [])
        ],
        "requests": request_rows(data.get("requests", [])),
        "audit_log": [{**row, "at": row.get("created_at")} for row in data.get("audits", [])],
    }


class T12ReportWindow(tk.Toplevel):
    """Cửa sổ Báo cáo & Lịch sử quy định T12 (dùng chung dữ liệu cho Child & Parent, rộng >= 360px)."""

    def __init__(self, parent: tk.Misc, initial_role: str = "child") -> None:
        super().__init__(parent)
        self.title("OpenGuard Kids — Báo cáo & Quy định (T12)")
        self.geometry("380x660")
        self.minsize(360, 540)
        self.configure(bg="#F6F9F7")

        self.role_var = tk.StringVar(value=initial_role)
        self.period_var = tk.StringVar(value="today")
        self.tz_var = tk.StringVar(value="+7")
        self.meta_var = tk.StringVar(value="")
        self.report_data: dict = {}

        self._build_ui()
        self.reload_data()

    def _build_ui(self) -> None:
        head = tk.Frame(self, bg="#FFFFFF", padx=12, pady=10)
        head.pack(fill="x")

        tk.Label(
            head,
            text="Báo cáo hoạt động & Lịch sử luật",
            bg="#FFFFFF",
            fg="#1E293B",
            font=("Segoe UI", 12, "bold"),
        ).pack(anchor="w")

        role_bar = tk.Frame(head, bg="#FFFFFF")
        role_bar.pack(fill="x", pady=(8, 0))
        ttk.Radiobutton(
            role_bar,
            text="Góc của trẻ (Child view)",
            variable=self.role_var,
            value="child",
            command=self._render_content,
        ).pack(side="left")
        ttk.Radiobutton(
            role_bar,
            text="Phụ huynh (Parent view)",
            variable=self.role_var,
            value="parent",
            command=self._render_content,
        ).pack(side="right")

        flt = tk.Frame(self, bg="#F6F9F7", padx=12, pady=8)
        flt.pack(fill="x")

        tk.Label(flt, text="Kỳ:", bg="#F6F9F7", font=("Segoe UI", 9, "bold")).pack(side="left")
        cb_period = ttk.Combobox(flt, textvariable=self.period_var, values=["today", "week"], state="readonly", width=7)
        cb_period.pack(side="left", padx=(4, 8))
        cb_period.bind("<<ComboboxSelected>>", lambda e: self.reload_data())

        tk.Label(flt, text="TZ:", bg="#F6F9F7", font=("Segoe UI", 9, "bold")).pack(side="left")
        cb_tz = ttk.Combobox(flt, textvariable=self.tz_var, values=["+7", "+0", "+9"], state="readonly", width=5)
        cb_tz.pack(side="left", padx=(4, 8))
        cb_tz.bind("<<ComboboxSelected>>", lambda e: self.reload_data())

        ttk.Button(flt, text="Làm mới", command=self.reload_data).pack(side="right")

        scroll_wrap = tk.Frame(self, bg="#F6F9F7")
        scroll_wrap.pack(fill="both", expand=True, padx=12)

        self.canvas = tk.Canvas(scroll_wrap, bg="#F6F9F7", highlightthickness=0)
        sb = ttk.Scrollbar(scroll_wrap, orient="vertical", command=self.canvas.yview)
        self.content = tk.Frame(self.canvas, bg="#F6F9F7")

        self.content.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.create_window((0, 0), window=self.content, anchor="nw", width=334)
        self.canvas.configure(yscrollcommand=sb.set)

        self.canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        foot = tk.Frame(self, bg="#FFFFFF", padx=12, pady=8)
        foot.pack(fill="x", side="bottom")
        tk.Label(foot, textvariable=self.meta_var, bg="#FFFFFF", fg="#64748B", font=("Segoe UI", 8)).pack(anchor="w")
        ttk.Button(foot, text="Xóa dữ liệu xem hiện tại", command=self.clear_current_view).pack(fill="x", pady=(6, 0))

    def reload_data(self) -> None:
        tz_hours = int(self.tz_var.get() or "+7")
        self.report_data = build_synced_report(self.period_var.get(), tz_hours)
        src = "Server trực tiếp" if self.report_data.get("is_live") else "Chưa tải được báo cáo"
        self.meta_var.set(f"{src} · {self.report_data.get('tz_label')} · {self.report_data.get('generated_at')}")
        self._render_content()

    def clear_current_view(self) -> None:
        if not messagebox.askyesno(
            "Xác nhận xóa dữ liệu xem",
            "Xóa các mục báo cáo và lịch sử luật đang hiển thị trên khung nhìn này?",
            parent=self,
        ):
            return
        self.report_data["quota_status"] = "Chưa cấp phút"
        self.report_data["summary"] = {"used_minutes": 0, "blocks_count": 0, "requests_count": 0}
        self.report_data["top_items"] = []
        self.report_data["blocks"] = []
        self.report_data["requests"] = []
        self.report_data["audit_log"] = []
        self._render_content()

    def _card(self, title: str, bg: str = "#FFFFFF") -> tk.Frame:
        frame = tk.Frame(
            self.content,
            bg=bg,
            padx=10,
            pady=10,
            highlightbackground="#E3EBE6",
            highlightthickness=1,
        )
        frame.pack(fill="x", pady=(0, 10))
        tk.Label(frame, text=title, bg=bg, fg="#1E293B", font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(0, 6))
        return frame

    def _render_content(self) -> None:
        for child in self.content.winfo_children():
            child.destroy()

        role = self.role_var.get()
        summary = self.report_data.get("summary") or {}
        quota_st = self.report_data.get("quota_status") or "Chưa cấp phút"

        c_sum = self._card("Báo cáo của trẻ" if role == "child" else "Báo cáo tổng hợp (Parent)")
        tk.Label(
            c_sum,
            text=(
                f"• Trạng thái phút: {quota_st}\n"
                f"• Thời gian ghi nhận: {summary.get('used_minutes', 0)} phút\n"
                f"• Số lần chặn: {summary.get('blocks_count', 0)} · Yêu cầu: {summary.get('requests_count', 0)}"
            ),
            bg="#FFFFFF",
            fg="#334155",
            font=("Segoe UI", 9),
            justify="left",
        ).pack(anchor="w")

        c_top = self._card("Hoạt động & tên miền / ứng dụng")
        top_items = self.report_data.get("top_items") or []
        if not top_items:
            tk.Label(c_top, text="Chưa có dữ liệu hoạt động.", bg="#FFFFFF", fg="#64748B", font=("Segoe UI", 9)).pack(
                anchor="w"
            )
        else:
            for item in top_items:
                st_txt = " [Đang chặn]" if item.get("blocked") else f" · {item.get('minutes', 0)}p"
                tk.Label(
                    c_top,
                    text=f"• {item.get('name', '-')} · {item.get('kind', 'mục')}{st_txt}",
                    bg="#FFFFFF",
                    fg="#1E293B",
                    font=("Segoe UI", 9),
                    anchor="w",
                ).pack(fill="x")

        c_aud = self._card("Lịch sử thay đổi quy định (Audit)", bg="#FEF5E7")
        audit_rows = self.report_data.get("audit_log") or []
        if not audit_rows:
            tk.Label(
                c_aud,
                text="Chưa có lịch sử thay đổi quy định.",
                bg="#FEF5E7",
                fg="#64748B",
                font=("Segoe UI", 9),
            ).pack(anchor="w")
        else:
            for row in audit_rows:
                line = (
                    f"v{row.get('policy_version', '?')} · {row.get('action', '')}: "
                    f"{row.get('old_val', '-')} → {row.get('new_val', '-')}"
                )
                if role == "parent":
                    line += f"\n  Người đặt: {row.get('actor', 'Phụ huynh')} · IP: {row.get('ip', '-')} · {row.get('at', '')}"
                else:
                    line += f"\n  Bởi: {row.get('actor', 'Phụ huynh')} · {row.get('at', '')}"
                tk.Label(
                    c_aud,
                    text=line,
                    bg="#FEF5E7",
                    fg="#1E293B",
                    font=("Segoe UI", 9),
                    justify="left",
                    anchor="w",
                ).pack(fill="x", pady=(0, 6))