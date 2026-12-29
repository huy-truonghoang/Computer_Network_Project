# OpenGuard Kids

Ứng dụng quản lý thời gian sử dụng máy tính Windows minh bạch cho gia đình (Môn **Mạng máy tính** — Năm 2). Phiên bản bàn giao cuối: **FINAL DATASET210 sau sửa P2** (`29/12/2026`).

> **Phạm vi & nguyên tắc minh bạch:** Hệ thống chỉ sử dụng cho mục đích quản lý thời gian sử dụng máy tính minh bạch trong gia đình hoặc môi trường lab/VM có snapshot và sự đồng thuận. Không có chế độ chạy ẩn, không thu thập phím gõ, ảnh chụp màn hình, lịch sử URL đầy đủ hay nội dung tin nhắn/tài liệu ([PRIVACY.md](PRIVACY.md)). Không thử nghiệm trên trẻ thật hoặc máy tính đang sử dụng hằng ngày.

---

## 1. Thành viên và phân công

| Thành viên | Phụ trách chính |
| --- | --- |
| **Trương Hoàng Huy (Huy)** | Agent Core (`service/`, `time_tracking/`, `app_control/`, `dns/`, `policy/`, `network/`, `storage/`), IPC (cùng Nam Bảo), hướng dẫn triển khai Windows lab & TLS (cùng Hồng Anh), đóng gói & QA tích hợp |
| **Trần Hồng Anh (Hồng Anh)** | Server Backend (`api/`, `auth/`, `models/`, `services/`), kết nối dữ liệu Dashboard (cùng Nam Bảo), hướng dẫn Server & TLS (cùng Huy) |
| **Trần Nam Bảo (Nam Bảo)** | Tray UI (`tray/`), IPC (cùng Huy), Dashboard UI/UX (`dashboard/`, `templates/`, `static/`, giao diện điện thoại), dữ liệu phân loại (`data/classification/`, `data/test_domains/`) |

*(Phân công chi tiết theo thư mục nằm ở mục 9.)*

---

## 2. Phiên bản bàn giao cuối: FINAL DATASET210 sau sửa P2

Nhánh `main` này chứa **đầy đủ** mã nguồn (`203` tệp đối chiếu khớp từng byte với gói bàn giao), bộ cài Windows x64, dataset 210 tên miền, tài liệu hướng dẫn và toàn bộ minh chứng kiểm thử để thay thế gói ZIP bàn giao riêng.

- **Bản sửa sản phẩm P2 duy nhất so với baseline demo `FINAL-TIME-FIX` / `DATASET210`:**
  - `agent/ogk_agent/network/device_client.py:189-192` — chuyển `exc.close()` xuống sau `if exc.code != 401: raise` để giữ mở `HTTPError` response stream khi mã lỗi khác `401` (SHA-256: `40126bf5b44901439007691eb7c5ffa0fd059b7fd1de51bf3980ab3cf579d0b3`). Toàn bộ `server/` và `contracts/` không thay đổi.
- **Dataset 210 Approved:** 210 mục duy nhất (200 tên miền công khai có nguồn trong [dataset/OGK_Dataset_210_Sources.csv](dataset/OGK_Dataset_210_Sources.csv) + 10 miền mô phỏng an toàn RFC 2606), đúng 6 nhóm (`giao_duc=75`, `giai_tri=40`, `mang_xa_hoi=30`, `tro_choi=30`, `khong_phu_hop=10`, `chua_phan_loai=25`), bảo toàn 5/5 DoH endpoints và các ngoại lệ NT6.
- **Các kết quả nghiệm thu được bảo toàn (không chạy lại khi đồng bộ GitHub):**
  - **Regression đợt P2:** **84 PASS, 1 SKIP, 0 FAIL** (`evidence/logs/35`–`39`, [FINAL_QA_REPORT.md](FINAL_QA_REPORT.md)).
  - **Integration T04–T05 (`tests/integration/test_t04_t05.py`):** **16/16 Lab PASS** (`23,134s`, có mock ranh giới WTS ở T07 lifecycle — [evidence/T04-service-benchmark.md](evidence/T04-service-benchmark.md)).
  - **Benchmark DNS T13/W2 (UDP & TCP, upstream giả lập `192.0.2.1`, 27 fixture lab-only):** **50/50** miền chặn và **20/20** miền giáo dục (0 dương tính giả) trên mỗi giao thức ([evidence/T13.md](evidence/T13.md), [evidence/T13-log.md](evidence/T13-log.md)).
  - **Đồng nhất Source ↔ Installer:** **59/59** tệp dùng chung khớp từng byte (`agent/`, `contracts/`, `data/classification/`, `scripts/`).
  - **Mã băm nội bộ bộ cài (`OpenGuardKids-win-x64/SHA256SUMS`):** **3.241/3.241** khớp tuyệt đối.
