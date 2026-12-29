# Báo cáo Nghiệm thu Cuối — OpenGuard Kids (FINAL VERSION)

**Ngày chốt bản:** 29/12/2026  
**Baseline mã nguồn:** `C:\workspace\OGK-FINAL-TIME-FIX\work`  
**Bộ cài Windows lịch sử (trước Dataset 210/P2):** `OpenGuardKids-FINAL-win-x64.zip` (từ `OpenGuardKids-FINAL-TIME-FIX-win-x64.zip`, giữ nguyên không rebuild, SHA-256 `a785ffe021e2622bf3f54a3f9c2644a0ec54bd828b67493ae4fe6aca8c7a7118`)

---

**Bản chính thức hiện hành:** Dataset 210 sau sửa P2, bộ cài `Final_version_update.zip` đã rebuild. Các mục 1–5 ghi nhận lịch sử nghiệm thu bản FINAL-TIME-FIX trước khi cập nhật dataset và P2; xem mục 6 và 7 cho kết quả hiện hành.

## 1. Tóm tắt quá trình hoàn thiện đến bản FINAL

Phiên bản **FINAL VERSION** kế thừa liên tục từ các mốc tích hợp và sửa lỗi thực chiến trên Windows VM:
- **FINAL-RC1 → RC4:** Hợp nhất UI mới, sửa lỗi Watchdog (`WAL`, nhả khóa khi `_terminate()`, chống đảo khóa trong `console.py`, đóng pipe treo ở `AgentPoller`, làm mới readiness icon sớm), tách tiến trình bảo mật/nền (`DefenderSessionHelper.exe`, `FileCoAuth.exe`), gom ứng dụng đổi tên theo SHA-256 (`Mines (Dò mìn)`), ghi nhận DNS ngoài dataset theo Public Suffix List, sửa báo cáo Tray, chống lặp cửa sổ và giữ phiên reload Dashboard.
- **FINAL-DEMO-HOTFIX & URGENT-DEMO-FIX / FINAL-APP-FIX:** Sửa duyệt báo chặn nhầm tự cập nhật policy + đồng bộ form Dashboard; hỗ trợ tối đa **5 tệp minh chứng** tách biệt theo `task_id`; sửa lỗi DNS proxy (chặn companion domains của dịch vụ như `googlevideo.com`/`ytimg.com`/`youtu.be` khi chặn `youtube.com`, chặn canary DDR `_dns.resolver.arpa`, giới hạn `TTL <= 10s`); sửa lỗi `HashCache.digest()` ném `OSError` làm gián đoạn rule tên tiến trình và hỗ trợ kiểm soát các app Windows inbox như `mspaint.exe`.
- **FINAL-TIME-FIX (phiên bản chốt):** Chuẩn hóa lưu trữ UTC naive từ SQLite thành UTC có offset (`Z` / `+00:00`) ở API và chuyển đổi đúng **một lần** sang múi giờ cấu hình (`contracts/display_time.py`, `Intl` trên Dashboard JS, `ZoneInfo` + `tzdata` trên Tray UI) để chấm dứt lỗi lệch 7 giờ, đã được **người dùng cập nhật và xác nhận chạy mượt trên môi trường demo thực tế**.

---

## 2. Phân loại cấp độ kiểm chứng sử dụng trong báo cáo

- **Unit Test:** Kiểm thử hàm/module đơn lẻ có kiểm soát.
- **Lab Integration:** Kiểm thử nhiều thành phần chạy cùng lúc trong lab (Uvicorn HTTPS/HTTP thật, SQLite thật, DPAPI/Policy HMAC thật, hoặc mock một số transport khi chạy trong môi trường hạn chế).
- **Real-Process / Real-Browser Lab:** Kiểm thử với tiến trình Windows thật (`mspaint.exe`, bản sao thực thi SHA-256), `DnsRuntime` UDP/TCP thật, hoặc trình duyệt thật trên máy phát triển.
- **Live VM Demo (User Verified):** Nghiệm thu trực tiếp trên Windows VM + Server thật trong phiên bản demo cuối của người dùng.
- **Pending / Fail:** Hạng mục có test cũ lỗi hoặc chưa được kiểm chứng tự động ở bản build cuối.

