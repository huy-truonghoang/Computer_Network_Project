import json
import sys
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from agent.ogk_agent.tray.tray_ui_custom import OpenGuardTrayUI, RequestDialog, agent_status_text

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "server" / "ogk_server" / "dashboard"))

from dashboard_app import DATASET, STATE, TEST_DOMAINS, app, evaluate_domain  # noqa: E402


def test_tray_explains_policy_expiry():
    data = {
        "remaining_seconds": 60, "quota_seconds": 120, "used_seconds": 60,
        "policy_version": 2, "policy_source": "server", "time_state": "blocked",
        "blocked_reason": "policy_expired",
    }
    status, detail = agent_status_text(data)
    assert "Luật v2" in status
    assert detail == "Chính sách đã hết hạn"


def test_tray_renders_agent_quota_and_recent_requests():
    tray = OpenGuardTrayUI.__new__(OpenGuardTrayUI)
    tray.current_state = {}
    for field in ("poller", "ask_time", "quota_main_var", "quota_sub_var", "progress_bar", "agent_status_var",
                  "sync_footer_var", "schedule_var", "_set_block_banner", "_render_recent_requests"):
        setattr(tray, field, Mock())
    data = {"quota_seconds": 120, "remaining_seconds": 60, "used_seconds": 60,
            "policy_version": 2, "time_state": "active", "schedule_allowed": True,
            "last_block": {"blocked_reason": "blocked_app", "rule_id": "r1"}}
    tray.poller.latest.return_value = ({"ok": True, "data": data}, None)
    tray.refresh_agent_status()
    tray.progress_bar.set_progress.assert_called_once_with(0.5)
    tray.quota_main_var.set.assert_called_once_with("01:00")
    assert tray._set_block_banner.call_args.args[0]["reason"] == "blocked_app"
    tray.last_countdown_tick -= 1
    tray.refresh_agent_status()
    tray.quota_main_var.set.assert_called_with("00:59")
    tray.poller.latest.return_value = ({"ok": True, "data": {**data, "is_idle": True}}, None)
    tray.refresh_agent_status()
    tray.last_countdown_tick -= 1
    tray.refresh_agent_status()
    tray.quota_main_var.set.assert_called_with("01:00")
    items = [{"request_type": "extra_time", "requested_minutes": 15}]
    with patch("agent.ogk_agent.tray.tray_ui_custom.send_command",
               return_value=({"ok": True, "data": {"items": items}}, None)):
        tray.refresh_dashboard()
    assert tray._render_recent_requests.call_args.args[0][0]["minutes"] == 15


def test_tray_reuses_request_key_after_lost_reply():
    tray = RequestDialog.__new__(RequestDialog)
    tray.current_kind = "time_extension"
    tray.selected_minutes = 15
    tray.subject_entry = Mock(get=Mock(return_value="quota_daily"))
    tray.note_entry = Mock(get=Mock(return_value="Fixture note"))
    tray.on_done = None
    tray.destroy = Mock()
    module = "agent.ogk_agent.tray.tray_ui_custom"
    with patch(module + ".messagebox.showerror"), patch(module + ".send_command", side_effect=[
        (None, "timeout"), ({"ok": True, "data": {"id": 12}}, None),
    ]) as send:
        tray._submit()
        tray._submit()
    assert send.call_count == 2
    assert send.call_args_list[0] == send.call_args_list[1]
    tray.destroy.assert_called_once()


def test_dashboard_reports_follow_parent_session_to_t11():
    report = {
        "start_date": "2026-12-10", "end_date": "2026-12-10",
        "total_duration_sec": 120, "blocks": {"total": 1}, "requests": {"total": 2},
        "top_apps": [{"subject": "notepad.exe", "duration_sec": 120}], "top_domains": [],
    }
    with patch("dashboard_app.HTTPConnection") as connection:
        response = connection.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps(report).encode()
        client = TestClient(app)
        client.cookies.set("session_id", "parent-session")
        page = client.get("/?tab=reports&view=parent&child_id=7&period=week")
        assert page.status_code == 200
        assert "notepad.exe" in page.text
        connection.return_value.request.assert_called_once_with(
            "GET", "/children/7/reports?period=week&timezone=Asia%2FHo_Chi_Minh",
            headers={"Cookie": "session_id=parent-session"},
        )


def test_week2_and_week3_flow():
    client = TestClient(app)

    # 1. Bộ phân loại 210 tên miền (6 nhóm) & 0 false positive trên 20 tên miền giáo dục
    assert DATASET["total_items"] == 210
    assert TEST_DOMAINS["edu_fp_benchmark_count"] == 20
    edu_cases = [c for c in TEST_DOMAINS["cases"] if c["is_fp_benchmark"]]
    assert len(edu_cases) == 20
    assert sum(1 for c in edu_cases if evaluate_domain(c["domain"])["action"] != "allow") == 0

    # 2. Tạo mã ghép đôi 8 ký tự & cập nhật ma trận lịch 7x48
    r_pair = client.post("/parent/pairing/generate", follow_redirects=False)
    assert r_pair.status_code == 303
    assert len(STATE["pairing"]["code"]) == 8

    r_pol = client.post(
        "/parent/policy/update",
        data={
            "weekday_quota_min": "90",
            "weekend_quota_min": "120",
            "entertainment_quota_min": "45",
            "start_slot": "16",
            "end_slot": "40",
        },
        follow_redirects=False,
    )
    assert r_pol.status_code == 303
    assert sum(sum(r) for r in STATE["schedule_matrix"]) == 7 * 24

    # 3. Đồng bộ từ Tray UI / Agent & luồng xin thêm giờ -> duyệt
    r_sync = client.post(
        "/api/agent/sync",
        json={"child_name": "Minh", "device_name": "PC-Hoc-Tap", "used_min": 30, "daily_quota_min": 90},
    )
    assert r_sync.status_code == 200
    assert STATE["connected"] is True

    r_req = client.post(
        "/child/requests",
        data={"kind": "time_extension", "minutes": "15", "subject": "quota_daily", "note": "Làm bài tập", "source_view": "child"},
        follow_redirects=False,
    )
    assert r_req.status_code == 303
    req_id = STATE["requests"][0]["id"]

    r_dec = client.post(
        f"/parent/requests/{req_id}/decide",
        data={"decision": "approved", "reply": "Đồng ý"},
        follow_redirects=False,
    )
    assert r_dec.status_code == 303
    assert STATE["bonus_min"] == 15

    print("All repo-structured Week 2 & Week 3 checks passed!")


if __name__ == "__main__":
    test_week2_and_week3_flow()
