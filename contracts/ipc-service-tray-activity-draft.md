# IPC Agent–Tray: báo trạng thái phiên người dùng — DRAFT

Đây là đề xuất phục vụ T04, chưa phải contract đã được nhóm chốt. Giữ nguyên contract v1 đã AGREED.

## Request thử nghiệm

Giữ cách truyền một request / một response qua Named Pipe của v1. Tray có thể bổ sung `activity` khi gửi `get_status`:

```json
{
  "type": "get_status",
  "activity": {
    "idle_seconds": 12.5,
    "is_locked": false,
    "icon_ready": true
  }
}
```

- Tray đọc hai giá trị trong phiên người dùng đang chạy Tray. Không gửi nội dung thao tác.
- `idle_seconds` phải là số hữu hạn không âm, không nhận boolean; `is_locked` phải là boolean.
- `icon_ready` phải là boolean. Tray chỉ gửi báo cáo sau khi `pystray` đã đặt `icon.visible = True` thành công; khi thoát, xóa tín hiệu sẵn sàng và ngừng gửi.
- `icon_ready: false` vẫn là dữ liệu đúng kiểu, nhưng không đủ điều kiện để Counter sử dụng. Agent ở chế độ dùng Tray sẽ yêu cầu dừng khi đọc báo cáo này.
- Thông báo khởi động được thử gửi sau khi icon sẵn sàng; Windows chặn thông báo không làm vô hiệu icon đang hiển thị.
- Console tiếp tục nhận request v1; phần nhận và kiểm tra `activity` đã được triển khai trong prototype.
- Các trường trạng thái hiện có được giữ lại. Thời điểm nhận báo cáo do Agent tự ghi bằng đồng hồ monotonic.
- Prototype chờ báo cáo đầu tiên tối đa 6 giây. Báo cáo có tuổi không quá 6 giây được coi là còn mới; khi quá hạn, Counter yêu cầu dừng theo nhịp kiểm tra khoảng 1 giây. Thời gian thu dọn các luồng có thể dài hơn.

## Đề xuất trả yêu cầu khóa cho Tray

Trong `data` của response `get_status`, bổ sung boolean `lock_requested`. Giá trị chỉ là `true` khi Agent dùng báo cáo Tray, báo cáo trong request này được chấp nhận, icon sẵn sàng, báo cáo còn trong thời hạn, và trạng thái Counter là `blocked`.

- Tray chỉ xử lý yêu cầu từ response thành công; kiểm tra phiên của mình chưa khóa rồi gọi `LockWorkStation` trong chính phiên đó.
- Request v1 không có `activity` và chế độ console đọc trực tiếp không nhận yêu cầu khóa qua trường này.
- Với `--secure-pipe`, server áp DACL và kiểm tra SID + session từ token client sau khi đọc message, trước khi chấp nhận activity. Chưa xác minh đúng executable/hash của Tray; quyền theo tài khoản không phân biệt các process cùng SID.

## Điều kiện trước khi chạy Service thật

- Chốt đề xuất này với phần Tray và nghiệm thu DACL/SID/session trên Service thật. Code kiểm tra quyền đã được tích hợp và có kiểm thử Pipe native.
- Không áp dụng dữ liệu của một phiên để quản lý hoặc khóa phiên người dùng khác.
- Hoàn thiện xử lý báo cáo mất / quá hạn, xác nhận icon Tray hiển thị và chuyển yêu cầu khóa về đúng phiên tương tác.
- Không coi việc có thêm `activity` là đã hoàn thành bảo mật IPC hoặc hỗ trợ Session 0.
- Cờ sẵn sàng là xác nhận của chương trình Tray và trạng thái thư viện, không phải bằng chứng độc lập rằng Windows Shell đang thực sự vẽ icon. Explorer khởi động lại hoặc tiến trình giả mạo cần xử lý thêm cùng cơ chế xác thực IPC.
- Cơ chế bắt buộc báo cáo sẵn sàng áp dụng khi `use_tray_activity=True`; console mặc định vẫn là chế độ demo đọc trực tiếp.

## Trạng thái hỗ trợ chạy lab

Response `data` bổ sung `activity_source` (`tray` hoặc `local`) và `tray_report_ready` (báo cáo icon còn mới). Script smoke dùng hai trường này để tránh coi Service mới khởi động nhưng chưa có Tray là đã tích hợp thành công.

Hướng dẫn chạy/cài/gỡ và giới hạn triển khai: `docs/setup/T04-windows-service.md`. Cấu hình lab có SID tài khoản Tray ở `data/local/service_config.json` (Git bỏ qua), không suy ra tài khoản Tray từ SID SYSTEM của Service.

## Kiểm tra prototype

Ngày 27/11/2026: `python -m unittest discover -s tests/agent -p test_tray_readiness.py -v` đạt **12/12 tests** cho luồng icon sẵn sàng, lỗi khởi động, báo cáo quá hạn và yêu cầu khóa. Các bài thử mô phỏng UI, Pipe, lưu trữ và thao tác khóa; chưa nghiệm thu UI hoặc Service thật dưới SCM.

Cùng ngày, bật `OGK_RUN_NATIVE_TESTS=1` và chạy toàn bộ `test_*.py`: **27/27 tests đạt**, gồm 3 bài Pipe Windows native với DB tạm, SID/session và Stop; các bài còn lại kiểm tra quy tắc thời gian, cấu hình, callback Service và xử lý lỗi. Chưa cài hoặc chạy Service thật trong lượt kiểm tra này.
