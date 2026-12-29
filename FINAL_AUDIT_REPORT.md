# OpenGuard Kids — Nghiệm thu sau sửa lỗi

**20/12/2026 · NOT READY · main 8c15ca1 + thay đổi local**

**Cập nhật kiểm chứng ZIP** · [Hướng dẫn chạy ngoài sandbox, 13 luồng và staging](docs/setup/REAL_WORLD_VALIDATION.md) · [Log IPC đã ẩn đường dẫn](docs/evidence/ipc-appcontainer.txt)

Server và Agent đã giao tiếp qua TLS và WSS. Bản ZIP dùng được cho kiểm tra lab. Chưa xác nhận cài sạch, biểu tượng Tray, IPC bảo mật và thao tác người dùng trên máy thật. Không dùng bản này trên máy trẻ trước khi nghiệm thu VM.

| Chỉ số | Audit 19/12 | Sau sửa 20/12 |
|---|---:|---:|
| Test duy nhất | 179 | 179 |
| PASS | 172 | 175 |
| FAIL hoặc ERROR | 6 | 3 |
| SKIP | 1 | 1 |
| Luồng đạt REAL-WORLD PASS | Chưa chấm đủ 13 | 0/13 |

[Log đã lọc](docs/evidence/final-validation.txt) · [Cài đặt](README.md) · [Vòng đời và giao thức](docs/architecture/lifecycle.md) · [Quyền riêng tư](PRIVACY.md)

Đối chiếu đề giảng viên và 50 dòng sheet 2 của kế hoạch 7 tuần. Dùng source hiện tại gồm 12 file đã stage và 4 file untracked trước audit. Không pull, reset, commit, push hay thay đổi staging. **Index cũ vẫn có marker trong template.** Working tree đã xử lý, git diff HEAD --check sạch. Không commit riêng staging cũ. ZIP trong dist được Git bỏ qua. Cần chuyển ZIP và các tệp mới cùng source khi bàn giao.

## A. Ma trận 50 tiêu chí

UNIT TEST PASS chỉ xác nhận logic riêng. INTEGRATION PASS xác nhận kết nối hoặc dữ liệu qua các thành phần trong phạm vi nêu ở dòng đó. PARTIAL còn một phần chưa đo được. NOT VERIFIED chưa có kết quả phù hợp. REAL-WORLD PASS yêu cầu thao tác bắt đầu từ giao diện đến hiệu ứng thật trên VM sạch.

| Nhóm | INTEGRATION PASS | PARTIAL | NOT VERIFIED |
|---|---:|---:|---:|
| Bắt buộc (46) | 15 | 27 | 4 |
| Nên có, thưởng và điểm cộng (3) | 1 | 2 | 0 |
| Phụ lục DoH (1) | 0 | 1 | 0 |
| Tổng | 16 | 30 | 4 |

Tỷ lệ đã có bằng chứng đủ ở mức tích hợp là 15/46 = 32,61% bắt buộc và 1/3 = 33,33% bổ sung tính điểm. Không quy đổi thành điểm môn học. Audit trước dùng PASS chung, lần này tách cấp độ nên so sánh trực tiếp số test ở đầu báo cáo.