---

## 3. Kết quả tổng hợp theo nhóm chức năng

| Hạng mục | Unit Test & Regression (`FINAL-TIME-FIX`) | Tích hợp / Lab thực tế | Nghiệm thu thực tế VM (Demo) | Ghi chú trung thực |
|---|---|---|---|---|
| **Windows Service, Tray UI, Named Pipe & Watchdog** | **PASS** (`test_rc4_watchdog_and_rename`, `test_rc1_apps_and_tray` trong 49/49 `regression.log`; RC4 trước đó: `test_watchdog_p0_2712`, `test_tray_watchdog` 6/6, `test_secure_pipe_native` 3/3 `OGK_RUN_NATIVE_TESTS=1`) | **PARTIAL / FAIL trong sandbox:** `baseline-t07` & `integration.log` báo fail do môi trường chạy không có WTS Console session (`session=None`); `build.log` pass smoke check Tk/Service | **User Verified Smooth** (Service + Tray hoạt động ổn định trong bản demo `FINAL-TIME-FIX`) | Yêu cầu Tray chạy ở Console Standard User khi mở thật; xem [KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md). |
| **Quota, lịch sử dụng (7×48), cảnh báo & ân hạn** | **PASS** trong regression `FINAL-APP-FIX` / `FINAL-TIME-FIX` | **Lab Verified** qua các vòng test trước (quota warning 10/5/1, grace, schedule, anti-clock rollback `policy/expiry.py`) | **User Verified** (cùng chu trình sử dụng demo; không có bài benchmark 3.600s tự động ở lần chạy cuối) | Đếm giờ dừng khi idle > 5 phút hoặc khóa máy. |
| **App Control, SHA-256, chống đổi tên & gộp ứng dụng** | **PASS** (`test_app_control` 14/14, `test_final_app_fix` agent/server, `test_rc4_ux02_ux03`, `test_urgent_demo_fix` trong 49/49 `regression.log`) | **Real-Process Lab PASS** (test `test_real_windows_clones_block_both_then_allow_both_and_clear_ipc` với binary CPython thật đổi tên ở `regression.log`; `URGENT-DEMO-FIX` xác nhận `mspaint.exe` & `mines.exe`/`study puzzle.exe` thật) | **User Verified Smooth** | Một số app UWP đóng gói hạn chế đọc file sẽ fallback về đối chiếu theo `process_name` nếu không đọc được SHA-256. |
| **App Budget & App Discovery** | **PASS** (`test_detected_apps_friendly_names_and_background_split`, `test_rc4_ux02_ux03`, `test_budget_foreground...`) | **PASS** (API + UI Node check + tách nhóm `Tiến trình nền & kỹ thuật` + bảo vệ `PROTECTED_NAMES` như Defender/OS) | **User Verified Smooth** | Phát hiện ứng dụng theo tiến trình trẻ đang thực sự sử dụng, không quét toàn bộ ổ đĩa. |
| **DNS Filtering & SafeSearch** | **PASS** (`test_rc3_dns_tray_apps`, `test_urgent_demo_fix`: companion domains, `MAX_UPSTREAM_TTL=10`, `_dns.resolver.arpa` NXDOMAIN) | **Real UDP Lab PASS** tại `URGENT-DEMO-FIX` (3 chu trình block/unblock YouTube + SafeSearch Google/HCMC edu); chưa có log tái chạy riêng bộ `t13_lab` trên folder `FINAL-TIME-FIX` | **User Verified Smooth** (Edge trên VM) | Còn giới hạn do trình duyệt giữ connection QUIC/HTTP2 hoặc cache trước khi policy mới tới; xem [KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md). |
| **Yêu cầu thêm giờ & Báo chặn nhầm** | **PASS** (`test_bug12_pending_requests` 3/3, `test_demo_hotfix_unblock_and_evidence`, `test_final_timezone`) | **Live-Local HTTP + DPAPI PASS** (`live-local.log`, `live-local-chrome.log`: `extra_time` & `unblock_mistake` đúng timestamp UTC/VN) | **User Verified Smooth** | Duyệt báo chặn nhầm tự cập nhật blacklist/whitelist và đồng bộ form Dashboard; DoH endpoint giữ nguyên 409. |
| **Giao nhiệm vụ, minh chứng (≤ 5 tệp) & thưởng thời gian** | **PASS** (`test_demo_hotfix_unblock_and_evidence`, `test_final_timezone`: timestamp tạo/hoàn thành/duyệt & idempotent) | **PASS** ở `FINAL-DEMO-HOTFIX` (2 nhiệm vụ trùng tên tách riêng 5 tệp vs 1 tệp trên Tk & Browser + duyệt 1 lần); API & UI formatter PASS ở `FINAL-TIME-FIX` | **User Verified Smooth** | Tối đa 5 tệp/nhiệm vụ (JPG, PNG, PDF; mỗi tệp ≤ 5 MB). |
| **Remote Lock / Unlock / +15 phút** | **PASS** (`test_rc2`, `test_app_policy_api...`) | **Partial** (WebSocket server/client pass trong integration test; `test_t07` chưa khóa phiên thật vì sandbox `session=None`) | **User Verified Smooth** | Nút động `Khóa máy / Mở khóa` tại Tổng quan phân biệt khóa thủ công và khóa do hết quota. |
| **Offline enforcement & Reconnect** | **PASS** (`test_offline_then_batch_lost_ack_restart_and_local_retention`, `test_remote_purge_offline_restart...`) | **Live-Local Restart PASS** (`live-local-chrome.log`: dừng HTTP Server, DeviceClient báo offline, mở lại Server kết nối lại đúng pairing/dữ liệu) | **User Verified** (theo phản hồi chạy mượt bản demo cuối) | Policy cache ngoại tuyến có thời hạn xác nhận 7 ngày (fail-closed sau 7 ngày ngoại trừ NT6 & host Server). |
| **Báo cáo, Purge & Policy Audit** | **PASS** (`test_rc3_reports_and_apps`, `test_purge_erases_history_keeps_exact_policy_and_legacy_hash_manageable`, `test_final_timezone`) | **PASS** (Purge đồng bộ epoch sang Agent giữ nguyên policy & luật app) | **User Verified** | Báo cáo lưu tối đa 90 ngày; Purge giữ lại biên nhận kỹ thuật (`event_batch_receipts`) và dữ liệu hồ sơ/luật đang chạy. |
| **Timezone & Đồng bộ thời gian** | **PASS** (7/7 `time-tests.log` + Node JS test `ui-tests.log` trên 3 múi giờ `America/Los_Angeles`, `Asia/Ho_Chi_Minh`, `UTC`) | **Live-Local HTTP + Formatter PASS** (`2026-12-28T16:54:30.054083Z` → `23:54:30 28/12/2026`) | **User Verified Smooth** | CDP headless Edge/Chrome timeout trong lab tự động (`live-local.log`, `live-local-chrome.log`), không thay cho kiểm chứng người dùng trên VM. |

