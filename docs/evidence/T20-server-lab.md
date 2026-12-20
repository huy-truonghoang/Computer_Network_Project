# T20 — Bằng chứng kiểm chứng Server Lab TLS 1.2+

- **Ngày chạy:** 19/12/2026
- **Commit nền:** `242f7af` (nhánh `Tran-Hong-Anh` + thay đổi T14/T17/T20 chưa commit)
- **Môi trường:** Windows, Python `3.15` (`C:\Users\Hong Anh\AppData\Local\Python\pythoncore-3.15-64\python.exe`), OpenSSL CLI `C:\msys64\ucrt64\bin\openssl.exe`, SQLite tạm độc lập (không tác động `server/ogk_server/ogk.db`).
- **Lệnh kiểm tra:**
  ```powershell
  python -B scripts/verify_t20_server_lab.py
  ```

## Kết quả thực tế (`5/5 PASS`)

| Hạng mục | Checklist | Kết quả quan sát |
|---|---|---|
| Check 1: TLS 1.2+ & Cert Pinning (`PinnedContext`) | F5.04 | Sai `OGK_CERT_SHA256` bị từ chối trên cả HTTPS và WSS (`pin mismatch`); đúng pin kết nối thành công với giao thức thương lượng **`TLSv1.3`**. |
| Check 2: Auth, Cookie `Secure`, CSRF, TOTP 2FA, Lockout, Logout, IDOR | F5.01, F5.02, F5.03, F5.07 | Mật khẩu `<10` ký tự trả `422`; DB lưu `$argon2id$`; cookie có `HttpOnly; Secure; SameSite=Lax`; thiếu CSRF trả `403`; TOTP setup/enable (từ chối OTP sai `401`)/login/disable đạt; sai 5 lần khóa `403`; logout vô hiệu hóa cookie cũ (`401`); Parent B truy cập tài nguyên Parent A trả `404`. |
| Check 3: Enrollment, Policy HMAC + `app_budgets`, Refresh Rotation | F4.02, F4.06, F5.05, F1.07 | `device_secret` chỉ lưu hash 64 hex; `app_budgets` (`study`, `game`) được Agent `adapt_server_policy` verify HMAC hợp lệ; access token hết hạn trả `401`, refresh thành công và refresh token cũ trả `401`. |
| Check 4: WSS `<5s`, Offline Fallback, Batch Sync, Reports/Audits, Reward 1x, Retention 90d, Purge, Revoke | T08, T11, T17, F3.04–F3.06, F4.04, F4.07, F5.05 | 3 lệnh `lock`/`unlock`/`add_time` (+15) qua WSS có HMAC hợp lệ và ACK: **trung bình `53,7 ms`, lớn nhất `75,1 ms`** (`< 5000 ms`). Lệnh offline nhận qua `POST /devices/heartbeat` và ACK qua `POST /devices/commands/result`. `POST /events/batch` gửi lặp không tạo trùng (`inserted=0, skipped=2`). Reports & Audits giữa Parent và Child trùng khớp. Duyệt thưởng lặp trả cùng `command_id` (chỉ 1 lệnh `add_time`). Retention xóa đúng event 95 ngày tuổi. `DELETE /children/{id}/data` trả `202` (`purge_epoch=1`) và giao `purge_events` qua heartbeat. `POST /devices/{id}/revoke` đóng ngay WSS đang mở với mã `1008`, refresh/heartbeat tiếp theo trả `401`. |
| Check 5: Policy Expiry Fail-Closed | F4.08 | `PolicyExpiry` trả đủ 3 mã: `policy_unconfirmed`, `policy_expired` (`+7 ngày`), `policy_clock_rollback` (`-3 giờ`). |

## Ghi chú phạm vi chưa chạy trong lượt này
- Chưa chạy `pytest tests/server/` trên Python hiện tại do môi trường thiếu `pytest`, `httpx`, `cryptography` (phần AES-GCM trong `test_crypto_and_secrets.py` và nhánh `cryptography` trong `test_tls_lab_config.py` cần chạy trong môi trường đã cài đủ 3 gói này).
- Chưa chạy kết nối giữa máy Windows Agent rời qua mạng LAN thật (lượt trên chạy loopback `127.0.0.1` với Uvicorn TLS thật và module `agent.ogk_agent.network.tls` / `http_client` / `server_policy` / `expiry`).
- Thay đổi T14/T17/T20 hiện chưa được commit lên nhánh `Tran-Hong-Anh`.