| Mã yêu cầu | Mức độ | Implementation/File | Phương pháp kiểm thử | Expected | Actual | Trạng thái | Evidence |
|---|---|---|---|---|---|---|---|
| F1.01 | BẮT BUỘC | agent/ogk_agent/time_tracking/counter.py<br>agent/ogk_agent/service/console.py | Dùng quota 3 phút  | Hạn mức ngày; cấu hình riêng ngày thường/cuối tuần | Policy 180 s qua TLS. Audit trước vào grace 180,577 s. Chưa khóa OS | PARTIAL | L,T |
| F1.02 | BẮT BUỘC | agent/ogk_agent/time_tracking/schedule.py | Lịch 336 ô  | Lịch 7×48 (độ phân giải 30 phút), ngoài lịch khóa trong ≤5s | Cập nhật 7×48. Audit trước ra lệnh 1,023 s, chưa đo desktop | PARTIAL | L,T |
| F1.03 | BẮT BUỘC | agent/ogk_agent/time_tracking/idle.py<br>agent/ogk_agent/time_tracking/session.py | Đối chiếu 3.600 giây  | Chỉ đếm sử dụng thực; dừng đếm khi khóa hoặc không hoạt động >5 phút | Chưa có phiên thật và đồng hồ độc lập | NOT VERIFIED | T |
| F1.04 | BẮT BUỘC | agent/ogk_agent/time_tracking/warnings.py | Cắt ngưỡng 10/5/1  | Cảnh báo trước 10, 5 và 1 phút | Logic đạt, chưa thấy thông báo Tray | PARTIAL | U |
| F1.05 | BẮT BUỘC | agent/ogk_agent/time_tracking/grace.py | Đo mốc grace  | Ân hạn 60 giây cho trẻ lưu công việc | Audit trước chênh 60,692 s, chưa đo khóa Windows | PARTIAL | T |
| F1.06 | BẮT BUỘC | agent/ogk_agent/policy/expiry.py | Rollback, restart  | Chống lùi đồng hồ hệ thống để kéo dài quota | Logic watermark đạt, chưa thử lùi giờ OS 3 giờ | PARTIAL | U |
| F1.07 | NÊN CÓ | agent/ogk_agent/time_tracking/app_budget.py | Đổi foreground và quota  | Ngân sách thời gian độc lập theo nhóm ứng dụng | Test hai nhóm, tiến trình thật và restart đạt, chưa chạy liên tục 45 phút | PARTIAL | U |
| F1.08 | CÓ THÌ TỐT | agent/ogk_agent/service/emergency_commands.py<br>server/ogk_server/main.py | Hai lần duyệt cùng reward  | Phụ huynh giao nhiệm vụ, duyệt và thưởng thêm thời gian | Tổng từ 900 lên 1.200 giây đúng một lần. Chưa thao tác Tray | PARTIAL | L |
| F2.01 | BẮT BUỘC | agent/ogk_agent/app_control/controller.py<br>contracts/app_rules.py | Tên và đổi tên binary lab  | Danh sách ứng dụng cho phép/chặn dựa trên tên và SHA-256 tệp thực thi | Tiến trình thật được nhận diện theo tên và hash | INTEGRATION PASS | U |
| F2.02 | BẮT BUỘC | agent/ogk_agent/app_control/controller.py<br>agent/ogk_agent/tray/tray_ui_custom.py | Block tiến trình và trạng thái  | Khi chặn app: kết thúc tiến trình và hiển thị lý do cho trẻ | Đã kết thúc process lab, chưa quan sát cửa sổ giải thích | PARTIAL | U,W |
| F2.03 | BẮT BUỘC | agent/ogk_agent/dns/transport.py<br>agent/ogk_agent/dns/runtime.py | Chạy runtime ZIP trên 127.0.0.1:53  | Local DNS proxy tại 127.0.0.1:53 | UDP và TCP đúng REFUSED và CNAME, chưa sửa adapter | INTEGRATION PASS | W |
| F2.04 | BẮT BUỘC | agent/ogk_agent/dns/domain_rules.py | Biên domain  | Chặn đúng domain và mọi subdomain không chặn nhầm suffix gần giống | Tên con bị chặn, suffix gần giống được qua, cả UDP/TCP | INTEGRATION PASS | D |
| F2.05 | BẮT BUỘC | data/classification/domains_classification.json | Nạp JSON và kiểm nhóm  | ≥200 mục thuộc đúng 6 nhóm: giáo dục, giải trí, mạng xã hội, trò chơi, không phù hợp lứa tuổi, chưa phân loại. Có chính sách mặc định cho trẻ 6–11 tuổi. | 210 khóa duy nhất, 6 nhóm, DoH thành technical_type, mặc định 6–11 | INTEGRATION PASS | D |
| F2.06 | BẮT BUỘC | agent/ogk_agent/dns/safesearch.py | Truy vấn CNAME  | SafeSearch bằng DNS override theo tài liệu nhà cung cấp | Cả hai transport ra forcesafesearch.google.com. Thiếu kiểm tra browser | PARTIAL | W |
| F2.07 | BẮT BUỘC | agent/ogk_agent/dns/domain_rules.py | Blacklist chồng NT6  | NT6: whitelist vĩnh viễn cổng trường học, web hỗ trợ 111 và dịch vụ cứu hộ khẩn cấp; khóa máy không can thiệp khả năng gọi khẩn cấp của OS. | Trường, 111, 114 và 115 được ưu tiên trong runtime. Thiếu kiểm chứng OS | PARTIAL | L |
| F2.08 | BẮT BUỘC | scripts/t13_lab.py<br>data/test_domains/test_domains_w2.json | Manifest riêng  | Chặn ≥95% trong bộ 50 domain an toàn, 0 false positive trong 20 edu | 50/50 block và 0/20 FP, DNS đối chứng cô lập. Xem mẫu số C | PARTIAL | D |
| F2.09 | PHỤ LỤC KIỂM THỬ | agent/ogk_agent/dns/runtime.py | 5 endpoint  | Kiểm thử 5 endpoint DoH và công bố giới hạn/biện pháp xử lý | 5/5 tên miền bị từ chối trên cổng 53. Không chứng minh chặn phiên DoH qua IP | PARTIAL | W |
| F3.01 | BẮT BUỘC | server/ogk_server/schemas.py<br>server/ogk_server/models.py | Kiểm schema, gửi lô và retry  | Chỉ 7 field: ts, device_id, child_id, type, subject, duration_sec, policy_id. type: app_start, app_stop, domain_query, blocked_app, blocked_domain, quota_warning, locked, unlock_request, override_granted. subject = tên app/domain cấp hai. | 7 trường, 9 loại, event_ids ở envelope. Tương thích ID cũ ở transport | INTEGRATION PASS | X,L |
| F3.02 | BẮT BUỘC | server/ogk_server/main.py<br>server/ogk_server/schemas.py | URL, subdomain và DB  | Chỉ lưu metadata: tên app/domain cấp hai, thời lượng/timestamp; không URL đầy đủ/keystroke | Single và batch từ chối 422. PSL rút gọn đúng. Chưa quan sát toàn bộ lưu lượng | PARTIAL | X,L |
| F3.03 | BẮT BUỘC | server/ogk_server/services/report_service.py<br>server/ogk_server/templates/index.html | Reports JSON, render  | Báo cáo ngày/tuần, top10 app/domain, lần chặn, danh sách yêu cầu | Báo cáo có block và top, render qua test. Thiếu thao tác biểu đồ | PARTIAL | U,L |
| F3.04 | BẮT BUỘC | server/ogk_server/main.py<br>agent/ogk_agent/tray/w4_report_sync.py | So report và audit  | Trẻ xem cùng dữ liệu báo cáo phụ huynh và lịch sử thay đổi chính sách | Cả hai bộ JSON khớp sau sự kiện. Tray không đăng ký icon | PARTIAL | L,W |
| F3.05 | BẮT BUỘC | server/ogk_server/services/retention_service.py<br>server/ogk_server/main.py | Retention và migration  | Tự động xóa bản ghi hoạt động sau 90 ngày | Event 89/91 ngày, kiểm thêm queue offline 91 ngày, lịch hằng ngày | INTEGRATION PASS | U,X |
| F3.06 | BẮT BUỘC | server/ogk_server/api/activity_purge.py<br>agent/ogk_agent/storage/event_queue.py | Online, offline, lost ACK  | Nút xóa toàn bộ dữ liệu của trẻ, xóa cả server và cache Agent | Online hoàn tất, 0 block, nội dung yêu cầu rỗng. Offline ở test tích hợp | PARTIAL | L,U |
| F3.07 | BẮT BUỘC | PRIVACY.md | Đối chiếu PRIVACY và DB  | PRIVACY.md: field, mục đích, retention, người xem | Đã bổ sung bảng. TTL audit và receipt còn cần chốt | PARTIAL | S |
| F4.01 | BẮT BUỘC | server/ogk_server/models.py | Ghép nhiều máy  | Dữ liệu hỗ trợ 1 phụ huynh : nhiều trẻ : nhiều thiết bị | Nhiều máy qua regression, audit trước đã tạo 2 trẻ 2 máy | INTEGRATION PASS | U,T |
| F4.02 | BẮT BUỘC | server/ogk_server/main.py<br>server/ogk_server/schemas.py | Ghép TLS, TTL, revoke  | Enrollment mã 8 ký tự, hết hạn 10 phút, token gắn device_id | ZIP ghép thật. Audit trước TTL 599,994 s, mã quá hạn và tái dùng bị từ chối | INTEGRATION PASS | L,T,U |
| F4.03 | BẮT BUỘC | agent/ogk_agent/service/console.py<br>agent/ogk_agent/network/device_client.py | Heartbeat thật và cadence  | Agent heartbeat mỗi 60s, tải Policy khi lệch version | Tải được policy mới. Chưa đo timer Service Windows | PARTIAL | L,U |
| F4.04 | BẮT BUỘC | server/ogk_server/templates/index.html<br>agent/ogk_agent/policy/server_policy.py | Thời gian từ nút Lưu  | Policy Dashboard áp dụng lên thiết bị trong vòng 60 giây | 0,125 s khi gọi heartbeat ngay, không đo được từ Dashboard đến máy | NOT VERIFIED | L |
| F4.05 | BẮT BUỘC | agent/ogk_agent/network/ws_client.py<br>server/ogk_server/command_delivery.py | WebSocket thật  | Khẩn qua WebSocket: lock, unlock, cộng 15p trong <5 giây | +15 ghi SQLite sau 0,094 s. Lock/Unlock chỉ kiểm trạng thái Agent | PARTIAL | L,U |
| F4.06 | BẮT BUỘC | agent/ogk_agent/policy/server_policy.py<br>server/ogk_server/main.py | Xác thực policy, sửa payload  | Policy có version và HMAC/chữ ký; Agent từ chối dữ liệu sửa đổi | ZIP nhận bản ký đúng. Sai chữ ký, version, child và cache bị từ chối | INTEGRATION PASS | L,U |
| F4.07 | BẮT BUỘC | agent/ogk_agent/network/event_sync.py<br>agent/ogk_agent/storage/event_queue.py | Reconnect và trùng lô  | Offline: cache chính sách, tiếp tục đếm giờ, queue và sync batch/idempotency | Kiểm mất ACK, retry, restart. Chưa ngắt mạng VM thật | PARTIAL | U |
| F4.08 | BẮT BUỘC | agent/ogk_agent/policy/expiry.py<br>docs/evidence/T19.md | Expiry 7 ngày  | Chính sách hết hạn N ngày: nhóm chọn và giải thích fail-open/fail-closed | Fail-closed, kiểm biên, giữ ngoại lệ phục hồi và NT6 | INTEGRATION PASS | U,S |
| F4.09 | BẮT BUỘC | server/ogk_server/main.py<br>server/ogk_server/models.py | So audit sau cập nhật  | Audit thay đổi luật: ai, khi nào, địa chỉ IP, cũ/mới; trẻ xem được | JSON hai phía khớp, thêm IP cho reward. Thiếu UI và rà hết thao tác quản trị | PARTIAL | L,S |
| F5.01 | BẮT BUỘC | server/ogk_server/main.py<br>server/ogk_server/schemas.py | Mật khẩu, lockout và IP  | Mật khẩu Argon2id/scrypt, ≥10 ký tự, khóa 15 phút sau 5 lần sai, limit theo IP | Đã kiểm Argon2id, 422, khóa 899,94 s, 429 | INTEGRATION PASS | T,U |
| F5.02 | ĐIỂM CỘNG | server/ogk_server/services/totp_service.py<br>server/ogk_server/main.py | Quét QR và xác minh  | TOTP hai yếu tố kèm luồng thiết lập/QR và xác thực OTP | Giải mã QR cục bộ, confirm, thiếu OTP và replay 401, OTP mới login sau restart | INTEGRATION PASS | L |
| F5.03 | BẮT BUỘC | server/ogk_server/main.py | Cookie HTTPS, CSRF và logout  | Session cookie HttpOnly/Secure/SameSite=Lax, hạn 12h, logout server, CSRF writes | Kiểm các luồng session chính, chưa phủ toàn bộ browser | PARTIAL | L,U |
| F5.04 | BẮT BUỘC | agent/ogk_agent/network/tls.py<br>agent/ogk_agent/network/ws_client.py | TLS thật và pin  | TLS1.2+, cert pinning phía Agent, từ chối chứng chỉ sai | HTTPS, WSS pin đúng. Regression từ chối pin sai trước header | INTEGRATION PASS | L,U |
| F5.05 | BẮT BUỘC | server/ogk_server/main.py<br>agent/ogk_agent/network/device_client.py | Cấp token, refresh và revoke  | Access token 15p + refresh; ràng buộc device_id và revoke khi gỡ thiết bị | TTL 900 s, revoke chặn làm mới, WS dừng khi thu hồi | INTEGRATION PASS | T,U |
| F5.06 | BẮT BUỘC | server/ogk_server/services/crypto_service.py<br>server/ogk_server/models.py<br>agent/ogk_agent/service/storage_location.py | AES-GCM, sai khóa, DPAPI  | AES-GCM với khóa từ DPAPI/biến môi trường, không hardcode; băm device secret | Năm chuỗi nhạy cảm không hiện rõ, sai khóa bị từ chối, chưa thử các danh tính trên VM | PARTIAL | L,X |
| F5.07 | BẮT BUỘC | server/ogk_server/main.py<br>server/ogk_server/models.py | Ma trận quyền theo route  | RBAC: parent, child-view, admin; kiểm ownership chống IDOR ở query | Admin chỉ tổng hợp, parent 403 với admin và 404 với trẻ khác, child theo pairing. Chưa phủ mọi endpoint | PARTIAL | L,X |
| F5.08 | BẮT BUỘC | agent/ogk_agent/service/storage_location.py<br>scripts/AgentSetup.ps1 | ACL native  | Trẻ không có quyền Admin; folder ProgramData ACL SYSTEM/Admin ghi | Thiếu quyền nâng cao và phiên trẻ để đo | NOT VERIFIED | U |
| F5.09 | BẮT BUỘC | agent/ogk_agent/time_tracking/tray_readiness.py<br>agent/ogk_agent/service/windows_service.py | Thử mất icon  | Không có chế độ ẩn; Tray luôn hiện, mất biểu tượng thì Agent tự dừng | AppContainer chặn icon, Tray tự thoát. Agent mất readiness ở lab trước dừng sau 6,167 s | PARTIAL | T,W |
| F5.10 | BẮT BUỘC | agent/ogk_agent/storage/event_queue.py<br>server/ogk_server/templates/index.html | Rà soát và quan sát lab  | Không đọc chat/email/tài liệu, keylog, screenshot, gửi bên thứ ba hoặc chạy trên người khác không đồng ý | Bỏ Google Fonts, không thu màn hình, chưa giám sát đầy đủ egress | PARTIAL | S |
| S01 | BẮT BUỘC | server/ogk_server/main.py<br>server/ogk_server/models.py | Enrollment thật  | Enrollment fingerprint và ghi nhận đồng ý phụ huynh theo mô tả đề; mã 8 ký tự hạn 10 phút. | Ghép qua TLS bằng runtime ZIP, DPAPI và token dùng được. Audit trước đối chiếu consent | INTEGRATION PASS | L,T |
| S02 | BẮT BUỘC | agent/ogk_agent/network/device_client.py<br>server/ogk_server/main.py | Payload heartbeat và command  | Heartbeat 60s gửi trạng thái, quota đã dùng, policy_version; trả version mới nhất và danh sách lệnh chờ. | Nhận version, command, ACK. Thiếu chu kỳ Service | PARTIAL | L,U |
| S03 | BẮT BUỘC | server/ogk_server/templates/index.html | Trình duyệt 360 px  | Dashboard sử dụng được bằng trình duyệt điện thoại. | Không truy cập được từ trình duyệt, thiếu điện thoại thật | NOT VERIFIED | W |
| S04 | BẮT BUỘC | server/ogk_server/services/rate_limiter.py<br>server/ogk_server/main.py | Phân trang và rate limit  | Server có phân trang và giới hạn tần suất. | Test không mất hoặc trùng trang, vượt ngưỡng 429 | INTEGRATION PASS | U |
| S05 | BẮT BUỘC | agent/ogk_agent/tray/tray_ui_custom.py<br>server/ogk_server/main.py | Hai loại yêu cầu  | NT3/NT4: mọi yêu cầu có ghi nhận/phản hồi; chặn app và web phải cho trẻ biết lý do và ai đặt luật. | Trẻ đọc lại phản hồi qua API. Chưa thấy giải thích hai loại block trên Tray | PARTIAL | L,W |
| S06 | BẮT BUỘC | README.md<br>docs/evidence/T19.md | Đọc tài liệu triển khai  | Tài liệu nêu phạm vi sử dụng hợp pháp và sự đồng ý khi thử máy; mô tả vòng đời enrollment/heartbeat/offline/expiry. | README, PRIVACY, lifecycle đầy đủ luồng kỹ thuật, chưa nghiệm thu báo cáo môn học | PARTIAL | S |
| S07 | BẮT BUỘC | scripts/setup_agent.py<br>server/ogk_server/database.py | Manifest, runtime ZIP, Service  | Nền tảng theo đề: Python 3.11+, Windows10/11 x64, pywin32/psutil; FastAPI/Uvicorn, SQLite WAL/SQLAlchemy; Service SYSTEM, Tray quyền user. | 2.599 mục khớp, Check.cmd đạt. Thiếu SCM, ACL, cài và gỡ sạch | PARTIAL | Z,W |

