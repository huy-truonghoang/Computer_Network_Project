# T04 — Chạy Agent, IPC có quyền và Service trên Windows lab

Chạy các lệnh tại thư mục gốc repository bằng Python 3.12. Cấu hình lab được lưu trong `data/local/service_config.json` và đã bị Git bỏ qua. Không đưa token hoặc DB vào bài nộp.

Máy khác cài dependency Agent bằng `python -m pip install -r requirements-agent.txt`. Demo T05 cần `fastapi`, `uvicorn`, `sqlalchemy` và `argon2-cffi`. Test tích hợp ASGI cần thêm `httpx`.

## 1. Chạy nhanh trước khi nộp

Terminal 1, giữ icon Tray hiển thị:

```powershell
python -m agent.ogk_agent.tray.tray_ui
```

Terminal 2:

```powershell
python -m agent.ogk_agent.service.console --tray-activity --secure-pipe --data-dir data/local/t04-demo
```

Terminal 3:

```powershell
python tests/agent/pipe_client.py get_status
```

Quan sát `used_seconds` và `remaining_seconds`. Nhấn Ctrl+C ở terminal Agent để kết thúc. Policy demo cấp 70 giây mỗi ngày và 10 giây ân hạn. Chế độ mô phỏng vẫn hiển thị trạng thái blocked. Dữ liệu demo dùng thư mục riêng.

Chỉ khi nghiệm thu khóa thật trên môi trường được đồng ý, dùng `--allow-workstation-lock` với Tray lab `agent.ogk_agent.tray.tray_demo` hoặc Agent console trong chế độ đọc trực tiếp. Tray UI dùng cho demo tích hợp chạy chế độ mô phỏng.

### Demo với API T05

Chạy Server từ một thư mục lab mới. T05 tạo `ogk.db` theo thư mục làm việc. Trong terminal Server, đặt `DEVICE_JWT_SECRET` và `POLICY_HMAC_SECRET` thành hai khóa ngẫu nhiên riêng dành cho lab. Terminal Agent nhận cùng giá trị thứ hai qua `OGK_POLICY_HMAC_SECRET`.

```powershell
# Chạy tại thư mục lab, với $repo là đường dẫn tuyệt đối tới repository
python -m uvicorn main:app --app-dir "$repo/server/ogk_server" --host 127.0.0.1 --port 8000
```

Dùng `/docs` hoặc một HTTP client giữ cookie để gọi `POST /parents`, `POST /auth/login`, `POST /parents/{parent_id}/children` và `POST /enrollment-codes`. Dùng cookie phiên và header `X-CSRF-Token` lấy từ login cho hai API sau.

```powershell
# Tại repo, Agent đang dừng. Dùng chung thư mục cho hai lệnh.
python -m agent.ogk_agent.network.device_client --server http://127.0.0.1:8000 --data-dir data/local/t04-api-lab
python -m agent.ogk_agent.service.console --tray-activity --secure-pipe --data-dir data/local/t04-api-lab
```

Mở `tray_ui` trước khi chạy Agent. Sau khi Tray hiển thị Policy thật v1, gọi `PUT /children/{child_id}/policy` qua phiên phụ huynh và CSRF. Gửi `content` gồm `daily_quota_minutes`, `schedule` và `grace_period_sec`. Sau nhịp Heartbeat kế tiếp, Agent ghi log version v2 và Tray hiển thị hạn mức mới. Dashboard cổng 8001 vẫn dùng dữ liệu riêng của bản demo.

## 2. Cấu hình cho Service

```powershell
python scripts/configure_t04.py
```

Nếu cấu hình đã được chuẩn bị:

```powershell
python scripts/configure_t04.py --check
```

SID mặc định là tài khoản chạy lệnh. Nếu Tray chạy bằng tài khoản khác, dùng `--sid S-1-5-21-...`; chỉ dùng `--force` khi muốn thay cấu hình cũ. `allowed_session_id: null` nghĩa là cố định vào phiên console đang hoạt động lúc Service bắt đầu. Chưa hỗ trợ nhiều phiên/RDP đồng thời.

Agent đã ghép máy đọc thông tin ghép trong `data_dir` của Service. DPAPI ràng buộc file này với tài khoản Windows đã ghép. Với SCM chạy bằng SYSTEM, cần quy trình cấp thông tin ghép và khóa dưới đúng tài khoản Service trước khi nghiệm thu. Nghiệm thu API T05 hiện dùng console lab.

## 3. Cài và thử Service — chỉ trên lab/VM được đồng ý

Service mặc định dùng SYSTEM. Mã nguồn, cấu hình và Python runtime phải ở vị trí SYSTEM đọc được và tài khoản được quản lý không sửa được. Chạy từ repo/Python trong thư mục người dùng chỉ phù hợp thử nghiệm lab, không phải triển khai chống sửa đổi. Không đổi Service thành tự khởi động trên máy cá nhân để thử vội. Script smoke dành cho trường hợp tài khoản lab mở terminal Admin cũng là tài khoản đang chạy Tray.

Trong PowerShell Administrator, tại gốc repo:

```powershell
python agent/ogk_agent/service/windows_service.py install
```

