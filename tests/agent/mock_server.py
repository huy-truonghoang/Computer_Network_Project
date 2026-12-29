from fastapi import FastAPI
from agent.ogk_agent.policy.demo_policy import get_updated_demo_policy

app = FastAPI()


@app.post("/heartbeat")
def receive_heartbeat(payload: dict) -> dict:
    # In dữ liệu để thấy Agent thực sự gửi đến Server.
    print("Heartbeat received:", payload, flush=True)

    # Báo cho Agent biết Server đang có Policy v2.
    return {"policy_version": 2}


@app.get("/policy")
def provide_policy() -> dict:
    # Dùng lại Policy mẫu v2 đã viết, không tạo thêm cấu trúc mới.
    print("Agent requested Policy v2", flush=True)
    return get_updated_demo_policy()