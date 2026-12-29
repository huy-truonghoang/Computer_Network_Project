from __future__ import annotations

import json
from http.client import HTTPConnection, HTTPException
import os
import secrets
import string
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

app = FastAPI(title="OpenGuard Kids - Dashboard & Dataset (Tuần 2 & Tuần 3)")
REPORTS_PORT = int(os.environ.get("OGK_REPORTS_PORT", "8000"))

# Tự động dò đường dẫn templates & data dù chạy từ repo gốc hay thư mục dashboard
HERE = Path(__file__).resolve().parent
SERVER_DIR = HERE.parent
REPO_ROOT = SERVER_DIR.parent.parent

TEMPLATES_DIR = SERVER_DIR / "templates"
CLASSIFICATION_FILE = REPO_ROOT / "data" / "classification" / "domains_classification.json"
TEST_DOMAINS_FILE = REPO_ROOT / "data" / "test_domains" / "test_domains_w2.json"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

with CLASSIFICATION_FILE.open("r", encoding="utf-8") as f:
    DATASET = json.load(f)

with TEST_DOMAINS_FILE.open("r", encoding="utf-8") as f:
    TEST_DOMAINS = json.load(f)

DAYS = ["T2", "T3", "T4", "T5", "T6", "T7", "CN"]

STATE = {
    "connected": False,
    "child_name": "",
    "age": None,
    "age_group": "6-11",
    "device_name": "",
    "device_id": "",
    "policy_id": "pol-default-6-11",
    "policy_version": 1,
    "weekday_quota_min": 0,
    "weekend_quota_min": 0,
    "daily_quota_min": 0,
    "used_min": 0,
    "bonus_min": 0,
    "entertainment_quota_min": 0,
    "entertainment_used_min": 0,
    "schedule_matrix": [[0 for _ in range(48)] for _ in range(7)],
    "pairing": {
        "code": "",
        "expires_at": "",
        "consent_recorded": False,
    },
    "weekly_usage": [{"day": d, "minutes": 0} for d in DAYS],
    "today_schedules": [],
    "top_apps": [],
    "top_domains": [],
    "last_block": None,
    "requests": [],
    "audit_log": [],
}


class AgentSyncPayload(BaseModel):
    child_name: str = ""
    age: int | None = None
    device_name: str = ""
    device_id: str = ""
    used_min: int | None = None
    daily_quota_min: int | None = None
    entertainment_quota_min: int | None = None
    entertainment_used_min: int | None = None
    last_block_reason: str | None = None
    last_block_set_by: str | None = None
    last_block_subject: str | None = None


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _format_hm(total_min: int) -> str:
    h, m = divmod(max(0, total_min), 60)
    if h and m:
        return f"{h}g {m}p"
    if h:
        return f"{h}g"
    return f"{m}p"


def evaluate_domain(domain: str) -> dict:
    clean = domain.strip().lower()
    from agent.ogk_agent.dns.domain_rules import is_nt6_exempt
    if is_nt6_exempt(clean, {r["domain"]: r for r in DATASET["items"]}):
        return {"domain": clean, "action": "allow", "reason": "Miễn chặn vĩnh viễn cổng giáo dục (NT6)"}
    for item in DATASET["items"]:
        d = item["domain"].lower()
        if clean == d or clean.endswith("." + d):
            act = "allow" if item["default_action_6_11"] in ("allow", "quota_limited", "schedule_limited") else "block"
            return {"domain": clean, "action": act, "category": item["category"], "reason": f"Theo phân loại {item['category']}"}
    return {"domain": clean, "action": "allow", "category": "unlisted", "reason": "Không nằm trong danh sách chặn"}


def fetch_parent_report(request: Request, child_id: int, period: str) -> dict | None:
    session = request.cookies.get("session_id")
    if not session or not session.isascii() or not all(c.isalnum() or c in "-_" for c in session):
        return None
    connection = HTTPConnection("127.0.0.1", REPORTS_PORT, timeout=3)
    try:
        connection.request(
            "GET", f"/children/{child_id}/reports?period={period}&timezone=Asia%2FHo_Chi_Minh",
            headers={"Cookie": f"session_id={session}"},
        )
        response = connection.getresponse()
        return json.loads(response.read()) if response.status == 200 else None
    except (OSError, HTTPException, ValueError):
        return None
    finally:
        connection.close()


