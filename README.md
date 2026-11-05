# OpenGuard Kids

Đồ án môn Mạng máy tính: ứng dụng hỗ trợ phụ huynh quản lý việc sử dụng máy Windows 10/11 của trẻ theo cách minh bạch. Đây là bộ khung để ba thành viên phát triển song song theo tài liệu mô tả của giảng viên và kế hoạch 7 tuần. Hiện chưa có chức năng nào được triển khai.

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

Ba tệp nguồn đang nằm ở thư mục cha của dự án: `Mô tả đồ án của giảng viên.docx`, `Kế hoạch thực hiện OpenGuard Kids.docx`, và `Kế Hoạch 7 Tuần & Bảng Theo Dõi Đánh Giá.xlsx`. Chúng chưa được đưa vào repo; trước khi công khai, nhóm nên quyết định quyền chia sẻ các tệp này. `PRIVACY.md` là khung cần hoàn thiện khi chốt lược đồ dữ liệu.
