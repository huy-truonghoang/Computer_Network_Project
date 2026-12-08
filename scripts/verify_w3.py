from fastapi.testclient import TestClient

from tray_ui_w3 import TrayCompanionApp
from w3_app import CLASSIFICATION_DATA, STATE, TEST_DOMAINS_W2_DATA, app, classify_domain


def run_checks():
    STATE["connected"] = False
    STATE["child_name"] = ""
    STATE["device_name"] = ""
    STATE["daily_quota_min"] = 0
    STATE["bonus_min"] = 0
    STATE["policy_version"] = 1
    STATE["requests"] = []
    STATE["audit_log"] = []

    assert TrayCompanionApp._format_mm_ss(0) == "00:00"
    assert TrayCompanionApp._format_mm_ss(75) == "01:15"

    client = TestClient(app)

    r_home = client.get("/?tab=overview&view=parent")
    assert r_home.status_code == 200
    assert "Tổng quan — Chưa kết nối hồ sơ trẻ" in r_home.text

    r_enroll = client.post(
        "/parent/enroll",
        data={"child_name": "Minh Anh", "age": "10", "device_name": "Laptop-Con", "pairing_code": "AB12CD34"},
        follow_redirects=False,
    )
    assert r_enroll.status_code == 303
    assert STATE["connected"] is True
    assert STATE["child_name"] == "Minh Anh"

    r_quota = client.post(
        "/parent/quota-schedule",
        data={
            "weekday_quota_min": "80",
            "weekend_quota_min": "140",
            "warning_min": "10",
            "grace_min": "5",
            "apply_mode": "weekday",
            "window_weekday": "07:00-21:00",
            "window_weekend": "08:00-22:00",
        },
        follow_redirects=False,
    )
    assert r_quota.status_code == 303
    assert STATE["daily_quota_min"] == 80
    assert STATE["grace_min"] == 5

    assert CLASSIFICATION_DATA["total_items"] == 210
    edu_cases = [c for c in TEST_DOMAINS_W2_DATA["cases"] if c["is_fp_benchmark"]]
    assert len(edu_cases) == 20
    assert all(classify_domain(c["domain"], CLASSIFICATION_DATA)["action"] == "allow" for c in edu_cases)

    r1 = client.post(
        "/child/requests",
        data={
            "kind": "time_extension",
            "minutes": "15",
            "subject": "quota_daily",
            "note": "Xin thêm 15 phút",
            "source_view": "child",
        },
        follow_redirects=False,
    )
    assert r1.status_code == 303
    req_id = STATE["requests"][0]["id"]

    r2 = client.post(
        f"/parent/requests/{req_id}/decide",
        data={"decision": "approved", "reply": "Đồng ý"},
        follow_redirects=False,
    )
    assert r2.status_code == 303
    assert STATE["requests"][0]["status"] == "approved"
    assert STATE["bonus_min"] == 15

    print("ALL W1 + W2 (T06) + W3 CHECKS OK.")


if __name__ == "__main__":
    run_checks()