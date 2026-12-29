# OpenGuard Kids — Quyền riêng tư

Chỉ triển khai minh bạch trên máy Windows thuộc phạm vi quản lý và có đồng ý của người thử cùng phụ huynh. Ghép máy tạo bản ghi đồng ý. Không thu nội dung phím, màn hình, chat, tài liệu, tiêu đề cửa sổ, lịch sử URL hay nội dung trang. Không gửi báo cáo tới dịch vụ phân tích. DNS chuyển truy vấn được phép tới upstream do quản trị viên cấu hình. Resolver có thể thấy tên được hỏi. Bộ lọc dùng danh sách hậu tố cục bộ.

| Trường hoặc nhóm | Mục đích | Thời hạn và xóa | Ai được dùng |
|---|---|---|---|
| ts, device_id, child_id, type, subject, duration_sec, policy_id | Báo cáo theo ngày, top app/miền và sự kiện quản lý | 90 ngày, dọn lúc khởi động và mỗi 24 giờ hoặc theo purge | Phụ huynh sở hữu và trẻ đã ghép |
| id, client_event_id cũ, event_ids, payload_hash, epoch, ACK | Định tuyến, retry và chống phát lại | Biên nhận kỹ thuật giữ theo DB, chưa có TTL riêng | Agent và Server |
| Username, password_hash Argon2id, số lần sai, locked_until, vai trò | Xác thực và phân quyền | Theo tài khoản, khóa 15 phút sau 5 lần sai | Server, chủ tài khoản thấy username |
| Session hash, CSRF hash, hạn, thu hồi | Phiên Dashboard | Mất hiệu lực sau 12 giờ hoặc logout, chưa dọn hết hàng cũ | Server và trình duyệt chủ phiên |
| TOTP secret, pending, pending_until, last_step | Xác thực hai bước, chống dùng lại | AES-GCM. QR chờ có hiệu lực 5 phút, thay khi tạo mới, xóa pending khi xác nhận. Secret đã bật theo tài khoản | Server và ứng dụng Authenticator đã chọn |
| display_name, device_name, fingerprint, ChildDevice, trạng thái và last_seen | Nhận diện hồ sơ và máy | Hai tên mã hóa AES-GCM. Server lưu SHA-256 fingerprint. Bản gốc ở thư mục được bảo vệ trên máy. Giữ liên kết qua purge | Gia đình sở hữu, Agent và Server |
| Code hash, consent, token hash, device_secret_hash, command key | Ghép máy, làm mới và xác nhận lệnh | Mã 10 phút, access 15 phút, refresh 30 ngày hoặc thu hồi. Đồng ý và biên nhận còn theo DB | Server và Agent. Pairing dùng DPAPI |
| Policy, schedule, app_rules, dns_rules, app_budgets, chữ ký, cache và watermark | Thực thi, xác minh toàn vẹn và chống lùi giờ | Policy hiện hành, chuyển sang chế độ hạn chế sau 7 ngày không xác nhận. Không xóa luật khi purge | Gia đình sở hữu, Agent và Server |
| target, reason, review_note, trạng thái, thời gian, số phút | Xin giờ, báo nhầm và trả lời do người dùng nhập | Mã hóa ba trường văn bản. Dọn nội dung sau 90 ngày hoặc purge có include_requests. Giữ ID, liên kết, loại, trạng thái và thời điểm tạo để chống lặp | Parent và thiết bị liên quan |
| Reward title, phút, trạng thái, reward_id, command_id, receipt | Giao việc và cộng thưởng một lần | Title mã hóa, nhiệm vụ và receipt theo DB, giữ qua purge | Parent, thiết bị ghép và Server |
| Reward evidence (tên tệp gốc mã hóa, loại JPG/PNG/PDF, dung lượng, SHA-256, tệp ngẫu nhiên ngoài static) | Minh chứng hoàn thành nhiệm vụ do trẻ chủ động đính kèm (tối đa 5 MB) | Xóa khi từ chối, khi purge kèm `include_requests=true` hoặc xóa toàn bộ hồ sơ | Parent sở hữu và thiết bị liên quan |
| Detected apps (`process_name`, `display_name`, `sha256` tùy chọn, `last_seen_at`; không lưu đường dẫn) | Gợi ý danh sách ứng dụng thân thiện để phụ huynh chọn chặn/cho phép/đặt ngân sách | Tối đa 200 mục/thiết bị; xóa khi purge dữ liệu hoạt động hoặc xóa hồ sơ | Parent sở hữu và thiết bị liên quan |
| Usage theo nhóm, ngày, snapshot, quota, bộ đếm và grace | Ngăn cấp lại giờ khi offline hoặc restart | Snapshot mới nhất, xóa khi purge hoặc quá 90 ngày. Bộ đếm thực thi giữ qua purge và cập nhật theo ngày | Parent, trẻ và Agent |
| Audit actor_id, IP, thời gian, action, target, cũ/mới, role_changes | Truy vết thay đổi và phân quyền | Audit và command có vòng đời riêng, chưa có TTL chung. Không chép lời phản hồi mới vào audit | Lịch sử policy cho cả hai view, operator có quyền DB với audit quản trị |
| Log kỹ thuật, bản sao DNS và cấu hình | Khôi phục sự cố và DNS | Log Service xoay vòng, config theo cài đặt. Gỡ có tùy chọn giữ dữ liệu | SYSTEM và quản trị viên máy |