@app.get("/", response_class=HTMLResponse)
def home(request: Request, tab: str = "overview", view: str = "parent",
         child_id: int | None = None, period: Literal["day", "week"] = "day"):
    report = fetch_parent_report(request, child_id, period) if tab == "reports" and view == "parent" and child_id else None
    total_quota = STATE["daily_quota_min"] + STATE["bonus_min"]
    remaining_min = max(0, total_quota - STATE["used_min"])
    ent_remaining = max(0, STATE["entertainment_quota_min"] - STATE["entertainment_used_min"])
    pending_count = sum(1 for r in STATE["requests"] if r["status"] == "pending")
    used_pct = min(100, round((STATE["used_min"] / total_quota) * 100)) if total_quota > 0 else 0
    ent_pct = (
        min(100, round((ent_remaining / STATE["entertainment_quota_min"]) * 100))
        if STATE["entertainment_quota_min"] > 0
        else 0
    )
    active_slots = sum(sum(row) for row in STATE["schedule_matrix"])

    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "state": STATE,
            "report": report,
            "report_child_id": child_id,
            "report_period": period,
            "dataset": {**DATASET, "fp_edu_benchmark_count": TEST_DOMAINS["edu_fp_benchmark_count"]},
            "days": DAYS,
            "tab": tab,
            "view": view,
            "family_url": f"http://127.0.0.1:{REPORTS_PORT}/family" if request.url.hostname in ("localhost", "127.0.0.1") else "/family",
            "remaining_min": remaining_min,
            "used_hm": _format_hm(STATE["used_min"]) if total_quota > 0 else "—",
            "total_quota_hm": _format_hm(total_quota) if total_quota > 0 else "—",
            "ent_remaining": f"{ent_remaining}p" if STATE["entertainment_quota_min"] > 0 else "—",
            "ent_quota": f"{STATE['entertainment_quota_min']}p" if STATE["entertainment_quota_min"] > 0 else "—",
            "pending_count": pending_count,
            "used_pct": used_pct,
            "ent_pct": ent_pct,
            "active_slots": active_slots,
        },
    )


@app.post("/parent/pairing/generate")
def generate_pairing_code():
    alphabet = string.ascii_uppercase + string.digits
    code = "".join(secrets.choice(alphabet) for _ in range(8))
    expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    STATE["pairing"] = {"code": code, "expires_at": expires, "consent_recorded": True}
    STATE["audit_log"].insert(
        0,
        {
            "ts": _now_iso(),
            "actor": "parent",
            "ip": "127.0.0.1",
            "action": f"Tạo mã ghép đôi 8 ký tự ({code}) — ghi nhận đồng thuận NĐ 13/2023",
            "old_val": "Chưa ghép",
            "new_val": f"Hết hạn {expires}",
            "policy_version": STATE["policy_version"],
        },
    )
    return RedirectResponse(url="/?tab=profile&view=parent", status_code=303)


@app.post("/parent/policy/update")
def update_policy_schedule(
    weekday_quota_min: int = Form(90),
    weekend_quota_min: int = Form(120),
    entertainment_quota_min: int = Form(45),
    start_slot: int = Form(16),
    end_slot: int = Form(40),
):
    old_quota = STATE["daily_quota_min"]
    STATE["weekday_quota_min"] = max(0, weekday_quota_min)
    STATE["weekend_quota_min"] = max(0, weekend_quota_min)
    STATE["daily_quota_min"] = STATE["weekday_quota_min"]
    STATE["entertainment_quota_min"] = max(0, entertainment_quota_min)

    s_idx = max(0, min(47, start_slot))
    e_idx = max(s_idx, min(48, end_slot))
    matrix = [[0 for _ in range(48)] for _ in range(7)]
    for d in range(7):
        for slot in range(s_idx, e_idx):
            matrix[d][slot] = 1
    STATE["schedule_matrix"] = matrix
    STATE["today_schedules"] = [
        {"category": "Khung giờ cho phép chung", "window": f"Khe {s_idx}–{e_idx} (mỗi khe 30p)", "status": "Đã cấu hình", "badge_type": "open"},
        {"category": "Giải trí", "window": f"Tối đa {STATE['entertainment_quota_min']} phút/ngày", "status": "Áp dụng", "badge_type": "warn"},
    ]
    STATE["policy_version"] += 1
    STATE["audit_log"].insert(
        0,
        {
            "ts": _now_iso(),
            "actor": "parent",
            "ip": "127.0.0.1",
            "action": "Cập nhật hạn mức & ma trận lịch 7×48",
            "old_val": f"{old_quota}p (v{STATE['policy_version'] - 1})",
            "new_val": f"Ngày thường {STATE['weekday_quota_min']}p / Cuối tuần {STATE['weekend_quota_min']}p (v{STATE['policy_version']})",
            "policy_version": STATE["policy_version"],
        },
    )
    return RedirectResponse(url="/?tab=schedule&view=parent", status_code=303)


@app.post("/child/requests")
def create_child_request(
    kind: Literal["time_extension", "false_positive"] = Form(...),
    minutes: int = Form(15),
    subject: str = Form("quota_daily"),
    note: str = Form(""),
    source_view: str = Form("parent"),
):
    clean_note = note.strip() or (
        "Xin thêm thời gian sử dụng." if kind == "time_extension" else "Báo trang bị chặn nhầm."
    )
    req_item = {
        "id": f"req-{uuid4().hex[:8]}",
        "kind": kind,
        "minutes": minutes if kind == "time_extension" else 0,
        "subject": subject.strip() or "quota_daily",
        "note": clean_note,
        "status": "pending",
        "parent_reply": "",
        "created_at": _now_iso(),
    }
    STATE["requests"].insert(0, req_item)
    target_tab = "requests" if source_view == "parent" else "overview"
    return RedirectResponse(url=f"/?tab={target_tab}&view={source_view}", status_code=303)