### Phần bắt buộc ngoài cách chia dòng

- NT1 và F5.09 cần kiểm icon luôn có thật, thông báo khởi động, tự dừng khi mất Tray. Bản cuối đã thoát khi Windows từ chối đăng ký icon. Chưa xác nhận Service thật cùng dừng.
- NT2 đối chiếu F3.01–02, F3.07 và PRIVACY. NT3–NT5 đối chiếu S05, F3.03–04, F4.09. Các API đã nối, thiếu minh chứng trên hai giao diện. NT6 đối chiếu F2.07, chưa xác minh khả năng khẩn cấp của OS, không gọi tổng đài thật.
- SCM Recovery cần hai lần restart quan sát được. IPC cần kiểm SID, session, quyền user thường và từ chối sai danh tính. Phạm vi pháp lý, quyết định fail-closed 7 ngày, consent và luồng ghép đã ghi trong README và lifecycle. Tài liệu này không thay báo cáo môn học và vấn đáp cá nhân.

## B. Xử lý B01–B13 và lỗi mới

| ID | Mức | Trước và nguyên nhân | Thay đổi chính | Kết quả, phần còn lại |
|---|---|---|---|---|
| B01 | P0 | 2 khối conflict, Jinja thiếu endif, báo cáo chỉ hiện ô trống | server/ogk_server/templates/index.html ghép hai nhánh, đóng block, render report, CSS mobile | Test render cả hai nhánh đạt. /family có form và JS kiểm cú pháp được. Chưa có ảnh browser |
| B02 | P0 | URL được ghi thẳng vào Event | contracts/event_privacy.py, schemas.py, api/event_batch.py, event_queue.py, event_sync.py tách 7 trường, kiểm PSL và chặn URL | Hai API trả 422, retry và gửi lô đạt. Không sửa DB thật hoặc tự dọn dữ liệu lịch sử |
| B03 | P0 | 111 và cứu hộ chỉ có mô tả | dns/domain_rules.py, dashboard_app.py và dataset ưu tiên theo nhãn | Kiểm trên ZIP với blacklist chồng 111, trường, PCCC và 115. Danh sách hữu hạn |
| B04 | P1 | Thiếu cryptography và đường ghi mã hóa | requirements-server.txt, services/crypto_service.py, models.py, main.py, scripts/start_server.py | AES-GCM tên hồ sơ, tên máy, task, nội dung yêu cầu và TOTP. Băm fingerprint. Kiểm migration hai lần, sai khóa dừng. PyPI bị chặn, dùng cryptography 50.0.2 có sẵn ở runtime khác trong lab |
| B05 | P1 | Thiếu admin | main.py, models.py, scripts/set_role.py | Parent bị từ chối trang admin, không đọc policy gia đình khác. Admin chỉ thống kê, operator cục bộ ghi nhật ký và thu hồi phiên. Child-view dựa trên cặp máy và token, không đăng nhập như phụ huynh |
| B06 | P1 | Xóa chỉ Event, lộ ghi chú trong audit, không log lỗi dọn | main.py, services/retention_service.py, report_service.py, console.py, event_queue.py, PRIVACY.md | Purge mới có include_requests, giữ receipt và hồ sơ. Queue bản cài dọn cả pending 91 ngày. Retry legacy giữ yêu cầu. Dữ liệu giữ lại xem PRIVACY |
| B07 | P1 | 26 ca, 7 nhóm, đáp án sinh từ luật | data/classification, data/test_domains, scripts/t13_lab.py | 60 ca và manifest 50 chặn tách riêng. Sáu nhóm, DoH là thuộc tính kỹ thuật |
| B08 | P1 | WinError 5 khi mở pipe | Đối chiếu ipc/client.py, security.py, server.py và token tiến trình | **Chưa đóng**. AppContainer=1, elevation=0. Không nới ACL. Cần tái hiện ngoài sandbox |
| B09 | P2 | Service truyền keyword rỗng ở đường không có key | service/windows_service.py chỉ truyền khi có key, đường installed vẫn giải DPAPI | Regression callback đạt, không đổi expected |
| B10 | P1 | README cũ, thiếu manifest Server | README.md, docs/evidence/T19.md, docs/architecture/lifecycle.md, requirements-server.txt, scripts/start_server.py | Launcher TLS chạy thành công. Chưa pip install sạch, chưa cài/gỡ Windows |
| B11 | P2 | Helper chưa nối login, UI báo 2FA sai | services/totp_service.py, main.py, schemas.py, models.py, index.html | QR cục bộ, OTP đúng, thiếu và dùng lại, login sau restart đạt. Chưa quét bằng điện thoại |
| B12 | P2 | verify_w3 import module cũ | scripts/verify_w3.py gọi luồng đang duy trì ở tests/ui | Chạy được. Luồng W3 chỉ dùng regression |
| B13 | P3 | Google Fonts bên ngoài | index.html bỏ liên kết ngoài | Đã loại liên kết, chưa thu trace lưu lượng browser |
| B14 | P1 | pystray.run_detached lỗi tạo cửa sổ làm thread setup chờ vô hạn | tray/tray_ui_custom.py dùng worker có xử lý ngoại lệ, hạn startup 8 s, mở cửa sổ khi chặn và hạn chế lặp | Trước phải dừng tiến trình thử. Bản cuối ghi closed True rồi tự thoát. Windows vẫn từ chối icon trong sandbox |
| B15 | P2 | Audit reward thiếu IP và giá trị trước | main.py bổ sung IP, cũ/mới, ghi trạng thái bật TOTP | Retry approval vẫn trả cùng command_id |