- **Phân biệt minh chứng Live VM:** Các kết quả kiểm chứng trực tiếp trên Windows VM ngày 29/12/2026 (`Update.cmd`/`Check.cmd`, sync v19 `1469 ms`, SafeSearch Google CNAME, NT6 `hcmus.edu.vn`, F5.08 `Access is denied` dưới tài khoản trẻ, F5.09 Watchdog tự dừng và rollback DNS) tại [evidence/Live_VM_2912.md](evidence/Live_VM_2912.md) **thuộc bản Dataset 210 trước sửa P2**. Bản sửa P2 đã PASS kiểm thử regression tự động; chưa chạy lại Live VM sau P2.

---

## 3. Tải bộ cài Windows x64 trực tiếp

- **Đường dẫn trong repository:** [dist/Final_version_update.zip](dist/Final_version_update.zip)
- **URL tải trực tiếp (GitHub raw):** `https://github.com/huy-truonghoang/Computer_Network_Project/raw/main/dist/Final_version_update.zip`
- **Kích thước:** `21.403.667` byte
- **SHA-256:** `e58f59a71ce4f9de2c5d896c5419e785cdc96876aefc3ec344fd73b27b549987`

Đối chiếu mã băm toàn bộ tệp bàn giao tại [SHA256SUMS.txt](SHA256SUMS.txt).

---

## 4. Yêu cầu môi trường

- **Server:** Python 3.12 x64 (Windows hoặc Linux), cài đặt theo `requirements-server.txt` (`fastapi==0.124.0`, `uvicorn==0.38.0`, `SQLAlchemy==2.1.9`, `argon2-cffi==25.1.0`, `cryptography==50.0.2`, `websockets==11.0.3`, `tldextract==5.4.0`, `pydantic>=2,<3`, `Jinja2>=3.1.6,<4`, `python-multipart>=0.0.20`, `tzdata`, `httpx>=0.27,<1`).
- **Agent (máy con):** Windows 10/11 x64 với **1 tài khoản Administrator** (chỉ để cài/cập nhật/gỡ Service) và **1 tài khoản Standard User** riêng cho trẻ (chạy Tray UI). Bộ cài `dist/Final_version_update.zip` đã đóng gói sẵn CPython runtime x64 và các thư viện trong `requirements-agent.txt` (`pywin32`, `pystray`, `Pillow`, `dnspython`, `websockets`, `psutil`, `tldextract`, `tzdata`).
- **Môi trường lab an toàn:** Nên dùng Windows VM sạch có snapshot, chứng chỉ TLS hợp lệ có SAN khớp IP/tên miền Server và CA lab được trình duyệt tin cậy.

---

## 5. Hướng dẫn khởi chạy Server HTTPS

Chi tiết đầy đủ xem [docs/SERVER_SETUP.md](docs/SERVER_SETUP.md). Từ PowerShell tại thư mục gốc repository (thay địa chỉ IP và đường dẫn mẫu theo môi trường lab):

```powershell
git clone https://github.com/huy-truonghoang/Computer_Network_Project.git
Set-Location .\Computer_Network_Project

python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-server.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -B scripts\start_server.py --store D:\OGK-Lab\server --host 192.168.56.10 --port 8000 --cert D:\OGK-Lab\tls\server.pem --key D:\OGK-Lab\tls\server.key
```