---

## 4. Tổng hợp số liệu log kiểm thử tại `C:\workspace\OGK-FINAL-TIME-FIX\`

1. **`time-tests.log`:** **7/7 PASS** (5,219s) — `test_bug12_pending_requests` (3) + `test_final_timezone` (4).
2. **`regression.log`:** **49/49 PASS** (14,946s) — gộp các bộ kiểm thử `final_app_fix`, `app_control`, `rc1`, `rc3`, `rc4`, `demo_hotfix`, `urgent_demo_fix`, và purge tích hợp.
3. **`ui-tests.log`:** **PASS** — thực thi trực tiếp `family.js` trong Node trên 3 múi giờ + `test_final_app_fix_ui.js`.
4. **`build.log`:** **PASS** — `scripts/build_agent.py` tạo `OpenGuardKids-win-x64.zip` (`a785ffe021e2622bf3f54a3f9c2644a0ec54bd828b67493ae4fe6aca8c7a7118`) và chạy `setup_agent.py check` đạt.
5. **`live-local.log` & `live-local-chrome.log`:** **PARTIAL** — Phần Uvicorn HTTP + DPAPI pairing + Agent formatter + stop/restart reconnect đạt; bước điều khiển Edge/Chrome qua CDP bị `TimeoutError` (`timed out in 10.0s` / wait timeout).
6. **`baseline-integration.log` & `candidate-integration-short.log`:** **2 FAIL cũ giống nhau giữa baseline và FINAL-TIME-FIX** ở `tests/integration/test_t04_t05.py`:
   - `test_enroll_refresh_initial_update_restart_and_offline`: assertion cũ chưa có khóa `manual_locked` / `bonus_sec` trong dict heartbeat.
   - `test_family_https_session_and_revocation`: assertion cũ chưa có khóa `'age': None` trong dict child.
