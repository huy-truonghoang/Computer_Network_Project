# T01 — Agent console, IPC và kiểm tra DNS

Ngày thử: 06/11/2026  
Môi trường: Windows, PowerShell trong VS Code, Python 3.12.10  
Commit: chưa có

## Lệnh chạy

```powershell
python agent/ogk_agent/service/console.py
python tests/agent/pipe_client.py get_status
python tests/agent/pipe_client.py wrong_command
python tests/agent/pipe_client.py disconnect
```

Agent mở Named Pipe `\\.\pipe\ogk_agent`, ghi log có thời gian và tiếp tục chờ sau mỗi kết nối. Client mẫu đóng vai Tray; Tray thật chưa được nối.

## Kết quả IPC

| Trường hợp | Mong đợi | Kết quả quan sát |
| --- | --- | --- |
| Khởi động | Agent báo đã mở Pipe | Log `Agent console started; Pipe ready to connect`, sau đó `Waiting for Tray` |
| `get_status` | Trả JSON theo contract | Trả `ok: true`, `agent_state: running`, `policy_version: null`, `dns_state: not_started` |
| `wrong_command` | Trả lỗi có cấu trúc | Trả `ok: false`, `error.code: unknown_command` |
| Agent chưa chạy | Client báo không kết nối được | `Agent is not running` |
| Client đóng trước request | Agent không dừng | Agent ghi `Client disconnected before request`, sau đó vẫn phục vụ `get_status` |
| Phản hồi chậm | Client hết hạn sau 3 giây | Client báo `Agent response timed out`. Với độ trễ thử nghiệm 5 giây, Agent ghi `[WinError 232] The pipe is being closed` khi gửi vào kết nối đã đóng. Độ trễ thử nghiệm đã được bỏ. |
| Dừng Agent | Pipe được đóng | Sau khi dừng Agent ở terminal, client báo `Agent is not running` |

Contract IPC v1: `contracts/ipc-service-tray-v1.md` — **AGREED** theo quyết định của người phụ trách Agent được Bảo giao quyền chốt.

## DNS trong phạm vi T01

Luồng dự kiến: Agent quản lý luật cho DNS proxy cục bộ. Nếu sau này Windows được cấu hình dùng `127.0.0.1` làm DNS, truy vấn của ứng dụng sẽ đến proxy ở cổng 53; proxy áp luật rồi hỏi DNS upstream khi cần.

DỰ KIẾN SAU T01 — hiện chưa chạy DNS proxy

Agent ──cung cấp luật──► DNS proxy tại 127.0.0.1:53

Ứng dụng ──hỏi tên miền──► Windows
Windows ──nếu DNS được trỏ về 127.0.0.1──► DNS proxy
DNS proxy ──nếu được phép──► DNS upstream
DNS proxy ──nếu bị chặn──► trả kết quả chặn


Đã dùng lệnh chỉ đọc để xem UDP 53 và TCP 53. Không quan sát thấy chương trình đang dùng các cổng đó tại thời điểm kiểm tra. Kết quả này chưa chứng minh chắc chắn proxy có thể mở cổng. T01 chưa mở cổng 53, chưa đổi DNS Windows và chưa xây DNS proxy/filtering.

## Giá trị tạm và việc sau T01

`agent_state` hiện được ghi cố định; `policy_version` chưa lấy từ phần policy/Server của Hồng Anh; `dns_state` là `not_started` vì DNS proxy chưa chạy. Tray thật, kiểm quyền Pipe và Windows Service chưa được triển khai. Agent chưa xử lý mọi dạng JSON sai hoặc trường hợp client kết nối rồi giữ im lặng vô hạn.