## C. Bằng chứng, định lượng và giới hạn

- **U** — bản sao riêng, Python 3.12.10, unittest và các hàm test độc lập không cần fixture. Không thay assertion hay sửa file tests. Lần cuối 72,761 s. 1 failure + 3 errors gồm 2 subtest của cùng một phương thức. Ba phương thức lỗi là test_repeated_roundtrip_and_wakeup, test_rejects_wrong_user_or_wrong_session_after_read và test_agent_secure_mode_counts_and_stops_with_idle_client. Một skip test_native_acl_creation_when_elevated. Ba lỗi trước đã hết gồm callback Service, family_budget_and_reward_roundtrip và dashboard_reports_follow_parent_session_to_t11.
- **L** — launcher3.log. Server Uvicorn TLS thật trên loopback, SQLite WAL mới, HTTPS và WSS, không dùng mock server. HTTP client thao tác API. CPython trong ZIP thực hiện enroll, đọc pairing qua DPAPI, kiểm policy và gửi batch. Các phép đo WSS tiếp dùng client và controller từ source, không qua SCM. Sau PUT, heartbeat chủ động và kiểm policy mất 0,125 s. Lệnh +15 đến SQLite mất 0,094 s. Hai lượt approve cùng nhiệm vụ 5 phút đưa tổng thưởng từ 900 lên 1.200 s. Hai loại yêu cầu có phản hồi. Báo cáo và audit khớp. Xóa online đến complete. Khởi động lại Server dùng cùng DB, đọc được hồ sơ cũ.
- **X** — extras.log. Sai khóa AES bị từ chối, DB mẫu migration 2 lần không mất tên, admin không xem trẻ khác, sự kiện pending 91 ngày bị dọn. Kiểm schema 7 trường và PSL. Payload URL giả qua hai API nhận 422. Không truy cập URL thử.
- **D** — dns.log. UDP và TCP cùng đạt 50/50 expected-block (ngưỡng 48/50), FP 0/20 giáo dục và 3/3 biên cùng SafeSearch. Đây là cùng mẫu qua hai giao thức. Bộ chính gồm 20 giáo dục, 10 giải trí, 8 xã hội, 7 trò chơi, 5 DoH cộng 10 mô phỏng. Kết quả khớp 50/50 công khai và 10/10 mô phỏng. Tỷ lệ chặn trên bộ chính là 23/23 gồm 8 + 5 + 10. Tập 50 chặn mở rộng có giao với tập chính. Không xác nhận tất cả miền đang hoạt động. Upstream cục bộ dùng để đo chính sách, không truy cập nội dung. Cần giảng viên xác nhận mẫu số.
- **Z** — SHA-256 OpenGuardKids-win-x64.zip = c9e412d88561a01fd559381e0e1ab4acfe1abff1fc5c82f497855ad9a2623ba3. CRC ZIP đạt, 2.599 mục SHA256SUMS khớp, file có đối ứng repo khớp byte. Đã giải nén riêng, chạy Check.cmd bằng runtime đóng gói, khởi tạo widget Tk và import Service. ZIP không chứa Server. Chưa xác minh quyền máy sạch và rollback sau uninstall.
- **W** — ui3.log. DNS runtime trong ZIP trả REFUSED 6/6 gồm 5 endpoint DoH và 1 subdomain qua từng giao thức ngay trên 127.0.0.1:53, CNAME đúng. Không đổi adapter. Không khẳng định chặn mọi phiên DoH. Tray thất bại tại ChangeWindowMessageFilterEx. Chrome/Edge headless bị lỗi khởi động, trình duyệt tích hợp timeout tới cổng sandbox. **Không có ảnh UI thật đủ điều kiện**. Không coi HTML render được là nghiệm thu browser.
- **T** — chỉ số từ audit trước, không phải lần đo lại trên ZIP. Bài 3 phút vào grace sau 180,577 s, lệnh khóa sau 241,269 s, khóa ngoài lịch ra lệnh sau 1,023 s. Đầu ra khóa OS đã cô lập. Xác nhận với giảng viên quy ước 180 s là bắt đầu ân hạn 60 s. Quota 3 phút không thể quan sát mốc 10 và 5 phút.
- **S** — kiểm tra tĩnh và tài liệu. Vẫn cần kiểm thử nhiều ngày, tải đồng thời, migration DB cũ khác cấu trúc và phạm vi xóa dữ liệu. Không tự xóa hồ sơ, enrollment, receipt, audit hay nhiệm vụ.

