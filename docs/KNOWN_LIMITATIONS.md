# Các giới hạn kỹ thuật & kết quả kiểm chứng còn tồn tại (`KNOWN_LIMITATIONS.md`)

Tài liệu này ghi nhận trung thực các giới hạn kỹ thuật vốn có trong thiết kế và các hạng mục kiểm thử tự động chưa PASS hoặc cần điều kiện môi trường đặc thù, đối chiếu từ mã nguồn hiện hành và các file log trong `C:\workspace\OGK-FINAL-TIME-FIX\`.

---

## 1. Giới hạn liên quan đến DNS Cache & Trình duyệt đã kết nối

1. **Kết nối TCP/QUIC (HTTP/3) đã mở trước khi lưu quy tắc chặn:**  
   DNS Proxy (`127.0.0.1:53` / `[::1]:53`) chỉ kiểm soát bước **phân giải tên miền (DNS query)**, không can thiệp packet tường lửa tầng IP/TCP đang mở sẵn. Nếu một tab Edge/Chrome đang giữ kết nối QUIC/HTTP2 tới YouTube hoặc có DNS cache nội bộ trình duyệt (Socket Pool / Host Resolver Cache), nội dung hoặc trang đã mở có thể tiếp tục chạy thêm một khoảng ngắn cho tới khi trình duyệt đóng socket cũ hoặc truy vấn DNS mới (TTL tối đa đã được kẹp về `MAX_UPSTREAM_TTL = 10` giây và Agent gọi `DnsFlushResolverCache()` mỗi khi policy DNS thay đổi).  
   - **Cách kiểm chứng chuẩn:** Khi thử thay đổi luật DNS, mở cửa sổ **InPrivate / Ẩn danh mới**, đợi ~10 giây sau khi thấy trạng thái đồng bộ, hoặc đóng/mở lại trình duyệt.
2. **DoH (DNS-over-HTTPS) cấu hình cứng theo IP:**  
   Agent trả `NXDOMAIN` nhanh cho các tên miền canary/DDR (`use-application-dns.net`, `_dns.resolver.arpa`, `mask.icloud.com`, `mask-h2.icloud.com`) và chặn 5 tên miền DoH phổ biến trong dataset trên cổng 53 (`dns.google`, `cloudflare-dns.com`, `dns.quad9.net`, `doh.opendns.com`, `dns.adguard-dns.com`). Tuy nhiên, nếu người dùng hoặc trình duyệt cố tình cấu hình endpoint DoH trực tiếp bằng **địa chỉ IP** (không qua DNS cổng 53), proxy DNS không thể chặn lưu lượng HTTPS đó.
3. **Miền dịch vụ đi kèm (`SERVICE_COMPANION_DOMAINS`):**  
   Để chặn YouTube triệt để mà không ảnh hưởng tìm kiếm Google / website giáo dục, Agent chỉ mở rộng cho các miền chuyên biệt của `youtube.com`, `facebook.com`, `tiktok.com` (`googlevideo.com`, `ytimg.com`, `youtu.be`, `fbcdn.net`, `tiktokcdn.com`...). Các trang có CDN chung của bên thứ ba khác không nằm trong danh sách này cần thêm trực tiếp nếu muốn chặn kèm.

---

## 2. Giới hạn về App Control & Ứng dụng đóng gói Windows

1. **Ứng dụng UWP / WindowsApps bị khóa quyền đọc trực tiếp:**  
   Một số ứng dụng Microsoft Store / WindowsApps giới hạn quyền mở tệp `.exe` trực tiếp từ tiến trình bên ngoài. Khi `HashCache.digest()` gặp `OSError`, Agent bắt ngoại lệ an toàn để **vẫn thực thi được luật theo `process_name`** (không bị văng khỏi vòng lặp quét), nhưng các ứng dụng chưa từng băm được SHA-256 thì chưa hỗ trợ chống đổi tên theo nội dung tệp.
2. **Cửa sổ không hỗ trợ nhiều phiên đồng thời (Multi-session / RDP):**  
   Agent chỉ giám sát một phiên Console tương tác gắn với `allowed_user_sid` tại một thời điểm (khi phiên Tray thay đổi, `bind_session` cập nhật phiên hợp lệ mới). Chế độ nhiều tài khoản đăng nhập song song qua RDP chưa được hỗ trợ.
3. **Tập `_WINDOWS_INBOX_USER_APPS`:**  
   Các tệp nằm trong `C:\Windows` luôn được bảo vệ mặc định để tránh vô tình dừng tiến trình hệ điều hành; chỉ danh sách thu gọn gồm `mspaint.exe`, `notepad.exe`, `wordpad.exe`, `calc.exe`, `win32calc.exe`, `snippingtool.exe`, `write.exe` mới được phép điều khiển nếu phụ huynh đặt luật chặn/ngân sách.

---

## 3. Giới hạn về lưu trữ & xóa dữ liệu (Purge / Retention)

- Thời hạn lưu sự kiện hoạt động là **90 ngày** (tự động dọn lúc khởi động và mỗi 24 giờ).
- **Xóa lịch sử hoạt động (Purge)** xóa sự kiện, snapshot ngân sách nhóm, danh mục ứng dụng phát hiện, xóa tệp minh chứng khi `include_requests=true` và gửi purge epoch tới Agent để xóa hàng đợi local; **không** hoàn lại thời gian máy đã sử dụng trong ngày, **không** xóa chính sách hiện hành, **không** hủy ghép nối thiết bị hay biên nhận thưởng (`RewardTask` / receipt chống cộng trùng). SQLite WAL có thể còn trang chưa ghi đè vật lý ngay lập tức dù đã bật `PRAGMA secure_delete = ON` ở thao tác purge.
- **Tệp minh chứng Reward:** Tối đa **5 tệp/nhiệm vụ**, mỗi tệp **≤ 5 MB**, chấp nhận JPG, PNG, PDF kiểm tra theo magic bytes ở cả Tray và Server.

---

## 4. Các bài kiểm thử tự động cũ chưa PASS hoặc không chạy hết trong sandbox

Ghi nhận trung thực từ các file log tại `C:\workspace\OGK-FINAL-TIME-FIX\`:

1. **`tests/integration/test_t04_t05.py` (2 assertion cũ FAIL trong `baseline-integration.log` và `candidate-integration-short.log`):**  
   - `test_enroll_refresh_initial_update_restart_and_offline`: assertion viết theo schema payload cũ, chưa chứa hai trường mới `manual_locked` và `bonus_sec` mà Agent hiện tại gửi kèm heartbeat.
   - `test_family_https_session_and_revocation`: assertion cũ so sánh dict child chưa có trường `age: None` mới thêm vào schema.
   - Hai bài này FAIL giống hệt nhau trên cả baseline `FINAL-APP-FIX` và `FINAL-TIME-FIX`, không phải regression do `FINAL-TIME-FIX` gây ra.
2. **Kiểm thử vòng đời T07 trong `baseline-t07.log` và `integration.log`:**  
   - Khi chạy trong môi trường không có phiên Console tương tác Windows (`session=None`), Agent cảnh báo `Emergency lock awaiting WTS confirmation session=None` và trả `temporary_failure` (theo thiết kế an toàn không khóa mù), khiến kịch bản T07 tự động dừng ở trạng thái `FAIL`.
3. **`live-local.log` và `live-local-chrome.log` (Tự động hóa trình duyệt qua CDP):**  
   - Trong môi trường phát triển cục bộ, phần HTTP API + DPAPI + đồng bộ formatter PASS, nhưng bước nối Edge/Chrome headless qua CDP gặp `TimeoutError` (`timed out in 10.0s`). Vì vậy bằng chứng trình duyệt thật cho `FINAL-TIME-FIX` dựa trên **Node UI harness (`ui-tests.log`)** kết hợp với **nghiệm thu trực tiếp của người dùng trên Windows VM**.
4. **Hạ tầng triển khai đơn tiến trình (1 worker):**  
   - WebSocket gửi lệnh thời gian thực lưu kết nối trong bộ nhớ; chạy Server với nhiều worker Uvicorn cùng lúc sẽ làm mất đồng bộ đẩy lệnh khẩn. Luôn dùng đúng 1 process qua `scripts/start_server.py`.

> **Cập nhật sau sửa P2 (29/12/2026):** Các assertion cũ và harness trong `tests/integration/test_t04_t05.py` (nêu ở mục 4.1–4.2 trên bản `FINAL-TIME-FIX`) đã được cập nhật cùng bản sửa lỗi P2 1 dòng tại `agent/ogk_agent/network/device_client.py:189-192` và đạt **16/16 Lab PASS** (`evidence/logs/35-p2-t04_t05-full-16.log`; mock ranh giới WTS ở kịch bản T07 lifecycle). Xem chi tiết tại [FINAL_QA_REPORT.md](../FINAL_QA_REPORT.md) và [evidence/T04-service-benchmark.md](../evidence/T04-service-benchmark.md).