@app.post("/parent/requests/{req_id}/decide")
def decide_request(
    req_id: str,
    decision: Literal["approved", "rejected"] = Form(...),
    reply: str = Form(""),
):
    for item in STATE["requests"]:
        if item["id"] == req_id and item["status"] == "pending":
            item["status"] = decision
            item["parent_reply"] = reply.strip() or (
                "Ba/Mẹ đã đồng ý." if decision == "approved" else "Chưa duyệt lúc này."
            )
            if decision == "approved" and item["kind"] == "time_extension":
                old_quota = STATE["daily_quota_min"] + STATE["bonus_min"]
                STATE["bonus_min"] += int(item["minutes"])
                STATE["policy_version"] += 1
                new_quota = STATE["daily_quota_min"] + STATE["bonus_min"]
                STATE["audit_log"].insert(
                    0,
                    {
                        "ts": _now_iso(),
                        "actor": "parent",
                        "ip": "127.0.0.1",
                        "action": f"Duyệt xin thêm +{item['minutes']} phút",
                        "old_val": f"{old_quota} phút (v{STATE['policy_version'] - 1})",
                        "new_val": f"{new_quota} phút (v{STATE['policy_version']})",
                        "policy_version": STATE["policy_version"],
                    },
                )
            elif decision == "approved" and item["kind"] == "false_positive":
                STATE["policy_version"] += 1
                STATE["audit_log"].insert(
                    0,
                    {
                        "ts": _now_iso(),
                        "actor": "parent",
                        "ip": "127.0.0.1",
                        "action": f"Mở chặn tên miền theo báo cáo nhầm ({item['subject']})",
                        "old_val": "Chặn",
                        "new_val": f"Cho phép (v{STATE['policy_version']})",
                        "policy_version": STATE["policy_version"],
                    },
                )
            break
    return RedirectResponse(url="/?tab=requests&view=parent", status_code=303)


@app.post("/parent/remote-action")
def remote_action(action: str = Form(...)):
    if action == "add_15":
        old_quota = STATE["daily_quota_min"] + STATE["bonus_min"]
        STATE["bonus_min"] += 15
        STATE["policy_version"] += 1
        new_quota = STATE["daily_quota_min"] + STATE["bonus_min"]
        STATE["audit_log"].insert(
            0,
            {
                "ts": _now_iso(),
                "actor": "parent",
                "ip": "127.0.0.1",
                "action": "Lệnh khẩn từ xa: Cộng +15 phút",
                "old_val": f"{old_quota} phút (v{STATE['policy_version'] - 1})",
                "new_val": f"{new_quota} phút (v{STATE['policy_version']})",
                "policy_version": STATE["policy_version"],
            },
        )
    elif action == "lock_now":
        STATE["policy_version"] += 1
        STATE["last_block"] = {
            "reason": "Phụ huynh vừa gửi lệnh tạm khóa màn hình.",
            "set_by": "Phụ huynh (Điều khiển từ xa)",
            "subject": "device_lock",
            "ts": _now_iso(),
        }
        STATE["audit_log"].insert(
            0,
            {
                "ts": _now_iso(),
                "actor": "parent",
                "ip": "127.0.0.1",
                "action": "Lệnh khẩn từ xa: Khóa ngay thiết bị",
                "old_val": "Đang mở",
                "new_val": f"Tạm khóa (v{STATE['policy_version']})",
                "policy_version": STATE["policy_version"],
            },
        )
    return RedirectResponse(url="/?tab=remote&view=parent", status_code=303)


@app.post("/api/agent/sync")
def agent_sync(payload: AgentSyncPayload):
    STATE["connected"] = True
    if payload.child_name:
        STATE["child_name"] = payload.child_name
    if payload.age is not None:
        STATE["age"] = payload.age
    if payload.device_name:
        STATE["device_name"] = payload.device_name
    if payload.device_id:
        STATE["device_id"] = payload.device_id
    if payload.used_min is not None:
        STATE["used_min"] = max(0, payload.used_min)
        STATE["weekly_usage"][4]["minutes"] = STATE["used_min"]
    if payload.daily_quota_min is not None:
        STATE["daily_quota_min"] = max(0, payload.daily_quota_min)
    if payload.entertainment_quota_min is not None:
        STATE["entertainment_quota_min"] = max(0, payload.entertainment_quota_min)
    if payload.entertainment_used_min is not None:
        STATE["entertainment_used_min"] = max(0, payload.entertainment_used_min)
    if payload.last_block_reason:
        STATE["last_block"] = {
            "reason": payload.last_block_reason,
            "set_by": payload.last_block_set_by or "Phụ huynh / Chính sách hệ thống",
            "subject": payload.last_block_subject or "unknown",
            "ts": _now_iso(),
        }
    return {"status": "synced", "policy_version": STATE["policy_version"]}


@app.get("/api/state")
def get_state():
    total_quota = STATE["daily_quota_min"] + STATE["bonus_min"]
    remaining_min = max(0, total_quota - STATE["used_min"])
    return {
        **STATE,
        "remaining_min": remaining_min,
        "pending_count": sum(1 for r in STATE["requests"] if r["status"] == "pending"),
    }