- **4 khóa bí mật độc lập (64 ký tự hex / 32 byte mỗi khóa):** Tạo 4 lần bằng `python -c "import secrets; print(secrets.token_hex(32))"` trong terminal riêng không ghi hình. Launcher đọc từ biến môi trường hoặc hỏi ẩn theo thứ tự: `SERVER_AES_GCM_KEY`, `DEVICE_JWT_SECRET`, `POLICY_HMAC_SECRET`, `COMMAND_HMAC_MASTER_KEY`. Giữ nguyên 4 khóa giữa các lần khởi động (chỉ chia sẻ `POLICY_HMAC_SECRET` cho bước cài Agent). Ghi lại giá trị **`Agent leaf SHA-256`** do launcher in ra.
- **Lưu trữ & 1 worker:** Server tạo `ogk.db` (SQLite WAL) và `ogk_uploads/` trong `--store` (nên tách khỏi mã nguồn). Chỉ chạy **1 worker** vì `WebSocketManager` lưu kết nối trong bộ nhớ.
- **Dashboard phụ huynh:** Mở `https://192.168.56.10:8000/family` đúng SAN → đăng ký (mật khẩu ≥ 10 ký tự) → thêm hồ sơ trẻ → bấm **Tạo mã ghép** (mã 8 ký tự, hạn 10 phút). TOTP 2FA tùy chọn nằm trong mục **Bảo mật**.
- **Quyền Admin (chỉ xem thống kê tổng `/admin/summary`):**
  ```powershell
  python scripts/set_role.py D:\OGK-Lab\server\ogk.db ten_tai_khoan admin
  ```
  (Thay `admin` bằng `parent` để thu hồi; thao tác hủy phiên cũ và ghi `role_changes`.)

---

## 6. Cài đặt, ghép nối, cập nhật và gỡ Agent trên Windows

Chi tiết đầy đủ xem [docs/INSTALLATION.md](docs/INSTALLATION.md).

1. **Chuẩn bị & kiểm tra bộ cài (`Check.cmd`):**
   Tạo snapshot VM, ghi lại `InterfaceIndex` và DNS gốc (không phải loopback), đối chiếu SHA-256 rồi giải nén:
   ```powershell
   Get-NetIPConfiguration
   Get-DnsClientServerAddress | Format-Table -AutoSize
   Get-FileHash .\dist\Final_version_update.zip -Algorithm SHA256
   Expand-Archive -LiteralPath .\dist\Final_version_update.zip -DestinationPath "$env:TEMP\OGK-Lab-Install" -Force
   Set-Location "$env:TEMP\OGK-Lab-Install\OpenGuardKids-win-x64"
   .\Check.cmd
   ```
   Kết quả mong đợi: `OK: isolated runtime, Service imports, TLS, SQLite, DNS dataset, Tk Tray`.

2. **Cài đặt mới & ghép nối (`Install.cmd`):**
   Chạy `Install.cmd` bằng **Run as administrator**. Nhập `COMPUTER\username` của tài khoản Standard của trẻ, URL HTTPS gốc (không có `/family`), pin SHA-256 chứng chỉ lá, file CA PEM (nếu dùng CA riêng), `POLICY_HMAC_SECRET`, tùy chọn `DNS` + `InterfaceIndex` + DNS upstream gốc (không dùng loopback), mã ghép 8 ký tự và xác nhận `YES`.

3. **Kích hoạt & kiểm tra trạng thái:**
   Đăng xuất Admin và **đăng nhập tài khoản Standard của trẻ tại console**. Tray chạy quyền user thường, tác vụ SYSTEM gọi SCM sau ~12 giây. Kiểm tra icon, thông báo khởi động và đồng hồ:
   ```powershell
   .\scripts\AgentSetup.ps1 Status
   Get-CimInstance Win32_Service -Filter "Name='OpenGuardKidsAgent'" | Select-Object Name,State,StartName
   sc.exe qfailure OpenGuardKidsAgent
   Get-ScheduledTask -TaskName 'OpenGuardKids-*'
   Get-DnsClientServerAddress
   nslookup -type=CNAME www.google.com 127.0.0.1
   nslookup dns.google 127.0.0.1
   ```
   *(Child View thật nằm ở Tray UI; trang W2/W3 độc lập dùng trạng thái cục bộ.)*

