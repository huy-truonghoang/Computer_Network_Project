from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from agent.ogk_agent.ipc.client import connect_pipe
import json
import sys
#kết nối đúng Pipe mà Agent đang mở
pipe_name = r"\\.\pipe\ogk_agent"
#Agent chưa chạy thì Window không tìm thâys Pipe
try:
    connection=connect_pipe(pipe_name)
    print("Connected to Agent")
except FileNotFoundError:
    print("Agent is not running")
    sys.exit(1)


# lấy lệnh từ terminal
command = sys.argv[1] if len(sys.argv) > 1 else "get_status"

# Chế độ thử: kết nối xong rồi đóng, không gửi request.
if command == "disconnect":
    connection.close()
    sys.exit(0)  # Chỉ dừng tiến trình client.

connection.send_bytes(json.dumps({"type": command}).encode("utf-8"))


# đợi phản hồi nếu mà không có phản hồi thì ta chỉ chờ Agent tối đa 3 giây
if not connection.poll(3):
    print("Agent response timed out")
    connection.close()
    sys.exit(1)
response =json.loads(connection.recv_bytes().decode("utf-8"))
print(json.dumps(response, ensure_ascii=False))


connection.close()
