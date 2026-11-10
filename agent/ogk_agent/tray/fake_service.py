r"""
fake_service.py - AGENT GIẢ theo đúng IPC v1 (để test Tray khi cần).

Giao thức:
- Named Pipe  \\.\pipe\ogk_agent  (multiprocessing.connection, family="AF_PIPE")
- Mỗi kết nối: nhận 1 JSON UTF-8 (recv_bytes) -> trả 1 JSON UTF-8 (send_bytes)
- {"type":"get_status"} -> {"type":"get_status","ok":true,"data":{...}}
- Lệnh khác            -> {"type":"error","ok":false,"error":{"code":"unknown_command"}}

Chạy:  python fake_service.py      Dừng: Ctrl+C
Khi dùng Agent thật của Huy thì KHÔNG chạy file này (trùng tên pipe).
"""
import json
from multiprocessing.connection import Listener

PIPE_ADDRESS = r"\\.\pipe\ogk_agent"


def handle(request: dict) -> dict:
    if request.get("type") == "get_status":
        return {
            "type": "get_status",
            "ok": True,
            "data": {
                "agent_state": "running",
                "policy_version": None,
                "dns_state": "not_started",
            },
        }
    return {"type": "error", "ok": False, "error": {"code": "unknown_command"}}


def main() -> None:
    print(f"[fake_agent] đang chạy tại {PIPE_ADDRESS} (Ctrl+C để dừng)")
    # Không đặt authkey ở cả Listener lẫn Client (theo spec của Huy).
    with Listener(PIPE_ADDRESS, family="AF_PIPE") as listener:
        while True:
            try:
                with listener.accept() as conn:
                    raw = conn.recv_bytes()
                    try:
                        request = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        request = {}
                    response = handle(request)
                    print(f"[fake_agent] {request} -> {response}")
                    conn.send_bytes(json.dumps(response).encode("utf-8"))
            except (EOFError, OSError) as exc:
                print(f"[fake_agent] kết nối lỗi: {exc}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[fake_agent] đã dừng")