Mở Tray ở terminal người dùng bình thường. Sau đó dùng bài smoke tự dừng Service:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/smoke_t04_service.ps1
```

Điều khiển thủ công:

```powershell
python agent/ogk_agent/service/windows_service.py start
python agent/ogk_agent/service/windows_service.py stop
python agent/ogk_agent/service/windows_service.py remove
```

Log: `data/local/service/agent.log`; DB: `data/local/service/agent.db`. Lỗi trước khi mở được log được ghi vào Windows Application Event Log. Kiểm tra đường dẫn Python/DLL và quyền đọc nếu SCM báo 1053 hoặc không khởi động được.

Recovery trên máy đã đo được đặt ở Properties → Recovery của OpenGuard Kids Agent:

- First failure: Restart the Service.
- Second failure: Restart the Service.
- Subsequent failures: Take No Action.
- Reset fail count: 1 day; restart delay: 1 minute.
- Enable actions for stops with errors: bật.

Kiểm tra cấu hình:

```powershell
sc.exe qfailure OpenGuardKidsAgent
sc.exe qfailureflag OpenGuardKidsAgent
```

Crash/lỗi worker được đưa ra thành lỗi Service. Mất báo cáo Tray hoặc người dùng chủ động Stop là dừng bình thường, không cố khởi động lại để chạy thiếu icon.

## 4. Kiểm tra tự động và giới hạn nghiệm thu

```powershell
python -m unittest discover -s tests/agent -p 'test_*.py' -v
python -m unittest discover -s tests/integration -p 'test_t04_t05.py' -v
```

Bật thêm Pipe Windows native (không UI / khóa desktop / cài Service):

```powershell
$env:OGK_RUN_NATIVE_TESTS = '1'
python -m unittest discover -s tests/agent -p 'test_*.py' -v
Remove-Item Env:OGK_RUN_NATIVE_TESTS
```

Counter, lịch, cảnh báo, ân hạn giữ logic đã viết. Native tests dùng DB tạm, kiểm tra SID/phiên, trao đổi nhiều kết nối và Stop. Callback Service được kiểm tra bằng mô phỏng; chưa coi đó là kết quả SCM thật. Việc khóa vật lý, thời gian ngoài lịch ≤5 giây và luồng Dashboard với API thật phải được quan sát trên lab trước khi đánh dấu nghiệm thu.

Ngày 28/11/2026: toàn bộ 36 tests đạt khi bật native tests; không mở UI hoặc khóa desktop trong lượt kiểm tra tự động. Bài native đo Policy → Counter → IPC nhận yêu cầu chặn ngoài lịch trong 2,015 giây với nhịp client 2 giây. Đây là mô phỏng phía Tray qua Pipe thật, chưa chứng minh thời gian khóa desktop vật lý.

DACL gồm SYSTEM, Administrators, tài khoản Tray đọc/ghi và tài khoản server toàn quyền khi cần. Khi console server và Tray cùng SID, Windows không phân biệt hai process bằng SID nên hiệu lực quyền không mô phỏng được sự tách SYSTEM/child. IPC còn kiểm tra SID + session sau khi nhận message; chưa xác minh chữ ký/hash của tiến trình Tray. `icon_ready` là xác nhận của chương trình, không chứng minh Shell thực sự đang vẽ icon sau Explorer restart.

Policy được lưu trong bảng `policy_state` của cùng DB; trạng thái quota/ân hạn nằm trong `counter_state`. Khi Start, Agent kiểm tra lại Policy cache rồi mới phục hồi Counter; chỉ dùng mẫu nếu chưa có cache. Policy mới được ghi trước khi công bố version mới trong RAM. Một lần ghi SQLite khi đổi Policy nằm trong `state_lock` để IPC không đọc trạng thái áp dụng dở; các lần ghi số giây mỗi nhịp vẫn nằm ngoài lock. Cache không hợp lệ hoặc lỗi ghi sẽ báo lỗi thay vì âm thầm đổi về luật mẫu. Nâng cấp DB cũ không xóa số giây đã dùng.

Chưa xác minh chữ ký Policy. `child_id=1` và Policy mẫu hiện chỉ dùng cho lab; định danh trẻ/thiết bị thật cần ghép với T05. Quota được checkpoint mỗi nhịp, nên crash có thể mất phần thời gian kể từ lần ghi gần nhất; cache Policy và checkpoint quota chưa phải một giao dịch chung. Contract activity vẫn là DRAFT cần chốt với nhóm.

## 5. Bàn giao T04 và phụ thuộc T05

Phần Agent độc lập đã có: Windows Service + Recovery trên máy đo; IPC kiểm tra tài khoản/phiên; đọc hoạt động từ Tray; quota ngày thường/cuối tuần; lịch 7×48; cảnh báo 10/5/1; ân hạn; phục hồi thời gian và Policy; client heartbeat 60 giây + GET Policy. Khóa desktop mặc định tắt.

Thông tin cần nhận từ Hồng Anh trước khi ghép API thật:

- Branch/commit chứa phần T05 và hướng dẫn chạy Server, địa chỉ truy cập được từ Agent.
- Endpoint heartbeat và lấy Policy: method, đường dẫn, body/header, ví dụ JSON thành công/lỗi, trường báo `policy_version`.
- Cách đăng ký/ghép thiết bị, lấy token, xác định `child_id`/device; không commit token thật.
- Policy v0/v1 mẫu đúng schema thời gian/lịch mà Server trả; thống nhất quy tắc tăng version. Nếu format khác mẫu lab thì bổ sung chuyển đổi sau khi chốt contract.

Khi nhận đủ: nối cấu hình thật → kiểm tra đổi Policy qua Dashboard/Server → Agent áp dụng → Tray nhận. Nghiệm thu khóa desktop vật lý / ngoài lịch ≤5 giây và quan sát thông báo Tray là phần riêng; số đo mô phỏng không thay thế bước này. Vì các phần này còn chờ, bản nộp hiện tại chưa đánh dấu toàn bộ T04 đạt 100%.