7. **`baseline-t07.log` & `integration.log`:** Luồng kiểm thử T07 trong môi trường lab không có phiên WTS tương tác ghi nhận `Emergency lock awaiting WTS confirmation session=None` và kết thúc `FAIL`.

---

## 5. Xác nhận tuân thủ bàn giao cuối

- Không chỉnh sửa bất kỳ tệp mã nguồn nào trong `C:\workspace\OGK-FINAL-TIME-FIX\work` và không đụng vào repository Git gốc hoặc các bản backup trước.
- Bộ cài `OpenGuardKids-FINAL-win-x64.zip` trùng khớp SHA-256 tuyệt đối (`a785ffe021e2622bf3f54a3f9c2644a0ec54bd828b67493ae4fe6aca8c7a7118`) với bản đã cài nghiệm thu trên VM; toàn bộ 59 tệp thuộc `agent/`, `contracts/`, `data/`, `scripts/` trong bộ cài khớp từng byte với `OGK-FINAL-source.zip`.
- Không chứa `.git`, `.venv`, `__pycache__`, `dist/`, `ogk.db`, file `.pem`/`.key`/`.dpapi`/`.env` hoặc log dữ liệu máy demo.

---

## 6. Cập nhật Đóng gói Chính thức: Dataset 210 Approved & Bản sửa P2 (29/12/2026)

