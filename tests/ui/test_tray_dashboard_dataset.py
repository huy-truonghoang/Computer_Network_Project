import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

<<<<<<< HEAD
REPO_ROOT = Path(__file__).resolve().parents[2]
=======
REPO_ROOT = Path(__file__).resolve().parents[1]
>>>>>>> 1fecd98d67076a8dcb947e6e6cd103e48b614ecb
sys.path.insert(0, str(REPO_ROOT / "server" / "ogk_server" / "dashboard"))

from dashboard_app import DATASET, STATE, TEST_DOMAINS, app, evaluate_domain  # noqa: E402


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
