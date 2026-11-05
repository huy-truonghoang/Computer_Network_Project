# Hợp đồng giữa các thành phần

Đặt tại đây mẫu JSON ngắn, quy tắc lỗi và cách thử cho Policy/API, Event và phong bì đồng bộ, IPC Service–Tray, command/request, report/purge. Chỉ tạo tệp khi nhóm chốt schema; không coi tên thư mục là schema đã hoàn thành.

- Cuối tuần 1: Policy/API, IPC, Event/expiry.
- Đầu tuần 3: command/request.
- Đầu tuần 4: report/purge.

Event giữ đúng 7 trường theo đề. Khóa chống trùng của lô đồng bộ, lý do chặn và phản hồi yêu cầu nằm trong payload riêng.