- **Thư mục bàn giao hiện hành:** `FINAL VERSION - DATASET210/` (giữ nguyên `FINAL VERSION/` gốc để rollback và bảo toàn bản đã quay video demo; bản `FINAL VERSION - DATASET210` trước sửa P2 được lưu riêng tại `C:\workspace\OGK-FINAL-QA-RUN\rollback-pre-p2fix\FINAL VERSION - DATASET210-pre-p2fix\`).
- **Gói bàn giao sau khi rebuild:**
  - Mã nguồn (`203` tệp): nằm trực tiếp trên nhánh `main` của `https://github.com/huy-truonghoang/Computer_Network_Project` (đối chiếu khớp **203/203** byte với gói lưu trữ `OGK-FINAL-DATASET210-source.zip` / `OGK-FINAL-source.zip`, SHA-256 `88552e842c5e043f8f4416e4383cdb8d70de282ea8253cb7ddaeb046381d4f5d`, 593.037 byte, CRC OK, 0 tệp cấm; không đưa ZIP nguồn trùng lặp lên GitHub).
  - [dist/Final_version_update.zip](dist/Final_version_update.zip): SHA-256 `e58f59a71ce4f9de2c5d896c5419e785cdc96876aefc3ec344fd73b27b549987` (21.403.667 byte, CRC OK, 3.241/3.241 `SHA256SUMS` nội bộ khớp, `setup_agent.py check` đạt).
- **Nội dung thay đổi duy nhất so với baseline `OGK-FINAL-source.zip`:**
  - **Dataset 210 Approved:** `data/classification/domains_classification.json` (`a6f05c354c676421198fd04fe67acfeb7a86c11e858bb570de353ea542a88f6b`), `data/test_domains/test_domains_w2.json` (`1c4651e635a918e277cd0ba59c9c7c617f88894c79644dcda5653edd4a638534`), 200/200 phản hồi DNS A (`RESOLVED`, 193 IPv4 công khai và 7 loopback/zero; không kiểm tra HTTP), `50/50` chặn và `20/20` edu (0 FP) ở cả UDP & TCP.
  - **Bản sửa lỗi sản phẩm P2 (1 dòng duy nhất trong `agent/`, `server/` & `contracts/` không đổi):** `agent/ogk_agent/network/device_client.py:189-192` — chuyển `exc.close()` xuống sau `if exc.code != 401: raise` (SHA-256 mới `40126bf5b44901439007691eb7c5ffa0fd059b7fd1de51bf3980ab3cf579d0b3`, cũ `5ed5e324ddf8896f6eaa4116213d4a20d0023a5a4fa8e6f654d2f12048888b64`). Kiểm tra 7/7 caller đều đóng stream `HTTPError`.
  - **Test & minh chứng đã cập nhật:** thêm `tests/agent/test_submission_safety.py`; cập nhật `scripts/t13_lab.py`, `tests/agent/test_rc1_dns_and_safesearch.py`, `tests/server/test_merge_2712_ui.js`, `tests/integration/test_t04_t05.py`, `docs/evidence/T13.md`, `docs/evidence/T13-log.md`, `docs/evidence/T04-service-benchmark.md`.
- **Parity source ↔ installer:** **59/59** tệp dùng chung khớp từng byte (bao gồm `device_client.py` và `domains_classification.json`).
- **Kết quả kiểm thử sau sửa P2:** `test_t04_t05.py` **16/16 Lab PASS** (`23,134s`), `test_bug12_pending_requests` **3/3**, `test_t07_ws_client` **9/9**, `test_t07_emergency_commands` **3/3**, cùng toàn bộ các test `DeviceClient`/auth/refresh/Tray liên quan và 3/3 kiểm tra vòng đời stream (`401`/`409`/`400`) đều **PASS**.
- **Lưu ý trung thực về phạm vi Live VM:** **Bản sửa P2 đã PASS kiểm thử regression tự động**; **các minh chứng Live VM demo trước đó (kể cả video demo và xác nhận `F1.02`/`F1.03`/`F3.06`) thuộc bản trước sửa P2**. Không chạy lại Live VM trong lượt đóng gói này. Chi tiết xem [FINAL_QA_REPORT.md](FINAL_QA_REPORT.md) và [evidence/T04-service-benchmark.md](evidence/T04-service-benchmark.md).


## 7. Minh chứng bổ sung trên VM và đối chiếu cuối

Ngày 29/12/2026, trên bản Dataset 210 trước P2, nhóm xác nhận Update.cmd/Check.cmd, sync v19 trong 1469 ms, SafeSearch Google CNAME, ngoại lệ NT6 với hcmus.edu.vn, F5.08 tài khoản trẻ bị từ chối truy cập thư mục, F5.09 Service tự dừng và rollback DNS. Cấu hình DNS gốc là loopback nên chưa xác nhận khả năng Internet sau dừng; chưa thử gọi khẩn cấp OS, thử ghi ACL riêng hoặc đo đầy đủ giao diện 360 px. Xem [Live_VM_2912.md](evidence/Live_VM_2912.md).

Bản sau P2 đạt 84 PASS, 1 SKIP, 0 FAIL trong đợt regression; không chạy lại VM. Đối chiếu độc lập source, hai ZIP và minh chứng trong [FINAL_QA_REPORT.md](FINAL_QA_REPORT.md). Các hash source và installer giữ nguyên khi đồng bộ tài liệu.
