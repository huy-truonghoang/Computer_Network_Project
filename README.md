# OpenGuard Kids

Ứng dụng quản lý thời gian sử dụng Windows minh bạch cho gia đình. Bản nghiệm thu 20/12/2026 chỉ dùng trên lab được phép. Đọc [kết quả và kịch bản demo](FINAL_AUDIT_REPORT.md) và [phạm vi dữ liệu](PRIVACY.md). Cần VM sạch có snapshot, tài khoản quản trị khôi phục riêng và tài khoản chuẩn cho Tray. Không thử trên trẻ thật hay máy đang sử dụng hằng ngày.

## 1. Máy Server

Dùng Python 3.12 x64. Chuẩn bị mạng lab và chứng chỉ TLS có SAN khớp tên hoặc IP Server. Trình duyệt cần tin CA lab. Từ PowerShell tại gốc repo, thay địa chỉ và đường dẫn mẫu theo máy thực.

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-server.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe scripts\start_server.py --store D:\OGK-Lab\server --host 192.168.56.10 --port 8000 --cert D:\OGK-Lab\tls\server.pem --key D:\OGK-Lab\tls\server.key
~~~

Tạo bốn khóa độc lập, mỗi khóa 32 byte ngẫu nhiên dạng 64 ký tự hex. Có thể chạy riêng bốn lần lệnh `python -c "import secrets; print(secrets.token_hex(32))"` trong terminal riêng không ghi hình. Lưu trong kho bí mật. Launcher đọc biến môi trường hoặc hỏi ẩn theo thứ tự SERVER_AES_GCM_KEY, DEVICE_JWT_SECRET, POLICY_HMAC_SECRET, COMMAND_HMAC_MASTER_KEY. Giữ nguyên bốn khóa cho các lần sau. Chỉ chia sẻ POLICY_HMAC_SECRET với quản trị viên cài Agent. Ghi lại pin SHA-256 chứng chỉ lá do launcher in ra.

Dùng thư mục trống cho demo. Server ghi ogk.db tại --store. Nếu chuyển DB cũ, dừng Server, sao lưu cả DB, WAL, SHM và khóa trước khi thử trên bản sao. Startup thêm schema, mã hóa dữ liệu cũ và băm fingerprint. Sai khóa AES sẽ dừng. Không tự đổi khóa hay chạy nhiều worker vì WebSocket manager nằm trong bộ nhớ.

Mở **https://192.168.56.10:8000/family** theo đúng SAN. Đăng ký tài khoản, đặt mật khẩu ít nhất 10 ký tự, thêm hồ sơ trẻ. Tạo mã ghép khi máy trẻ đã sẵn sàng. TOTP tùy chọn nằm trong Bảo mật. Sau khi xác nhận, chờ mã mới trước khi đăng nhập. Không ghi hình QR hay mã ghép.

Admin chỉ được thêm quyền xem thống kê tổng tại /admin/summary. Operator trên máy Server dùng `python scripts/set_role.py D:\OGK-Lab\server\ogk.db ten_tai_khoan admin`. Thay admin bằng parent để thu hồi. Thao tác hủy phiên cũ và ghi role_changes. Quyền xem hồ sơ vẫn theo chủ sở hữu.

## 2. VM Windows 10/11 x64

1. Tạo snapshot. Ghi lại adapter và DNS hiện tại. Chạy từ thư mục chứa dist. Kiểm tra SHA-256 khớp báo cáo trước khi chạy ZIP.

~~~powershell
Get-NetIPConfiguration
Get-DnsClientServerAddress | Format-Table -AutoSize
Get-FileHash .\dist\OpenGuardKids-win-x64.zip -Algorithm SHA256
Expand-Archive -LiteralPath .\dist\OpenGuardKids-win-x64.zip -DestinationPath "$env:TEMP\OGK-Lab-Install"
Set-Location "$env:TEMP\OGK-Lab-Install\OpenGuardKids-win-x64"
.\Check.cmd
~~~

2. Chạy Install.cmd bằng Run as administrator. Nhập COMPUTER\username của tài khoản chuẩn, URL HTTPS gốc không có /family, pin, CA PEM nếu cần và POLICY_HMAC_SECRET. Để demo DNS hệ điều hành, chỉ trên VM có snapshot, nhập DNS, InterfaceIndex và IP DNS upstream ban đầu, không dùng loopback. Mã ghép 8 ký tự có hạn 10 phút. Chỉ nhập YES khi đã được đồng ý. Bộ cài từ chối ghi đè cài đặt cũ.
3. Đăng xuất rồi đăng nhập tài khoản chuẩn tại console. Tray chạy quyền thường, tác vụ SYSTEM gọi SCM sau 12 giây. Kiểm tra icon, thông báo và đồng hồ. Nếu không có Tray, dừng demo và xem log. Không ép Agent chạy ẩn.
4. Dashboard chọn Tìm thiết bị vừa ghép. Thực hiện 13 bước trong báo cáo. Dùng /family của Server chính. Child View thật nằm ở Tray. Trang W2/W3 độc lập dùng trạng thái cục bộ, không dùng cho demo liên thông.

~~~powershell
Get-CimInstance Win32_Service -Filter "Name='OpenGuardKidsAgent'" | Select-Object Name,State,StartName
sc.exe qfailure OpenGuardKidsAgent
Get-ScheduledTask -TaskName 'OpenGuardKids-*'
Get-DnsClientServerAddress
nslookup -type=CNAME www.google.com 127.0.0.1
nslookup dns.google 127.0.0.1
~~~

