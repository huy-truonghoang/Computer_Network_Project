# T04 — Kết quả đo Service và IPC trên Windows

Ngày đo: 28/11/2026. Đây là kết quả của máy Windows hiện tại, tải nhẹ; không phải stress test hoặc cam kết cho mọi máy.

## Phạm vi và phương pháp

- IPC: 5 request làm nóng, 100 request `get_status` tuần tự; mỗi request mở một kết nối rồi đóng. Đo toàn bộ vòng connect/send/receive bằng `perf_counter` ở client.
- Service: helper chạy Administrator, đo 3 lượt Start/Stop thật qua SCM. Thời gian Start đo đến trạng thái Running, không phải thời điểm mọi thành phần đã sẵn sàng.
- CPU/RAM: quan sát process Service trong 3 giây mỗi lượt. CPU tính theo một logical core, không phải toàn bộ CPU máy.
- Recovery: dùng lần crash người học đã thực hiện, không gây crash thêm. Đối chiếu System Event 7031 với timestamp Pipe ready / request đầu tiên trong `agent.log`.
- Không đổi cấu hình Recovery, không xóa DB, không bật khóa desktop. Service được dừng sau benchmark.

## Kết quả

| Hạng mục | Kết quả |
| --- | --- |
| IPC thành công | 100/100, không timeout hoặc lỗi |
| IPC p50 | 0,304 ms |
| IPC p95 | 0,457 ms |
| IPC p99 | 0,828 ms |
| IPC lớn nhất | 0,997 ms |
| Báo cáo Tray còn mới trong các mẫu | 100/100 |
| Start tới Running, 3 lượt | 235,32 / 214,37 / 221,98 ms |
| Stop tới Stopped, 3 lượt | 13,62 / 257,57 / 254,73 ms |
| Working set Service | 29,65–29,66 MiB |
| CPU quan sát | 0,51–0,52% của một core |
| PID trước / sau crash quan sát | 27592 → 6520 |
| Recovery tới Pipe ready | 60,263 giây |
| Recovery tới request đầu tiên | 61,962 giây |
| Toàn bộ kiểm thử tự động, bật native, sau bổ sung cache | 36/36 đạt |
| Policy → Counter → IPC yêu cầu chặn ngoài lịch, client nhịp 2 giây | 2,015 giây; không gọi khóa desktop |

Các số CPU/RAM chỉ là mẫu ngắn, chưa đánh giá rò rỉ bộ nhớ hoặc tải dài hạn. Không có ngưỡng hiệu năng Start/Stop riêng trong yêu cầu, nên kết quả PASS của phần này là chuyển trạng thái đúng qua cả 3 lượt.

## Đánh giá

Đạt cho luồng SCM Start/Stop, Recovery trong lần crash đã quan sát, IPC trên máy đo và nhận trạng thái Tray. Các kiểm thử tự động bao gồm quy tắc thời gian, quyền SID/session, xử lý lỗi và mặc định không khóa desktop.

Lượt native kiểm tra ngoài lịch dùng Agent với Pipe Windows thật, DB tạm và client mô phỏng Tray; đo từ lúc xếp Policy vào hàng chờ tới phản hồi có `lock_requested=true`. Mốc 2,015 giây không bao gồm mạng, Dashboard, GUI Tray hoặc khóa desktop. Cache đã được kiểm tra nâng cấp DB cũ, giữ quota qua restart, áp dụng Policy mới và xử lý cache/lỗi ghi; các số đo SCM/CPU/IPC phía trên được lấy trước lần bổ sung cache này và chưa đo lại hiệu năng sau thay đổi.

Chưa kết luận đạt toàn bộ T04: khóa desktop vật lý / ngoài lịch ≤5 giây chưa được nghiệm thu trong chế độ Service; API thật của nhóm chưa có, URL hiện null; chữ ký Policy chưa triển khai. Chưa có benchmark nhiều client hoặc stress dài hạn.

## Chạy lại

`scripts/benchmark_t04_service.ps1` yêu cầu Administrator, Tray đang chạy ở chế độ mô phỏng, Service đã cài và Agent console đã dừng. Script chỉ điều khiển OpenGuardKidsAgent, thử 3 lượt và để Service Stopped ở cuối. Kết quả máy cục bộ lưu trong `data/local/benchmark_service_latest.json` và không đưa vào Git.
