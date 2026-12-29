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


---

## Cập nhật Final Integration QA: `test_t04_t05.py` (29/12/2026)

- **Workspace:** `C:\workspace\OGK-FINAL-QA-RUN\work` (đã xác minh khớp 203/203 tệp với `OGK-FINAL-DATASET210-source.zip` trước khi sửa test).
- **Trước xử lý (lần chạy timeout 90s):** 11 PASS, 3 FAIL, 2 test `test_t08_*` chưa chạy tới.
- **Sau xử lý (chỉ sửa `tests/integration/test_t04_t05.py`, 0 sửa mã sản phẩm):**
  - **15/16 PASS** (`25,440s`, không treo, không timeout; log: `logs/32-t04_t05-full-16.log`).
  - **1/16 FAIL** do **PRODUCT BUG (P2) thực tế mới phát hiện** tại `agent/ogk_agent/network/device_client.py:190` (`exc.close()` bị gọi **trước** `if exc.code != 401: raise`).
- **Regression liên quan (`logs/33-t04_t05-related-regressions.log`):**
  - `test_bug12_pending_requests`: **3/3 PASS** (`2,953s`).
  - `test_t07_ws_client`: **9/9 PASS** (`12,795s`).
  - `test_t07_emergency_commands`: **3/3 PASS** (`8,793s`).
- **Lưu ý WTS boundary:** Trong `test_t07_agent_lifecycle_with_dns_apps_signed_ws_and_tray`, transport in-memory không có phiên WTS thật nên test mock `is_session_locked=True` và `verified_session=7` (giống `test_t07_emergency_commands.py`). Kết quả này là **Lab/Mock PASS**, không đồng nghĩa Live OS desktop lock PASS.

### Lỗi sản phẩm P2 mới phát hiện (CHƯA sửa — chờ phê duyệt)
- **Vị trí:** `agent/ogk_agent/network/device_client.py:189-192`.
- **Nguyên nhân:** Hàm `DeviceClient.request()` gọi `exc.close()` trước khi kiểm tra `if exc.code != 401: raise`, làm đóng stream body của `HTTPError` trên mọi lỗi khác 401 (bao gồm HTTP `409 Conflict` của BUG-12).
- **Ảnh hưởng:**
  1. `console.forward_time_request()` (`console.py:963`) đọc `exc.read(8192)` nhận dữ liệu rỗng/`ValueError` và nuốt lỗi → luôn trả mã chung `time_request_not_confirmed` thay vì `pending_time_request_exists` (không ảnh hưởng ràng buộc chặn trùng ở Server, chỉ ảnh hưởng thông báo lỗi chi tiết phía Tray).
  2. `console.forward_tray_data()` (`console.py:1076`) cũng mất chuỗi `detail` trả về từ Server trên mọi lỗi HTTP khác 401.
- **Đề xuất sửa (chưa áp dụng):** Chuyển `exc.close()` xuống sau `if exc.code != 401: raise`.


### Cập nhật sau khi phê duyệt sửa P2 (29/12/2026)
- **Bản sửa:** Chuyển `exc.close()` xuống sau `if exc.code != 401: raise` tại `agent/ogk_agent/network/device_client.py:189-192` (backup tại `backup-pre-p2fix/device_client.py`, diff tại `logs/34-p2-device_client-diff.log`).
- **Rà soát caller (7/7):** Tất cả caller sản phẩm của `DeviceClient.request()` (`command_processor.py:40`, `event_sync.py:115`, `console.py:459`, `console.py:485`, `console.py:966`, `console.py:1081`, `console.py:1437`) đều đóng stream `HTTPError`. Không phát sinh rò rỉ stream.
- **Kết quả kiểm thử sau sửa:**
  - `tests.integration.test_t04_t05`: **16/16 PASS** (`23,134s`, `logs/35-p2-t04_t05-full-16.log`) — trước đó 11 PASS / 3 FAIL / 2 chưa chạy tới.
  - `tests.server.test_bug12_pending_requests`: **3/3 PASS** (`2,534s`, `logs/36-p2-bug12.log`).
  - `tests.integration.test_t07_ws_client`: **9/9 PASS** (`10,875s`, `logs/37-p2-t07_ws.log`).
  - `tests.integration.test_t07_emergency_commands`: **3/3 PASS** (`6,192s`, `logs/38-p2-t07_emergency.log`).
  - Test liên quan `DeviceClient`/auth/refresh/Tray (`logs/39-p2-deviceclient-auth-related.log`): `test_ws_client` (**17/17**), `test_policy_expiry` (**8/8**), `test_rc1_apps_and_tray` (**6/6**), `test_rc2_tray_dns` (**4/4**), `test_service_storage` (**7 PASS, 1 SKIP elevated ACL**), `test_tray_ui_polish` (**6/6**), `test_rc2` (**2/2**), và 3/3 kiểm tra đóng stream (`401` refresh, `409` `forward_time_request`, `400` `forward_tray_data`).
- **Trạng thái đóng gói (29/12/2026):** **Đã phê duyệt đóng gói lại và cập nhật bản bàn giao `FINAL VERSION - DATASET210`**. Bộ cài `Final_version_update.zip` đã được rebuild (`e58f59a71ce4f9de2c5d896c5419e785cdc96876aefc3ec344fd73b27b549987`); mã băm đầy đủ xem `SHA256SUMS.txt` và `FINAL_QA_REPORT.md`. Bản sửa P2 đã **PASS regression tự động**; các minh chứng Live VM demo trước đó thuộc bản **trước sửa P2**.