5. Gỡ bằng Uninstall.cmd từ bản giải nén gốc, chạy quyền quản trị. Xác nhận REMOVE, nhấn Enter giữ dữ liệu khi được hỏi ERASE. Không xóa backup nếu DNS chưa phục hồi. Đối chiếu DNS, tác vụ và Service với trước khi cài. Thu hồi thiết bị trên Dashboard. Nếu không khôi phục được, quay về snapshot. Dừng Server bằng Ctrl+C.

## 3. Build và tái kiểm

Trên Windows có CPython x64 đầy đủ Tcl/Tk, từ gốc repo trong môi trường ảo riêng, dùng bản sao không có DB thật.

~~~powershell
python -m pip install -r requirements-agent.txt -r requirements-server.txt
python scripts/build_agent.py
python scripts/t13_lab.py dns
python scripts/t13_lab.py tray-loss
python scripts/verify_w3.py
$env:OGK_RUN_NATIVE_TESTS='1'
python -m unittest discover -s tests/agent -p test_secure_pipe_native.py -v
~~~

Chạy native ngoài AppContainer. Chạy test_service_storage.py trong terminal quản trị VM. Benchmark `python scripts/t13_lab.py quota` cần 3.600 giây, đồng hồ độc lập và tương tác thật. Dùng khóa riêng cho lab. Không dùng kết quả smoke test thay thế thời lượng yêu cầu.

## Nguyên tắc của đồ án

- Agent phải hiện biểu tượng khay và thông báo khi khởi động; nếu không thể hiện biểu tượng thì dừng.
- Chỉ ghi siêu dữ liệu được cho phép. Không ghi URL đầy đủ, tiêu đề cửa sổ, nội dung gõ phím, tin nhắn, tài liệu hay ảnh màn hình.
- Trẻ xem được báo cáo và lịch sử đổi luật, có thể xin thêm giờ hoặc báo trang bị chặn nhầm; mọi lần chặn có lý do và người đặt luật.
- Giữ danh sách miễn chặn thiết yếu và không cản chức năng khẩn cấp của hệ điều hành.
- Chỉ thử trên máy lab hoặc VM được đồng ý. Không có chế độ ẩn hoặc gửi dữ liệu hoạt động tới bên thứ ba.
- Chỉ làm các mục thuộc mô tả đồ án. Không tạo nhánh tính năng cải tiến riêng trong cấu trúc hiện tại.

## Cây thư mục và người phụ trách chính

| Vị trí | Nội dung cần đặt vào | Phụ trách chính |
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
| `contracts/` | Mẫu JSON và quy tắc lỗi chung giữa Agent, Server, Tray; chốt theo từng tuần | Cả nhóm |
| `data/classification/` | Bảng phân loại ít nhất 200 mục theo 6 nhóm | Nam Bảo |
| `data/test_domains/` | Bộ miền kiểm thử công khai, an toàn và kết quả mong đợi | Nam Bảo |
| `tests/` | Kiểm thử Agent, Server, UI và luồng tích hợp | Người làm module tương ứng |
| `docs/architecture/` | Sơ đồ và quyết định kiến trúc, gồm cách xử lý policy hết hạn | Cả nhóm |
| `docs/setup/` | Hướng dẫn chạy, cài/gỡ trên Windows lab, TLS lab | Huy và Hồng Anh |
| `docs/evidence/` | Minh chứng nghiệm thu theo mã yêu cầu | Cả nhóm |
| `docs/report/` | Báo cáo, slide và phần giải thích module | Cả nhóm |
| `scripts/` | Lệnh hỗ trợ chạy, kiểm thử và đóng gói | Người cần sử dụng |

Các thư mục có `.gitkeep` để Git giữ được bộ khung trước khi có mã nguồn. Khi thêm tệp thực, có thể xóa `.gitkeep` trong cùng thư mục.

## Làm việc chung

1. Đọc mô tả của giảng viên và kế hoạch 7 tuần trước khi triển khai. Bảng phân công và checklist trong Excel là nơi theo dõi tiến độ, không phải bằng chứng chức năng đã hoàn thành.
2. Chốt JSON chung trong `contracts/` trước khi nối hai phần. Event chỉ có đúng 7 trường và 9 loại theo đề; `idempotency_key` nằm trong phong bì đồng bộ, không thêm vào Event.
3. Đặt kiểm thử gần phần việc tương ứng trong `tests/`; lưu minh chứng có thể kiểm tra trong `docs/evidence/`. Không đánh dấu đạt nếu chưa có kết quả và bằng chứng.
4. Không commit mật khẩu, token, khóa mã hóa, chứng chỉ riêng, cơ sở dữ liệu cục bộ, dữ liệu thật của trẻ hoặc môi trường Python. Xem `.gitignore`.

## Tài liệu nguồn

Ba tệp nguồn đang nằm ở thư mục cha của dự án: `Mô tả đồ án của giảng viên.docx`, `Kế hoạch thực hiện OpenGuard Kids.docx`, và `Kế Hoạch 7 Tuần & Bảng Theo Dõi Đánh Giá.xlsx`. Chúng chưa được đưa vào repo; trước khi công khai, nhóm nên quyết định quyền chia sẻ các tệp này. `PRIVACY.md` ghi lại trường và thời hạn hiện hành.
