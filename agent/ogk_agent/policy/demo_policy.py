def get_demo_policy() -> dict:
    # Policy mẫu để thực hành phía Agent trong lúc chờ API của nhóm.
    return {
        "policy_id": "demo-time-policy",
        "child_id": 1,
        "version": 1,
        "content": {
            # Các mức thời gian đều tính bằng giây.
            "weekday_seconds": 70,
            "weekend_seconds": 70,
            "grace_seconds": 10,
            "idle_timeout_seconds": 300,

            # Mỗi ngày có một danh sách riêng gồm 48 ô.
            "schedule": [[True] * 48 for _ in range(7)],
        },
        "signature": None,
    }
def get_updated_demo_policy() -> dict:
    # Tạo một bản dữ liệu mới từ mẫu ban đầu.
    policy = get_demo_policy()

    # Tăng version để submit_policy nhận đây là luật mới.
    policy["version"] = 2

    # Tăng ngân sách, giữ nguyên thời gian Agent đã ghi nhận.
    policy["content"]["weekday_seconds"] = 600
    policy["content"]["weekend_seconds"] = 600

    return policy