4. **Cập nhật giữ nguyên ghép nối (`Update.cmd`):**
   Cho trẻ đăng xuất → đăng nhập Admin → giải nén bản mới ra thư mục mới (ví dụ `C:\Temp\OGK-Update`) → chạy `.\Check.cmd` rồi `.\Update.cmd`. Không chạy `Uninstall.cmd` hoặc xóa `C:\ProgramData\OpenGuardKids` khi nâng cấp.

5. **Gỡ cài đặt (`Uninstall.cmd`):**
   Chạy `Uninstall.cmd` bằng **Run as administrator** từ thư mục bộ cài đã giải nén → gõ `REMOVE` để xóa tác vụ, dừng Service, khôi phục DNS gốc và gỡ Service → nhấn **Enter** để giữ `C:\ProgramData\OpenGuardKids` (hoặc gõ `ERASE` để xóa sạch dữ liệu cục bộ). Thu hồi thiết bị trên Dashboard `/family` và đối chiếu DNS trước/sau.

---

## 7. Các chức năng chính

| Nhóm chức năng | Mô tả thao tác trên Dashboard (`/family`) & Tray UI |
| --- | --- |
| **Quản lý thời gian & lịch** | Hạn mức ngày thường/cuối tuần, lịch 7×48 ô (30 phút/ô), ân hạn `0–300s`, ghi đè theo ngày; dừng đếm khi khóa/idle > 5 phút; cảnh báo 10/5/1 phút; chống lùi đồng hồ (`policy/expiry.py`). |
| **Kiểm soát ứng dụng & SHA-256** | Tự liệt kê ứng dụng thân thiện kèm trạng thái `Có SHA-256`, tách tiến trình nền và bảo vệ thành phần hệ thống. Chặn theo SHA-256 vẫn chặn khi trẻ đổi tên tệp `.exe`. |
| **Ngân sách nhóm ứng dụng (App Budget)** | Gán ứng dụng vào nhóm `Học tập` / `Trò chơi` với hạn mức phút/ngày độc lập; cảnh báo trên Tray và chỉ đóng ứng dụng thuộc nhóm khi hết ngân sách. |
| **Lọc DNS Proxy & SafeSearch** | Lọc trên `127.0.0.1:53` (UDP/TCP), dataset mặc định 210 mục (6 nhóm cho trẻ 6–11 tuổi), SafeSearch cưỡng chế CNAME (Google, Bing, DuckDuckGo, YouTube Restricted), ngoại lệ NT6 (`.edu.vn`, 111, PCCC, 115), chặn canary DoH/DDR, mở rộng miền phụ thuộc và `MAX_UPSTREAM_TTL=10`. |
| **Khóa/Mở khóa khẩn & +15 phút** | Đẩy lệnh qua WebSocket trong vài giây, phân biệt khóa thủ công và khóa do hết quota. |
| **Yêu cầu thêm giờ & Báo chặn nhầm** | Trẻ gửi từ Tray; phụ huynh duyệt/từ chối trên Dashboard; duyệt báo chặn nhầm tự cập nhật blacklist/whitelist và đồng bộ xuống Agent (DoH giữ nguyên 409). |
| **Nhiệm vụ thưởng giờ & Minh chứng** | Giao nhiệm vụ kèm tối đa **5 tệp minh chứng** (JPG/PNG/PDF, ≤ 5 MB/tệp) tách riêng theo `task_id`, duyệt cộng thưởng đúng một lần. |
| **Báo cáo, Audit, Purge & Offline** | Hiển thị đồng nhất theo múi giờ cấu hình (`policy.timezone`), lưu sự kiện tối đa 90 ngày, xóa lịch sử hoạt động (Purge) cả online và khi reconnect. Cache ngoại tuyến hết hạn sau 7 ngày (fail-closed, giữ ngoại lệ NT6 & host Server). |

---

## 8. Tài liệu, báo cáo kiểm thử, dataset & minh chứng