## D. Kịch bản chạy thật và phần cần lấy minh chứng

Cài theo README trên VM snapshot và một máy Server lab. Đảm bảo lịch cho phép thời điểm demo trước khi cài, tránh bị khóa ngoài giờ. Ghi giờ và chụp trước/sau, che mã ghép, QR, token, IP riêng và khóa. Tất cả dòng dưới đây còn thiếu bước cuối của luồng thực tế.

| # | Thao tác trực tiếp | Kết quả đã có | Cần kiểm chứng trên VM |
|---|---|---|---|
| 1 | Cài, đăng ký, tạo trẻ, ghép | INTEGRATION PASS qua API và ZIP | Service SYSTEM, Tray quyền thường, icon và thông báo thật |
| 2 | Đổi quota 3 phút và 7×48, bấm Lưu | INTEGRATION PASS chủ động tải | Thời điểm bấm → Agent và Tray ≤60 s. Đo ngoài lịch ≤5 s, idle 5 phút, locked, grace, benchmark 1 giờ ±30 s |
| 3 | Mở app vô hại của lab, chặn tên và hash, đổi tên rồi mở lại | INTEGRATION PASS tiến trình lab | Kết thúc process thực, popup nêu lý do và người đặt, event lên báo cáo |
| 4 | Chặn example.org và tên con, đối chứng miền trường | INTEGRATION PASS DNS socket | Kiểm adapter, nslookup và trình duyệt thật, kiểm SafeSearch. Ghi trạng thái Secure DNS |
| 5 | Dashboard bấm Khóa, Mở khóa, +15 | INTEGRATION PASS trạng thái và WSS | Đo từng nút đến hiệu ứng <5 s. Unlock gỡ hạn chế Agent, người dùng vẫn xác thực Windows |
| 6 | Tray xin giờ, báo nhầm, phụ huynh duyệt và từ chối | INTEGRATION PASS API | Quan sát phản hồi ở Tray, duyệt báo nhầm không tự sửa policy |
| 7 | Đặt Study không giới hạn, Game 45 phút, chuyển foreground và chạy nhiều process | UNIT TEST PASS logic và test tiến trình | Không tính đôi. Kiểm quota tổng, idle, locked và whitelist |
| 8 | Giao nhiệm vụ, Tray báo xong, duyệt lại | INTEGRATION PASS +300 s một lần | Chụp đồng hồ và ACK sau restart, Game không tăng |
| 9 | Dừng Server rồi ngắt mạng VM 10 phút, nối lại | INTEGRATION PASS retry và reconnect | Đếm offline không mất, đối chiếu số event trước/sau và không trùng |
| 10 | So báo cáo ngày, tuần, top 10, audit ở hai view | INTEGRATION PASS JSON | So cả hai màn hình với hoạt động thật, thử bằng điện thoại 360 px |
| 11 | Xóa trên hồ sơ lab online và khi offline, xem tiến độ | INTEGRATION PASS online, test offline | Chờ hết pending sau reconnect, kiểm queue và snapshot, giữ pairing và receipt |
| 12 | Restart Service và Server, thử mất Tray và Recovery có kiểm soát | INTEGRATION PASS Server | Kiểm SCM hai lần, log, timer không reset, Tray mất thì Agent dừng, kiểm lùi 3 giờ trong VM |
| 13 | Uninstall.cmd, kiểm DNS, task, SCM, thu hồi thiết bị | NOT VERIFIED | So cấu hình trước/sau, giữ backup nếu lỗi. Lặp trên Windows 10 và 11 x64 |

