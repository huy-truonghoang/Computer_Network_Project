# Hợp đồng giữa các thành phần

Đặt tại đây mẫu JSON ngắn, quy tắc lỗi và cách thử cho Policy/API, Event và phong bì đồng bộ, IPC Service–Tray, command/request, report/purge. Chỉ tạo tệp khi nhóm chốt schema; không coi tên thư mục là schema đã hoàn thành.

- Cuối tuần 1: Policy/API, IPC, Event/expiry.
- Đầu tuần 3: command/request.
- Đầu tuần 4: report/purge.

Event giữ đúng 7 trường theo đề. Khóa chống trùng của lô đồng bộ, lý do chặn và phản hồi yêu cầu nằm trong payload riêng.

## T10 M3 — local Event Queue (đã chốt 08/12/2026)

- Event giữ nguyên `ts`, `device_id`, `child_id`, `type`, `subject`, `duration_sec`, `policy_id` theo `EventCreate`. `ts` là ISO-8601 có múi giờ (Agent ghi UTC); duration là số nguyên giây không âm. UUID `event_id` nằm trong metadata queue, không thêm vào Event.
- Queue dùng chung SQLite của CounterStore, theo scope Server/device/child đã enrollment; đọc không tiêu thụ dữ liệu. M3 chưa định nghĩa hay triển khai gửi batch, ACK, retry mạng hoặc purge của T11.
- Agent thu `app_start`, `app_stop`, `domain_query`, `blocked_domain`, `blocked_app`, `quota_warning`, `locked`, `override_granted`. Server T08 ghi `unlock_request` trong transaction tạo yêu cầu `extra_time`, với `subject="quota_daily"` và `duration_sec=0`. Lời nhắn và số phút xin giữ trong ChildRequest. Hai endpoint ingest Event từ Agent từ chối loại event này với HTTP 422.
- `subject` cho app là tên exe. Chỉ DNS rule/dataset có domain phù hợp mới sinh DNS Event; lưu domain đăng ký từ snapshot PSL ICANN offline, không lưu subdomain khớp luật, hostname truy vấn riêng, URL, đường dẫn exe, command line, IP client, tài khoản hoặc token. Quyết định DNS block/allow giữ nguyên.
- T07 dùng lần quét đầu làm baseline khi khởi động. Tối đa 60 `app_start` mỗi cửa sổ 60 giây với dấu bền vững. `app_stop` theo phiên đã lấy mẫu trong cùng vòng đời Agent, `duration_sec` là thời lượng quan sát. Không suy diễn start/stop qua khoảng Agent ngừng chạy hoặc khi không đọc được tiến trình.
- Tray gửi `submit_time_request` qua Secure Pipe khi Agent đã enrollment. Agent giữ token, chuyển tiếp `POST /devices/requests` với header `Idempotency-Key` UUID của lần gửi. Cùng key/payload trả lại ChildRequest cũ, key đổi payload trả 409. Server giới hạn 10 yêu cầu xin giờ mới/60 giây mỗi thiết bị. Client T08 cũ vẫn gửi được khi thiếu header nhưng cần gửi key để chống trùng khi retry.
- `blocked_app` ghi quyết định áp luật trước thao tác terminate; kết quả hệ điều hành vẫn ở IPC. `locked` ghi chuyển trạng thái khóa được Windows/Tray quan sát, không coi yêu cầu khóa mô phỏng là đã khóa máy. `override_granted` ghi lệnh khẩn đã được xác minh và commit; `add_time` ghi số giây được cấp trong `duration_sec`.
- Chống trùng bền vững: lệnh khẩn cùng transaction với command result/effect; app theo process identity/rule/Policy version; cảnh báo theo ngày/ngưỡng; khóa theo chuyển trạng thái. Metadata nhận diện process được băm, không ghi PID/thời điểm tạo dưới dạng rõ.
- Giới hạn triển khai M3: cùng domain luật/mã và quyết định DNS tối đa một mẫu mỗi 60 giây; toàn bộ tối đa 60 quyết định trong một cửa sổ cố định 60 giây (mẫu block tạo 2 Event). Bộ giới hạn lưu SQLite, không reset khi restart; lùi đồng hồ không được vượt giới hạn. Query bị giảm mẫu vẫn được kiểm tra block/allow bình thường.

