# IPC Agent–Tray v1 — AGREED

Phạm vi: Agent console prototype trên Windows.

## Cách truyền

- Pipe: `\\.\pipe\ogk_agent`
- Hai phía dùng `multiprocessing.connection` với `family="AF_PIPE"`.
- Mỗi kết nối: một request JSON UTF-8 qua `send_bytes()`, một response qua `recv_bytes()`.

## Thông điệp

Request:

```json
{"type":"get_status"}
```

Response thành công:

```json
{
  "type": "get_status",
  "ok": true,
  "data": {
    "agent_state": "running",
    "policy_version": null,
    "dns_state": "not_started"
  }
}
```

Lệnh không hỗ trợ:

```json
{"type":"error","ok":false,"error":{"code":"unknown_command"}}
```

## Ý nghĩa và giới hạn hiện tại

- `agent_state` hiện được Agent ghi cố định là `"running"`; chưa lấy từ bộ quản lý trạng thái.
- `policy_version` là `null` cho đến khi phần policy lấy được phiên bản từ luồng tích hợp Server của Hồng Anh.
- `dns_state` là `"not_started"` cho đến khi Agent khởi động và theo dõi DNS proxy.
- Client chờ phản hồi tối đa 3 giây. Agent chưa chạy hoặc hết thời gian chờ là lỗi kết nối phía client, không có JSON response.
- Không đưa token, secret hoặc dữ liệu nhạy cảm vào response.
- Đây là contract của console prototype; quyền truy cập Pipe cho bản Service thật chưa được chốt.