## E. Quyết định phát hành

**NOT READY.** Ưu tiên chạy native pipe và ACL ngoài AppContainer trước khi cài ZIP. Nếu vẫn bị từ chối, thu log SID/session, danh tính Service và ACL trong lab, không cấp Everyone. Sau đó thực hiện 13 luồng trên bản cài, kiểm tra DNS và gỡ. Chỉ nâng READY FOR DEMO khi các yêu cầu bắt buộc đạt bằng chứng thực tế.

## F. Kiểm tra tiếp nối trên runtime đóng gói · 20/12/2026

- Giải nén mới ZIP có hash mục Z, chạy scripts/check_lab_ipc.ps1 và scripts/diagnose_native_ipc.py. Đối chiếu từng byte client.py, server.py, security.py trong agent/ogk_agent/ipc với repo. Python 3.12.10, Windows build 26300, AppContainer 1, Elevated 0, Session 1 trùng Console 1.
- **FAIL trong sandbox**. Listener tạo được pipe. DACL của đối tượng thực có hai mục cho SID hiện tại với mask 0x12019b và 0x1f01ff do server và client cùng tài khoản. AccessCheck dùng bản sao token hiện hành xin 0x12019b bị từ chối, granted 0. Cả hai phép thử tên mặc định ngẫu nhiên và LOCAL đều thất bại tại CreateFile, WinError 5, trước SetNamedPipeHandleState và authorize. Không thay ACL hoặc tên pipe sản phẩm.
- Chạy lại đúng 3 phương thức test_secure_pipe_native.py trong 3,750 giây ở lượt ghi log. 0 đạt, 1 failure và 3 error do hai subtest sai SID/session và một roundtrip. Test sai SID/session chưa đến bước kiểm tra danh tính. Bài console có cô lập khóa desktop, không dùng làm minh chứng khóa thật. Số liệu 179 test trước giữ nguyên.
- **NOT VERIFIED ngoài AppContainer**. Đã xác định điểm từ chối quyền của token hiện tại. Chưa tách được ảnh hưởng AppContainer khỏi các giới hạn token khác hoặc lỗi implementation khi cài. Cần đối chứng cùng ZIP theo mục 2 hướng dẫn và kiểm tra SYSTEM → Tray chuẩn theo mục 3. Không cấp thêm quyền để đạt test.
- Không truy cập được CIM và SCM từ phiên này. Chưa có bằng chứng về VM đủ quyền, không kết luận máy thiếu VM. Chưa cài, chưa đổi DNS, ACL hệ thống, đồng hồ hoặc khóa máy. Cả 13 luồng ở mục D vẫn **NOT VERIFIED** ở mức thực tế, 0/13 REAL-WORLD PASS. Chưa có ảnh UI mới.
- **Staging bị chặn**. Không có entry unmerged nhưng git diff --cached --check còn marker tại dòng 6, 11, 14, 161, 164, 530 của server/ogk_server/templates/index.html. Working tree sạch marker. git add riêng file bị từ chối tạo .git/index.lock. Hai blob vẫn giữ nguyên như mục 5 hướng dẫn. Không commit hay push.
- Bổ sung công cụ kiểm tra, bằng chứng và hướng dẫn trong dist/OpenGuardKids-lab.zip, kèm nguyên bộ cài ở dist và nguồn tương ứng. Không sửa runtime, không build lại ZIP sản phẩm. Dùng báo cáo trong gói lab hoặc repo cho lần này.