## T10 M4 - Batch Sync & ACK (T11)

- POST /events/batch dùng Bearer của thiết bị. Agent gửi purge_epoch và events FIFO, với client_event_id là UUID ổn định của từng event. Bảy trường event nghiệp vụ giữ nguyên. Batch Agent tối đa 100 mục.
- Server dùng một route T11. HTTP 201 trả received, inserted, skipped, acked_ids, event_ids và purge_epoch sau commit. Agent kiểm số lượng, đúng tập UUID và epoch trước khi ghi synced_at. Batch key SHA-256 nội bộ vẫn dùng cho việc ghi ACK vào queue.
- Receipt và Event ghi cùng transaction. UUID lặp chỉ được ACK khi hash và epoch khớp. Receipt sống sau retention/purge, tránh ghi trùng.
- Agent giữ pending và retry với backoff có jitter khi mất mạng hoặc ACK sai. Retry-After có thể kéo dài thời gian chờ.

## T10 M5 — Retention cục bộ

- Agent dọn payload Event đã nhận ACK hợp lệ (`synced_at` khác NULL) và có `event.ts` nhỏ hơn mốc UTC hiện tại trừ 90 ngày. Event đúng mốc và event pending được giữ.
- Chạy lúc Agent khởi động và mỗi 24 giờ kể cả offline. Phạm vi là SQLite của enrollment hiện tại. Mỗi transaction ghi tối đa 500 biên nhận và xóa payload tương ứng. Biên nhận giữ UUID, device/child và SHA-256 của payload để xử lý enqueue hoặc ACK lặp sau purge. Các dấu idempotency M3/M4, pairing, Policy Cache và quota tiếp tục được giữ.

## T10 M5 / T11 - Xóa dữ liệu hoạt động từ Server

- Phụ huynh gửi `DELETE /children/{child_id}/data` bằng session, `X-CSRF-Token` và `Idempotency-Key` (UUID chuẩn). Lần đầu tăng `purge_epoch` của hồ sơ từ 0 và xóa các Event của trẻ trong cùng transaction. Retry cùng key trả cùng epoch. HTTP 202 trả `{child_id, purge_epoch, pending_device_ids, status}`. `GET /children/{child_id}/purges/{purge_epoch}` cho biết các thiết bị còn chờ với trạng thái `pending` hoặc `complete`. Trang thực hiện là `/children/{child_id}/purges/ui` trên Server API.
- T07 giao `purge_events` qua WebSocket hoặc Heartbeat, payload ký HMAC là `{child_id, purge_epoch}`. Scope là thiết bị và hồ sơ đã ghép. Lệnh cũ hoặc lặp lại nhận ACK mà không lùi epoch. Sau khi lệnh hết hạn/hết lượt, yêu cầu còn chờ được giao với command ID mới và cùng epoch. Server chỉ cập nhật mốc ACK theo lệnh đã giao và khóa ghép tương ứng.
- Agent xóa payload Event đã ACK và pending của epoch cũ, gồm event thu khi offline trước thời điểm áp dụng. Xóa, cập nhật epoch và lưu kết quả lệnh cùng transaction SQLite. Event mới lấy epoch khi thu. Pairing, Policy Cache, quota, ChildRequest và metadata chống trùng được giữ.
- Trước khi gửi batch, Agent gửi Heartbeat có `purge_child_id` và `purge_epoch` cục bộ. Server trả `purge_child_id`, `purge_epoch` và `purge_acked_epoch`. Agent xử lý lệnh đang chờ rồi chỉ gửi batch khi epoch cục bộ, epoch Server và epoch đã ACK trùng nhau. Thêm `purge_epoch` ở envelope batch và ACK, giữ nguyên 7 trường Event và cách tính batch key.
- `POST /events` nhận epoch qua header `X-Event-Epoch`. Epoch thiếu có giá trị 0 ở cả hai API ingest. Trong transaction ghi, Server trả `409` với `detail.code = "purge_required"` và `detail.purge_epoch` nếu epoch hoặc mốc ACK chưa khớp. Batch cũ có ACK đến muộn chỉ được xử lý trong epoch của batch đó.

- Phạm vi đã duyệt tạm thời là xóa Event hoạt động. Giữ ChildRequest, cần thống nhất với Hồng Anh trước khi đổi phạm vi.
