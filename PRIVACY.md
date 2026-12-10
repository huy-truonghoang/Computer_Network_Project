# Chính sách quyền riêng tư — OpenGuard Kids

Tài liệu mô tả các trường dữ liệu được ghi nhận, mục đích sử dụng, thời gian lưu trữ và đối tượng được xem trong hệ thống báo cáo & quy định.

## Bảng trường dữ liệu (F3.07)

| Field | Mục đích sử dụng | Thời gian lưu (Retention) | Người được xem |
| :--- | :--- | :--- | :--- |
| `ts`, `duration_sec` | Tính thời lượng sử dụng và lọc báo cáo theo ngày/múi giờ | Tối đa 90 ngày hoặc theo lệnh xóa | Phụ huynh & Trẻ (cùng dữ liệu báo cáo) |
| `device_id`, `child_id` | Liên kết đúng thiết bị và hồ sơ trẻ trong gia đình | Theo vòng đời ghép thiết bị | Phụ huynh & Hệ thống |
| `type`, `subject` | Ghi nhận sự kiện (`app_start`, `app_stop`, `domain_query`, `quota_warning`, `locked`, `unlock_request`, `blocked_app`, `blocked_domain`, `override_granted`) với tên app hoặc domain cấp hai | Tối đa 90 ngày | Phụ huynh & Trẻ |
| `policy_id` / audit log | Theo dõi phiên bản luật áp dụng và lịch sử thay đổi quy định (người đặt, thời điểm, IP, giá trị cũ/mới) | Theo lịch sử chính sách & kỳ báo cáo | Phụ huynh & Trẻ |

## Dữ liệu không thu thập
- Không lưu URL đầy đủ, nội dung gõ phím (keystroke), nội dung chat/email/tài liệu hay ảnh chụp màn hình.
- Các trường thừa không phục vụ mục đích trên không được lưu trữ.
