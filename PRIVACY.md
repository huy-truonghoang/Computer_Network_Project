# Quyền riêng tư và dữ liệu

Tài liệu này là khung kiểm kê dữ liệu bắt buộc của đồ án. Cần cập nhật theo lược đồ thực tế trước khi nghiệm thu. Không thêm trường chỉ để thuận tiện lập trình nếu không giải thích được mục đích, thời hạn lưu và người được xem.

| Trường trong Event | Mục đích | Thời hạn lưu | Người được xem |
| --- | --- | --- | --- |
| `ts` | Xác định thời điểm hoạt động | Tối đa 90 ngày đối với bản ghi hoạt động | Phụ huynh và trẻ của thiết bị tương ứng |
| `device_id` | Gắn hoạt động với thiết bị đã ghép | Tối đa 90 ngày trong Event | Phụ huynh và trẻ tương ứng; hệ thống để đối chiếu |
| `child_id` | Gắn hoạt động với trẻ | Tối đa 90 ngày trong Event | Phụ huynh và trẻ tương ứng; hệ thống để đối chiếu |
| `type` | Phân loại một trong 9 sự kiện được phép | Tối đa 90 ngày | Phụ huynh và trẻ tương ứng |
| `subject` | Tên ứng dụng hoặc tên miền cấp hai, không phải URL | Tối đa 90 ngày | Phụ huynh và trẻ tương ứng |
| `duration_sec` | Tính thời lượng sử dụng | Tối đa 90 ngày | Phụ huynh và trẻ tương ứng |
| `policy_id` | Giải thích sự kiện theo luật áp dụng | Tối đa 90 ngày trong Event | Phụ huynh và trẻ tương ứng |

Chưa chốt thời hạn lưu và quyền xem cho dữ liệu tài khoản, thiết bị, policy, audit và yêu cầu của trẻ. Hồng Anh cần bổ sung từng trường của các bảng đó sau khi thống nhất schema; Huy cần đối chiếu cả bản cache và hàng đợi cục bộ. Nút xóa dữ liệu phải xóa ở server và Agent, kể cả trường hợp Agent đang offline theo quy trình purge/ACK.

Không thu URL đầy đủ, tiêu đề cửa sổ, phím gõ, nội dung tin nhắn/email/tài liệu hoặc ảnh màn hình. Không dùng dữ liệu thật của trẻ để thử nghiệm.