| Loại | Đường dẫn |
| --- | --- |
| **Báo cáo kiểm thử & nghiệm thu** | [FINAL_QA_REPORT.md](FINAL_QA_REPORT.md) (bản cuối DATASET210 sau P2) · [FINAL_REPORT.md](FINAL_REPORT.md) (tổng hợp + lịch sử `FINAL-TIME-FIX`) · [FINAL_AUDIT_REPORT.md](FINAL_AUDIT_REPORT.md) (audit lịch sử 20/12) |
| **Tài liệu triển khai & giới hạn** | [docs/INSTALLATION.md](docs/INSTALLATION.md) · [docs/SERVER_SETUP.md](docs/SERVER_SETUP.md) · [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md) · [docs/setup/T04-windows-service.md](docs/setup/T04-windows-service.md) · [docs/setup/REAL_WORLD_VALIDATION.md](docs/setup/REAL_WORLD_VALIDATION.md) |
| **Kiến trúc & quyền riêng tư** | [docs/architecture/lifecycle.md](docs/architecture/lifecycle.md) · [PRIVACY.md](PRIVACY.md) |
| **Dataset 210 & nguồn tham chiếu** | [dataset/domains_classification.json](dataset/domains_classification.json) · [dataset/test_domains_w2.json](dataset/test_domains_w2.json) · [dataset/OGK_Dataset_210_Sources.csv](dataset/OGK_Dataset_210_Sources.csv) *(bản chạy của Agent/Server đặt tại `data/`)* |
| **Minh chứng & log kiểm thử** | [evidence/Live_VM_2912.md](evidence/Live_VM_2912.md) · [evidence/T04-service-benchmark.md](evidence/T04-service-benchmark.md) · [evidence/T13.md](evidence/T13.md) · [evidence/T13-log.md](evidence/T13-log.md) · [evidence/dataset210_dns_resolution.json](evidence/dataset210_dns_resolution.json) · [evidence/logs/](evidence/logs/) (44 log) · [docs/evidence/](docs/evidence/) |
| **Bảng mã băm toàn bộ tệp bàn giao** | [SHA256SUMS.txt](SHA256SUMS.txt) |

---

## 9. Cấu trúc repository

| Vị trí | Nội dung | Phụ trách chính |
| --- | --- | --- |
| `agent/ogk_agent/service/` | Windows Service, vòng đời tiến trình, khóa/mở máy | Huy |
| `agent/ogk_agent/time_tracking/` | Quota, lịch 7×48, idle, cảnh báo, ân hạn, chống lùi đồng hồ | Huy |
| `agent/ogk_agent/app_control/` | Nhận diện tiến trình bằng tên và SHA-256, thực thi luật ứng dụng | Huy |
| `agent/ogk_agent/dns/` | DNS proxy, luật miền/subdomain, SafeSearch | Huy |
| `agent/ogk_agent/policy/` | Kiểm phiên bản, chữ ký toàn vẹn, áp chính sách và cache | Huy |
| `agent/ogk_agent/network/` | Enrollment, heartbeat, WebSocket, đồng bộ khi có mạng | Huy |
| `agent/ogk_agent/storage/` | SQLite cache, hàng đợi sự kiện, xóa dữ liệu cục bộ | Huy |
| `agent/ogk_agent/ipc/` | Giao tiếp có kiểm quyền giữa Service và Tray | Huy và Nam Bảo |
| `agent/ogk_agent/tray/` | Biểu tượng khay, đồng hồ, giải thích, yêu cầu, báo cáo của trẻ | Nam Bảo |
| `server/ogk_server/api/` | Endpoint auth, enroll, policy, events, commands, reports, audit | Hồng Anh |
| `server/ogk_server/auth/` | Mật khẩu, phiên, token, CSRF, phân quyền và ownership | Hồng Anh |
| `server/ogk_server/models/` | Mô hình SQLAlchemy và schema dữ liệu | Hồng Anh |
| `server/ogk_server/services/` | Nghiệp vụ policy, sự kiện, báo cáo, lưu trữ 90 ngày, purge | Hồng Anh |
| `server/ogk_server/dashboard/` | Luồng hiển thị và form cho phụ huynh/trẻ | Nam Bảo, Hồng Anh nối dữ liệu |
| `server/ogk_server/templates/`, `static/` | Trang Jinja2, CSS, JavaScript tối thiểu, giao diện điện thoại | Nam Bảo |
| `contracts/` | Mẫu JSON và quy tắc lỗi chung giữa Agent, Server, Tray | Cả nhóm |
| `data/classification/`, `data/test_domains/` | Dataset phân loại 210 mục & bộ miền kiểm thử đang dùng trong runtime | Nam Bảo |
| `dataset/` | Bản bàn giao Dataset 210 kèm tệp CSV nguồn tham chiếu (`OGK_Dataset_210_Sources.csv`) | Nam Bảo |
| `dist/Final_version_update.zip` | Bộ cài Windows x64 độc lập (đã đóng gói sẵn sau sửa P2) | Huy |
| `docs/` | Kiến trúc (`architecture/`), cài đặt/vận hành (`INSTALLATION.md`, `SERVER_SETUP.md`, `KNOWN_LIMITATIONS.md`, `setup/`), minh chứng (`evidence/`) | Cả nhóm |
| `evidence/` | Tổng hợp minh chứng cuối (`Live_VM_2912.md`, `T04-service-benchmark.md`, `T13*.md`, JSON DNS & 44 log QA) | Cả nhóm |
| `scripts/` | Lệnh hỗ trợ khởi chạy, kiểm thử và đóng gói | Cả nhóm |
| `tests/` | Kiểm thử Agent, Server, UI và tích hợp | Người làm module tương ứng |
| `FINAL_QA_REPORT.md`, `FINAL_REPORT.md`, `SHA256SUMS.txt` | Báo cáo QA, báo cáo tổng hợp và bảng băm toàn vẹn | Cả nhóm |

