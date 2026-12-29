# Kiểm chứng bổ sung ngày 29/12/2026

## Phạm vi

Các kết quả Windows dưới đây được trích từ lệnh PowerShell, ảnh Dashboard và đoạn agent.log do thành viên nhóm cung cấp trong buổi nghiệm thu trực tiếp ngày 29/12/2026. Đây là bản ghi tổng hợp có trích dẫn đầu ra, không phải tệp agent.log gốc. Máy sử dụng bộ cài Dataset 210 **trước sửa P2**; không dùng kết quả này để tuyên bố đã chạy Live VM sau P2.

## Kết quả trên Windows VM

- Update.cmd: hai dòng `OK: isolated runtime, Service imports, TLS, SQLite, DNS dataset, Tk Tray` và `Updated.`; Check.cmd: cùng dòng OK.
- Dashboard trực tuyến, chính sách v19 áp dụng trong 1469 ms. Blacklist chứa `hcmus.edu.vn`; whitelist chứa `example.com`.

### SafeSearch và NT6 (phần DNS)

```text
PS> nslookup -type=CNAME www.google.com 127.0.0.1
www.google.com  canonical name = forcesafesearch.google.com

PS> nslookup hcmus.edu.vn 127.0.0.1
Name:    hcmus.edu.vn
Address: 123.21.32.1
```

PASS phần phản hồi DNS SafeSearch và ngoại lệ miền giáo dục dù có blacklist. Lab đã kiểm tra thêm các miền thiết yếu và trường hợp policy hết hạn. Không thực hiện cuộc gọi khẩn cấp của hệ điều hành; NT6 toàn phần chưa được xác nhận.

### F5.08 — ACL

```text
PS> whoami
ogk-child\childdemo
PS> icacls "C:\ProgramData\OpenGuardKids"
C:\ProgramData\OpenGuardKids: Access is denied.
Successfully processed 0 files; Failed processing 1 files
```

PASS thao tác truy cập bị từ chối dưới tài khoản trẻ; mã storage_location.py chỉ cấp toàn quyền cho SYSTEM và Administrators. Chưa thử ghi riêng hay liệt kê ACL bằng Administrator.

### F5.09 — Tray Watchdog

Tray PID 5548 chạy từ runtime pythonw.exe của OpenGuardKids. Sau Stop-Process -Id 5548 -Force và chờ, không còn pythonw; Service ban đầu Running, lần kiểm tra tiếp sau là Stopped. Trích agent.log:

```text
2026-12-29 14:42:13,334 WARNING Tray recovery started peer=exited; accounting suspended, policies retained
2026-12-29 14:42:13,334 WARNING Tray watchdog decision=recover age=6.34s peer=exited pid=5548 session=2 locked=False
2026-12-29 14:42:15,960 WARNING Tray watchdog decision=stop age=10.41s peer=exited pid=5548 session=2 locked=False
2026-12-29 14:42:17,437 INFO DNS Rollback Original DNS restored on adapter Ethernet. Backup retained at C:\ProgramData\OpenGuardKids\dns-runtime\dns-backup-d7dc96e8e9714f9685aa4cb5c4bebf94.json
2026-12-29 14:42:17,438 INFO Windows DNS lease restored; original backup retained
```

DNS Ethernet sau dừng: IPv4 127.0.0.1. JSON backup ghi OriginalAddresses và StaticAddresses IPv4 127.0.0.1, IPv6 ::1. PASS tự dừng khi không còn Tray và thực hiện rollback về cấu hình đã lưu. Tuổi báo cáo không phải phép đo thời gian từ lệnh Stop-Process đến khi SCM dừng. Không xác nhận khả năng phân giải Internet sau dừng vì cấu hình gốc cũng là loopback.

## Đối chiếu độc lập gói source sau P2

Sau khi nhận gói bàn giao, chạy lại trên môi trường Linux cô lập với các thư viện Python thuần được trích từ bộ cài, không đổi cấu hình DNS máy, không truy cập nội dung web:

- test_submission_safety.py: 6/6 PASS.
- test_rc1_dns_and_safesearch.py: 6/6 PASS.
- scripts/t13_lab.py dns: UDP và TCP mỗi loại 50/50 block, 20/20 edu_allowed, 3/3 boundary_safesearch; PASS (upstream giả lập, 27 fixture lab-only).
- Kiểm tra trực tiếp DeviceClient.request với HTTPError giả lập: 400/409 giữ stream để đọc detail, 401 đóng stream trước refresh và retry token mới; 3/3 PASS. Không thực hiện DPAPI hoặc token refresh thật trên Windows.
- Độc lập xác minh source 203 tệp, 57 route, 22 bảng ORM, 59/59 tệp chung source/installer, 3.241/3.241 hash nội bộ. So với baseline demo, 1 tệp logic sản phẩm đổi là device_client.py; server/ và contracts/ không đổi.

Báo cáo chính được nộp theo quy định học phần (liên kết chỉnh sửa Google Docs nội bộ được ẩn khỏi repository công khai).
