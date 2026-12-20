# Kiến trúc Server, Giao thức Bảo mật, Vòng đời Policy & Phạm vi Sử dụng (T20)

> Tài liệu phục vụ nghiệm thu **T20**, **F4.08**, **F5.04**, **F5.10** và **S06** cho hệ thống **OpenGuard Kids (OGK)**.

---

## 1. Kiến trúc tổng thể Backend (`server/ogk_server`)

Hệ thống Backend được xây dựng trên **Python 3.11+ / FastAPI / Uvicorn / SQLAlchemy / SQLite (WAL)**, tổ chức theo các lớp rõ ràng:

- **API & WebSocket Gateway ([main.py](../../server/ogk_server/main.py)):**
  - Tiếp nhận REST API từ **Phụ huynh** (Cookie Session + CSRF + TOTP 2FA) và từ **Agent/Thiết bị** (JWT Bearer Token).
  - Duy trì kênh thời gian thực `/ws/device` qua `DeviceConnectionManager` để đẩy lệnh khẩn cấp (`lock`, `unlock`, `add_time`, `purge_events`) xuống Agent trong `< 5 giây`.
  - Áp dụng `rate_limit_middleware` (`SlidingWindowRateLimiter`) phân tách theo `device:<id>`, `parent:<id>`, `ip:<host>`, và ngưỡng chặt riêng theo IP cho nhóm xác thực (`/auth/login`, `/devices/enroll`, `/devices/refresh`).
- **Hợp đồng & Truyền lệnh tin cậy ([command_delivery.py](../../server/ogk_server/command_delivery.py), [command_protocol.py](../../contracts/command_protocol.py)):**
  - Ký mọi lệnh điều khiển bằng **HMAC-SHA256** với khóa dẫn xuất theo từng thiết bị (`COMMAND_HMAC_MASTER_KEY` + `device_secret_hash`).
  - Theo dõi trạng thái giao lệnh (`DeviceCommandDelivery`), hỗ trợ TTL `5 phút`, retry backoff (`5 → 10 → 20 → 40 → 60s`), `ACK` và `NACK` (`retryable` vs. `permanent`).
- **Nghiệp vụ chuyên biệt ([api/](../../server/ogk_server/api/), [services/](../../server/ogk_server/services/)):**
  - `api/event_batch.py` & `POST /events/batch`: đồng bộ lô sự kiện offline có chống trùng (`client_event_id`) và đối soát `purge_epoch`.
  - `api/activity_purge.py` & `DELETE /children/{child_id}/data`: xóa dữ liệu hoạt động trẻ, tăng `purge_epoch`, đồng bộ lệnh `purge_events` online/offline.
  - `services/report_service.py`: tổng hợp báo cáo ngày/tuần theo múi giờ địa phương dùng chung 1 nguồn cho cả **Parent view** và **Child view** (`F3.04`).
  - `services/retention_service.py`: tự động xóa bản ghi `Event` quá **90 ngày** lúc khởi động (`lifespan`) và định kỳ mỗi 24 giờ (`F3.05`).
  - `services/crypto_service.py` & `services/totp_service.py`: mã hóa **AES-256-GCM** từ khóa môi trường (`SERVER_AES_GCM_KEY`) và xác thực 2 bước **TOTP RFC 6238**.

---

## 2. Vòng đời Enrollment, Heartbeat, Offline & Expiry (S06)

```text
[1. Pairing / Enrollment]
  Parent (Session + CSRF) ──POST /enrollment-codes──▶ Mã 8 ký tự (hết hạn 10 phút, lưu SHA-256)
  Agent (fingerprint)     ──POST /devices/enroll───▶ Ghi ParentConsent, DeviceCredential
                                                      Trả access_token (15p), refresh_token (30d),
                                                      device_secret (server chỉ lưu hash), command_key

[2. Vòng đời hoạt động & Heartbeat (60s)]
  Agent ──POST /devices/heartbeat (Bearer access_token)──▶ Cập nhật status, last_seen, budget_usage
        ◀─ server_time, latest_policy_version, needs_policy_update,
           pending_commands (fallback nếu rớt WS), purge_epoch / purge_acked_epoch
  (Nếu access_token hết hạn 15p) ──POST /devices/refresh──▶ Xoay vòng refresh_token, cấp access_token mới
  (Nếu phụ huynh gỡ máy) ──POST /devices/{id}/revoke──────▶ Đặt revoked_at, đóng ngay WS (1008), chặn refresh/API

[3. Offline Sync & Reconnect]
  Mất mạng ──▶ Agent dùng Policy Cache đã verify HMAC; đếm giờ/chặn local; ghi Event vào SQLite queue
  Có mạng  ──▶ Heartbeat kiểm tra purge_epoch ──▶ POST /events/batch (idempotent theo client_event_id)
```

### Bảo mật kênh truyền & chống giả mạo (F5.04, F5.05, F5.06)
- Trong môi trường lab kết nối thật (`scripts/run_server_tls.py`), toàn bộ HTTP và WebSocket chạy qua **TLS 1.2+** (`https://` và `wss://`), bật `COOKIE_SECURE=true`.
- Phía Agent (`agent/ogk_agent/network/tls.py`) kiểm tra CA, hostname và đối chiếu **certificate pinning SHA-256** (`OGK_CERT_SHA256`); chứng chỉ sai hoặc hạ cấp xuống HTTP/WS bị từ chối.
- Các khóa bí mật (`DEVICE_JWT_SECRET`, `POLICY_HMAC_SECRET`, `COMMAND_HMAC_MASTER_KEY`, `SERVER_AES_GCM_KEY`) đều nạp từ biến môi trường, không hardcode trong mã nguồn.