Event có 9 loại gồm app_start, app_stop, domain_query, blocked_app, blocked_domain, quota_warning, locked, unlock_request, override_granted. Subject là basename tiến trình, miền đăng ký hoặc mã trạng thái cho sự kiện hệ thống. DNS ghi mẫu khớp luật hoặc miền đăng ký công khai rút gọn bằng PSL đối với truy vấn hợp lệ ngoài dataset (không lưu subdomain, URL đầy đủ, từ khóa tìm kiếm, hostname nội bộ/arpa hay lưu lượng ngoại lệ NT6). Giao thức mới truyền event_ids riêng, còn hỗ trợ client_event_id ở lớp vận chuyển cũ.

**Giới hạn xóa.** Dashboard xóa Event và snapshot, làm rỗng nội dung yêu cầu, ẩn khỏi báo cáo và yêu cầu Agent xóa queue qua epoch. Máy offline hoàn tất khi kết nối lại. API cũ không có include_requests chỉ xóa hoạt động và snapshot. Không xóa hồ sơ, enrollment, audit, nhiệm vụ, biên nhận, backup hay tài khoản. Không bảo đảm tẩy vật lý mọi bản sao SQLite/WAL. Hạn sử dụng mã khác với thời điểm dọn bản ghi. Không nhập bí mật, URL riêng hoặc thông tin cá nhân vào tên, ghi chú và nhiệm vụ.


### Xóa toàn bộ hồ sơ

Phụ huynh chọn hồ sơ trong **Thêm hồ sơ và ghép máy** và yêu cầu xóa toàn bộ. Server xóa hồ sơ, thiết bị riêng của hồ sơ, dữ liệu thống kê, chính sách, sự kiện, yêu cầu, nhiệm vụ và nhật ký liên quan. Thông tin ghép máy cũ mất hiệu lực. Agent dừng thực thi, phục hồi DNS, xóa cache, thông tin ghép và log trên máy. Máy đang offline tiếp tục nằm trong số máy chờ đến khi xác nhận.
Server giữ mã yêu cầu ngẫu nhiên và tài khoản đã thực hiện để phụ huynh xem tiến độ. Mỗi máy chờ có một mã kiểm chứng băm và không lưu tên hay ID của trẻ hoặc thiết bị trong bảng tiến độ. Mã máy chờ bị xóa sau khi Agent xác nhận. Bản sao lưu và snapshot quản trị có vòng đời riêng. Quản trị viên cần xử lý các bản sao đó khi xóa dữ liệu thật.