---

## 10. Hướng dẫn chạy lại các bộ kiểm thử quan trọng

Trên Windows có CPython 3.12 x64 (đầy đủ Tcl/Tk), trong môi trường ảo riêng trên bản sao không chứa DB thật:

```powershell
python -m pip install -r requirements-agent.txt -r requirements-server.txt

# 1. Benchmark DNS (UDP/TCP, 27 fixture lab-only, upstream giả lập) & Watchdog tray-loss
python scripts/t13_lab.py dns
python scripts/t13_lab.py tray-loss

# 2. Kiểm thử NT6/Watchdog, RC1 DNS/SafeSearch và giao diện W3
python -m unittest tests/agent/test_submission_safety.py tests/agent/test_rc1_dns_and_safesearch.py -v
python scripts/verify_w3.py

# 3. Integration T04–T05 & Native Named Pipe (chạy ngoài AppContainer)
python -m unittest tests/integration/test_t04_t05.py -v
$env:OGK_RUN_NATIVE_TESTS='1'
python -m unittest discover -s tests/agent -p test_secure_pipe_native.py -v

# 4. Đóng gói lại bộ cài (chỉ khi cần build lại)
python scripts/build_agent.py
```

- Chạy `test_service_storage.py` trong terminal Administrator trên VM để kiểm tra ACL `ProgramData` nâng quyền.
- Benchmark `python scripts/t13_lab.py quota` cần 3.600 giây, đồng hồ độc lập và tương tác thật.
- Xem chi tiết các giới hạn sandbox và cách chạy lại tại [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md).

---

## 11. Giới hạn hiện tại & nguyên tắc bảo mật

- **Giới hạn kỹ thuật chính:** Trình duyệt giữ kết nối QUIC/HTTP2 cũ hoặc cache nội bộ có thể trì hoãn chặn web vài giây sau khi đổi luật; DoH cấu hình cứng bằng địa chỉ IP không đi qua DNS cổng 53; ứng dụng UWP/WindowsApps khóa quyền đọc tệp có thể phải fallback theo `process_name`; chưa hỗ trợ nhiều phiên RDP song song; Server chạy đơn tiến trình (1 worker). Xem đầy đủ tại [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md).
- **Bảo mật repository công khai:** Không commit mật khẩu, token, khóa HMAC/AES/JWT, chứng chỉ riêng (`.pem`/`.key`), tệp DPAPI, cơ sở dữ liệu (`*.db`), dữ liệu thật của trẻ hay `.venv`. Xem `.gitignore`.
- **Nguyên tắc đồ án:** Event chỉ gồm đúng 7 trường và 9 loại theo `contracts/`; mọi lần chặn đều hiển thị lý do và người đặt luật; giữ danh sách miễn chặn thiết yếu (NT6) và không cản chức năng khẩn cấp của hệ điều hành.