---

## 3. Quyết định kiến trúc cho Policy hết hạn (F4.08 — Fail-Closed)

### Lựa chọn của nhóm: **Fail-Closed sau `N = 7 ngày`**
Trong module [expiry.py](../../agent/ogk_agent/policy/expiry.py) (đã kiểm chứng bằng [test_policy_expiry.py](../../tests/agent/test_policy_expiry.py)), nhóm chọn mô hình **Fail-Closed**:

1. **Thông số cấu hình:** `VALIDITY_SECONDS = 7 * 24 * 60 * 60` (7 ngày kể từ lần cuối chính sách được xác nhận từ Server), dung sai đồng hồ `CLOCK_TOLERANCE_SECONDS = 2.0` giây.
2. **Các điều kiện kích hoạt hết hạn:**
   - `policy_unconfirmed`: Thiết bị chưa có mốc xác nhận chính sách hợp lệ từ Server.
   - `policy_expired`: Thời gian trôi qua tính theo cả đồng hồ hệ thống lẫn **monotonic clock** vượt quá `7 ngày` mà Agent chưa kết nối lại được Server để xác nhận chính sách mới.
   - `policy_clock_rollback`: Phát hiện đồng hồ Windows bị người dùng lùi ngược so với watermark bền vững `observed_until` (để ngăn hành vi kéo dài thời hạn chính sách hoặc lách quota).
3. **Lý do chọn Fail-Closed thay vì Fail-Open:**
   - Nếu chọn **Fail-Open** (cho sử dụng tự do không giới hạn khi chính sách hết hạn), trẻ có thể cố tình ngắt mạng máy tính đủ `N` ngày hoặc chỉnh lùi đồng hồ để vô hiệu hóa hoàn toàn cơ chế bảo vệ.
   - Chọn **Fail-Closed** đảm bảo tính bảo toàn của quy tắc phụ huynh đặt ra, đồng thời ngưỡng **7 ngày** đủ dài để các trường hợp mất mạng ngắn hạn/đi học không bị gián đoạn sinh hoạt bình thường.
   - Để tránh ảnh hưởng đến các tình huống cần thiết, danh sách miễn chặn thiết yếu (**NT6**: cổng trường học `.edu.vn`, tổng đài/dịch vụ khẩn cấp hệ điều hành) và khả năng gửi yêu cầu / khóa màn hình an toàn của OS vẫn được tôn trọng theo nguyên tắc đề bài.

---

## 4. Phạm vi sử dụng hợp pháp, Sự đồng ý & Giới hạn dữ liệu (F5.10, S06)

1. **Phạm vi thử nghiệm & sự đồng ý:**
   - Hệ thống được phát triển cho mục đích học tập (đồ án môn Mạng máy tính) và **chỉ chạy trên máy lab / VM có sự đồng ý rõ ràng** của chủ sở hữu thiết bị và người tham gia thử nghiệm.
   - Quá trình ghép thiết bị luôn yêu cầu mã 8 ký tự do phụ huynh chủ động tạo (hết hạn sau 10 phút) và lưu dấu đồng ý (`ParentConsent`).
2. **Tính minh bạch (không phần mềm gián điệp):**
   - Agent luôn hiển thị biểu tượng khay hệ thống (Tray) và thông báo khi khởi động; nếu không có giao diện Tray, Service sẽ tự ngừng thay vì chạy ngầm (`F5.09`).
   - Trẻ có quyền xem cùng dữ liệu báo cáo hoạt động, xem lịch sử thay đổi chính sách (`Audit`), xem lý do chặn và gửi yêu cầu xin thêm giờ / báo chặn nhầm.
3. **Giới hạn dữ liệu thu thập tối thiểu (xem thêm [PRIVACY.md](../../PRIVACY.md)):**
   - Chỉ ghi siêu dữ liệu tối thiểu (`ts`, `device_id`, `child_id`, `type`, `subject`, `duration_sec`, `policy_id`).
   - **Không** đọc hoặc lưu nội dung chat, email, tài liệu cá nhân, phím bấm (keylog), ảnh chụp màn hình (screenshot), hay đường dẫn URL đầy đủ; **không** gửi dữ liệu tới bất kỳ bên thứ ba nào.
   - Dữ liệu hoạt động cũ hơn **90 ngày** bị tự động xóa (`retention_service.py`), và phụ huynh có thể xóa chủ động toàn bộ dữ liệu trẻ trên Server lẫn Agent (`DELETE /children/{child_id}/data`).
4. **Tuyên bố giới hạn (Disclaimer):**
   - Đây là sản phẩm mô phỏng nguyên mẫu phục vụ đồ án môn học trên môi trường lab, **không phải** sản phẩm thương mại và **không tự tuyên bố đạt chứng nhận pháp lý** (như GDPR/COPPA/an toàn thông tin chính thức).
