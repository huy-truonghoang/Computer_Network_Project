# Kiến trúc, giao thức và trạng thái phục hồi

Dashboard /family dùng cookie phiên và X-CSRF-Token với FastAPI. Server HTTPS một worker dùng SQLAlchemy, SQLite WAL và kết nối WSS /ws/device. Mỗi phụ huynh có nhiều hồ sơ, mỗi hồ sơ có thể liên kết nhiều máy. Admin chỉ có thêm thống kê tổng. Child-view dùng thiết bị ghép để lọc báo cáo theo hồ sơ.

1. POST /enrollment-codes cần phiên, CSRF và ownership. Mã 8 ký tự, 10 phút. /devices/enroll nhận mã và fingerprint, ghi consent, cấp device_id, access, refresh và vật liệu xác thực lệnh. Agent ghim chứng chỉ trước khi gửi header. Cài đặt bảo vệ pairing và khóa bằng DPAPI cùng ACL.
2. Service LocalSystem và Tray quyền thường tách phiên. Pipe cục bộ xét SID/session, chặn remote. Tray gửi readiness, idle, locked và foreground khi cần. Mất readiness thì Agent ngừng. SCM đặt hai lần restart sau 60 giây cho sự cố. Phiên mới đăng nhập kích hoạt Tray trước Service.
3. Mỗi 60 giây POST /devices/heartbeat mang quota, trạng thái và version. GET /devices/policy xác minh HMAC, child và version trước cập nhật cache và tick. Lệnh gấp truyền WSS, xác minh, lưu kết quả và ACK. Retry cùng command_id hoặc reward_id không nhân đôi giờ. Unlock gỡ hạn chế của Agent, không vượt xác thực Windows.
4. Mất mạng tiếp tục đếm bằng đồng hồ monotonic, dùng policy xác nhận cuối và queue SQLite. POST /events/batch truyền events, event_ids và purge_epoch. Chỉ ACK trọn lô, receipt chặn retry. Hết 7 ngày chọn fail-closed để tránh tăng quota bằng ngắt mạng. Giữ ngoại lệ NT6 và đường kết nối phục hồi. Đổi lại, sự cố Server kéo dài có thể hạn chế cả học tập. Cần tài khoản quản trị khôi phục.
5. DELETE /children/{id}/data?include_requests=true ghi epoch, xóa hoạt động và nội dung yêu cầu. Agent online nhận lệnh, offline nhận khi heartbeat lại. Epoch cũ không được ghi trở lại, Dashboard kiểm tra danh sách máy chờ. Xem PRIVACY.md về dữ liệu giữ lại.

## Cơ sở cho danh sách NT6

- [Cổng thông tin Nghệ An dẫn đến tongdai111.vn](https://datafiles.nghean.gov.vn/nan-ubnd/2939/steeringdocument/2025_cv_bao_ve_te_tr_20250815120250815111839074_Signed.pdf)
- [Cục Cảnh sát PCCC và CNCH](https://cspccc.canhsatpccc.gov.vn/vi/introduce/general-introduction)
- [Trung tâm Vận chuyển cấp cứu 115 Quảng Ninh](https://115.soytequangninh.gov.vn/p/3-nang-cao-nang-luc-cap-cuu-y-te)

Danh sách hữu hạn. Miễn tên miền không chứng minh gọi khẩn cấp được khi desktop bị khóa. Không gọi thử tổng đài thật.
