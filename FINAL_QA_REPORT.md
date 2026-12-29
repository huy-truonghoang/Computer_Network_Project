# OpenGuard Kids — FINAL QA & ACCEPTANCE REPORT

- **Cập nhật chốt bàn giao:** 29/12/2026 (sau sửa lỗi P2 & đóng gói lại)
- **Thư mục bàn giao chính thức:** `FINAL VERSION - DATASET210/` (giữ nguyên thư mục `FINAL VERSION/` gốc để rollback và bảo toàn phiên bản đã quay video demo; bản `FINAL VERSION - DATASET210` trước sửa P2 được lưu riêng tại `C:\workspace\OGK-FINAL-QA-RUN\rollback-pre-p2fix\FINAL VERSION - DATASET210-pre-p2fix\`)
- **Gói mã nguồn:** Toàn bộ 203 tệp mã nguồn nằm trực tiếp trên nhánh `main` của repository chính thức (`https://github.com/huy-truonghoang/Computer_Network_Project`), đã đối chiếu khớp từng byte **203/203** với gói lưu trữ `OGK-FINAL-DATASET210-source.zip` / `OGK-FINAL-source.zip` (`88552e842c5e043f8f4416e4383cdb8d70de282ea8253cb7ddaeb046381d4f5d`, 593.037 byte; không đưa tệp ZIP nguồn trùng lặp lên GitHub).
- **Bộ cài Windows x64 (đã rebuild sau sửa P2):** [dist/Final_version_update.zip](dist/Final_version_update.zip) (`e58f59a71ce4f9de2c5d896c5419e785cdc96876aefc3ec344fd73b27b549987`, 21.403.667 byte)
- **Dataset 210 Approved:** [domains_classification.json](dataset/domains_classification.json) (`a6f05c354c676421198fd04fe67acfeb7a86c11e858bb570de353ea542a88f6b`), [test_domains_w2.json](dataset/test_domains_w2.json) (`1c4651e635a918e277cd0ba59c9c7c617f88894c79644dcda5653edd4a638534`), [OGK_Dataset_210_Sources.csv](dataset/OGK_Dataset_210_Sources.csv) (`8ee5b38b16be9406f327d4b742b0f9d676530548879a2c3aa8d32f2ae8699d5d`)
- **Kết luận:** **ĐÃ ĐÓNG GÓI LẠI VÀ XÁC MINH ĐẦY ĐỦ BẢN BÀN GIAO CHÍNH THỨC (`FINAL VERSION - DATASET210`).** Bản vá 1 dòng tại `agent/ogk_agent/network/device_client.py:189-192` đã giúp **`test_t04_t05.py` đạt 16/16 Lab PASS** (`23,134s`) và toàn bộ các suite liên quan PASS. **Lưu ý trung thực:** Bản sửa P2 đã **PASS kiểm thử regression tự động**; **các minh chứng Live VM demo trước đó thuộc bản trước sửa P2**. Không phát hiện lỗi sản phẩm mới khác trong phạm vi kiểm thử đã thực hiện.

> **Quy ước phân biệt cấp độ nghiệm thu (trung thực tuyệt đối):**
> - **Lab PASS:** Đạt trên unit test, DNS wire loopback (upstream giả lập), native Windows pipe test, real-process test, JS Node harness hoặc integration Server+Agent cô lập.
> - **Live PASS (User Accepted — bản trước sửa P2):** Các tiêu chí đã được người dùng xác nhận nghiệm thu thực tế trên phiên bản demo trước sửa P2 (`F1.02`, `F1.03`, `F3.06`), không chạy lại phép đo kéo dài hoặc Live VM sau sửa P2.
> - **PARTIAL (Lab PASS / Live VM NOT VERIFIED):** Đã đạt mức `Lab PASS`, nhưng chưa chạy kiểm thử tự động Live trên Windows VM trong đợt QA này.
> - **NOT VERIFIED:** Chưa có bằng chứng thực thi trong môi trường mục tiêu.

---

## 1. Phạm vi & Bảo toàn Phiên bản Gốc

Sau đợt QA tự động, nhóm bổ sung nghiệm thu thủ công trên Windows VM bản Dataset 210 trước P2 (xem [Live_VM_2912.md](evidence/Live_VM_2912.md)): F5.09 PASS tự dừng và rollback cấu hình lưu; F5.08 xác nhận tài khoản trẻ bị từ chối truy cập; NT6 PASS phần ngoại lệ miền giáo dục, chưa kiểm chứng cuộc gọi khẩn cấp OS. SafeSearch CNAME và đồng bộ v19 cũng được xác nhận. Sau đó không chạy lại Live VM trên bản P2.
- Tạo snapshot hoặc thao tác thêm trên VirtualBox (lần live snapshot trước đó đã được hủy an toàn qua `IProgress::Cancel()`, VirtualBox tự dọn sạch tệp tạm, VM trở về `running` trên `Clean_Windows *`).
- Không chạy lại toàn bộ 221 test Agent sau sửa P2, không commit/push Git. Báo cáo Google Docs đã đồng bộ kết quả với gói hiện hành; bản Word cũ không phải bản cập nhật cuối.
- Không sửa thêm bất kỳ logic sản phẩm nào ngoài bản vá 1 dòng P2 đã được phê duyệt (`agent/ogk_agent/network/device_client.py:189-192`).

### Kiểm tra Diff, Build & Tính toàn vẹn bàn giao ([40-p2-build-agent.log](evidence/logs/40-p2-build-agent.log), [41-p2-final-handoff-verification.log](evidence/logs/41-p2-final-handoff-verification.log))

| Kiểm tra | Kết quả | Chi tiết |
|---|---|---|
| Rebuild bộ cài (`scripts/build_agent.py`) | **PASS** | `EXIT_CODE=0` (`63,08s`); `OK: isolated runtime, Service imports, TLS, SQLite, DNS dataset, Tk Tray`. |
| `SHA256SUMS` nội bộ installer | **PASS (3.241/3.241)** | Giải nén và xác minh toàn bộ tệp nội bộ `OpenGuardKids-win-x64/SHA256SUMS`, `bad=[]`. |
| Tự kiểm tra bộ cài độc lập (`setup_agent.py check`) | **PASS** | `exit=0` trong môi trường sạch (không truyền `PYTHON*`/`OGK_*`/`TCL`/`TK_*`). |
| Diff `OGK-FINAL-DATASET210-source.zip` vs `OGK-FINAL-source.zip` gốc (`202` → `203` tệp) | **PASS** | **1 tệp thêm mới** (`tests/agent/test_submission_safety.py`), **0 tệp xóa**, **10 tệp sửa** (1 tệp P2 `device_client.py`, 2 JSON dataset, `T04-service-benchmark.md`, `T13.md`, `T13-log.md`, `t13_lab.py`, `test_rc1_dns_and_safesearch.py`, `test_t04_t05.py`, `test_merge_2712_ui.js`). |
| Thay đổi trong `agent/`, `server/`, `contracts/` | **1 tệp P2 duy nhất** | `prod_changed=['agent/ogk_agent/network/device_client.py']` (`server/` & `contracts/` = **0** thay đổi). |
| Kiểm tra tệp cấm trong source ZIP | **0 tệp** | Không chứa `.db`, `.pem`, `.key`, `.dpapi`, `.env`, `.git`, `.venv`, `__pycache__`, `dist/`. |
| Quét bí mật trong 42 log QA đã đóng gói | **0 phát hiện** | `secret_hits=[]` (đã loại trừ `00-vm-snapshot.log`). |
| CRC cả 2 gói ZIP (`testzip()`) | **PASS** | `source_ok=True`, `installer_ok=True`. |
| Đối chiếu 59 tệp dùng chung giữa installer ZIP và source ZIP | **PASS (59/59)** | `checked=59`, `mismatches=0`. |
| Đồng nhất SHA-256 `device_client.py` (source ↔ installer) | **PASS** | `40126bf5b44901439007691eb7c5ffa0fd059b7fd1de51bf3980ab3cf579d0b3` (cũ: `5ed5e324ddf8896f6eaa4116213d4a20d0023a5a4fa8e6f654d2f12048888b64`). |
| Đồng nhất SHA-256 `domains_classification.json` (dataset/, source, installer) | **PASS** | `a6f05c354c676421198fd04fe67acfeb7a86c11e858bb570de353ea542a88f6b`. |
| Bảo toàn bản gốc `FINAL VERSION/` (rollback) | **PASS (7/7)** | Tất cả 7 mã băm trong `SHA256SUMS.txt` gốc còn nguyên vẹn 100%. |
| Bảo toàn bản trước sửa P2 (`rollback-pre-p2fix/`) | **PASS (47/47)** | Tất cả 47 mã băm của `FINAL VERSION - DATASET210` trước sửa P2 còn nguyên vẹn 100%. |

*(Tham chiếu kiểm tra trước sửa P2: [30-final-handoff-verification.log](evidence/logs/30-final-handoff-verification.log), [28-staging-build-agent.log](evidence/logs/28-staging-build-agent.log).)*

---

## 2. Dataset 210 Approved & Benchmark DNS (29/12/2026)

### 2.1. Xác minh cấu trúc dataset ([20-dataset210-validation.log](evidence/logs/20-dataset210-validation.log))

| Tệp | SHA-256 Baseline cũ | SHA-256 Dataset 210 Approved mới |
|---|---|---|
| `domains_classification.json` | `1beae92dbfc86f619c03260ba928311c35dfc6e3a5494f7c3c4f81d558b4b763` | `a6f05c354c676421198fd04fe67acfeb7a86c11e858bb570de353ea542a88f6b` |
| `test_domains_w2.json` | `2d611eed43450735a0654638756786e6b9de44ff0d567a2a74bf9aa60788e735` | `1c4651e635a918e277cd0ba59c9c7c617f88894c79644dcda5653edd4a638534` |
| `OGK_Dataset_210_Sources.csv` | — | `8ee5b38b16be9406f327d4b742b0f9d676530548879a2c3aa8d32f2ae8699d5d` |

- **Tổng số:** Đúng **210 mục duy nhất** (`0` trùng lặp): **200** tên miền công khai có nguồn tham chiếu + **10** miền mô phỏng an toàn (`khongphuhop-sim-01..10.example.org`).
- **6 nhóm:** `giao_duc=75`, `giai_tri=40`, `mang_xa_hoi=30`, `tro_choi=30`, `khong_phu_hop=10`, `chua_phan_loai=25`.
- **Hành động mặc định (6–11 tuổi):** `allow=75`, `quota_limited=40`, `block=40`, `schedule_limited=30`, `warn_or_block=20`, `block_doh=5`.
- **Bảo toàn:** **5/5 DoH endpoints** (`cloudflare-dns.com`, `dns.adguard-dns.com`, `dns.google`, `dns.quad9.net`, `doh.opendns.com`) và toàn bộ **15 miền NT6 cũ** (nâng lên **22** miền `nt6_exempt=true`).
- **Fixture lab-only:** 27 miền trung tính `block_benchmark_extra_blacklist` chỉ nạp trong lab (`scripts/t13_lab.py` & `tests/agent/test_rc1_dns_and_safesearch.py`), `0` giao cắt với dataset sản phẩm và `0` giao cắt với 20 miền giáo dục.
- **Lưu ý miền mới bổ sung / demo:** `hcmus.edu.vn`/`khanacademy.org` (`allow`), `chess.com` (`schedule_limited`), `facebook.com`/`tiktok.com`/`instagram.com` (`block`), `youtube.com` (`quota_limited`), `shopee.vn`/`lazada.vn` (`warn_or_block`), `reddit.com`/`discord.com` (`block`).

### 2.2. Kiểm tra phân giải DNS thật trên Host (DNS-only, không truy cập nội dung)

- Minh chứng: [21-dataset210-live-dns-check.log](evidence/logs/21-dataset210-live-dns-check.log), [dataset210_dns_resolution.json](evidence/dataset210_dns_resolution.json).
- Kết quả: **200/200 miền công khai `RESOLVED`** qua default host resolver (`fallback 8.8.8.8: 0`, `REVIEW: 0`). 10 miền mô phỏng RFC 2606 (`khongphuhop-sim-01..10.example.org`) được bỏ qua có chủ đích. Trong 200 phản hồi A, 193 có IPv4 công khai, 7 chỉ trả 127.0.0.1/0.0.0.0; không suy ra website truy cập được.
- Ghi chú kiểm tra riêng danh sách cứng NT6 ([17-nt6-upstream-check.log](evidence/logs/17-nt6-upstream-check.log)): `hcmus.edu.vn`, `tongdai111.vn`, `canhsatpccc.gov.vn`, `115.soytequangninh.gov.vn` đều phân giải; riêng subdomain `www.tongdai111.vn` không có bản ghi `A` công cộng.

### 2.3. Kết quả Benchmark T13/W2 & Regression DNS (Dataset 210)

| Bộ kiểm thử | Cấp độ | Kết quả | Thời gian | Minh chứng |
|---|---|---|---:|---|
| `scripts/t13_lab.py dns` (27 fixture lab-only, upstream giả lập `192.0.2.1`) | **Lab PASS** | UDP & TCP: `public=50/50`, `neutral=10/10`, **`block=50/50`** (≥48/50), **`edu_allowed=20/20`** (0 FP), **`boundary_safesearch=3/3`** | 1,30s | [22-t13-dns-dataset210.log](evidence/logs/22-t13-dns-dataset210.log) |
| `test_rc1_dns_and_safesearch.py` (27 fixture lab-only) | **Lab PASS** | **6/6 PASS** | 0,888s | [23-rc1-dns-dataset210.log](evidence/logs/23-rc1-dns-dataset210.log) |
| `test_submission_safety.py` (NT6 & Watchdog) | **Lab PASS** | **6/6 PASS** | 0,003s | [24-submission-safety-dataset210.log](evidence/logs/24-submission-safety-dataset210.log) |
| `test_tray_dashboard_dataset.py` (UI/Dashboard) | **Lab PASS** | **PASS** (210 mục, 0/20 FP) | 2,15s | [25-ui-dataset210.log](evidence/logs/25-ui-dataset210.log) |
| `run_isolated_p0_p2_lab.py` (E2E Server + `DnsRuntime` UDP/TCP + WS + Purge) | **Lab PASS** | **56/56 PASS** (sync `69,2ms`, WS `20–25ms`, NT6 override blacklist & `policy_expired`, SafeSearch, YouTube+companion, Purge `HTTP 202`) | 4,19s | [27-isolated-p0-p2-dataset210.log](evidence/logs/27-isolated-p0-p2-dataset210.log) |
| `test_t04_rules_and_config` / `rc2_tray_dns` / `rc3_dns_tray_apps` / `demo_hotfix_tray_and_dns` / `urgent_demo_fix` / `demo_hotfix_unblock_and_evidence` | **Lab PASS** | **12/12**, **4/4**, **4/4**, **2/2**, **3/3**, **3/3** | — | [26-dns-related-regressions-dataset210.log](evidence/logs/26-dns-related-regressions-dataset210.log) |
| `test_t07_runtime.py` | **Lab PASS (DNS)** | `test_domain_boundary_nt6_and_priority` **PASS** (1 fail cũ không liên quan DNS `'lab-rule'`, 1 skip ExecutionPolicy) | 1,934s | [26-dns-related-regressions-dataset210.log](evidence/logs/26-dns-related-regressions-dataset210.log) |

Xem thêm chi tiết tại [T13.md](evidence/T13.md) và [T13-log.md](evidence/T13-log.md).

---

## 3. Kết quả Các Bộ Kiểm thử Đợt Trước & Sau Sửa P2

| Bộ test | Cấp độ | Kết quả | Thời gian | Minh chứng |
|---|---|---|---:|---|
| `apply_qa_patch.py` (`OGK_Deadline_QA.zip`) | — | **EXIT 0 (3/3)** | <1s | [01-apply-qa-patch.log](evidence/logs/01-apply-qa-patch.log) |
| `t13_lab.py tray-loss` | **Lab PASS** | **PASS (`actual=6.088s`)** | 7,03s | [05-t13_lab_tray_loss.log](evidence/logs/05-t13_lab_tray_loss.log) |
| 3 script JS (`merge_2712`, `final_app_fix`, `final_timezone`) | **Lab PASS** | **PASS 3/3** | 0,65s | [06-js](evidence/logs/06-js_merge_2712_ui.log), [07-js](evidence/logs/07-js_final_app_fix_ui.log), [08-js](evidence/logs/08-js_final_timezone_ui.log) |
| `test_secure_pipe_native.py` (`OGK_RUN_NATIVE_TESTS=1`) | **Lab PASS (Native Win32)** | **PASS 3/3** | 3,477s | [09-native_pipe.log](evidence/logs/09-native_pipe.log) |
| `tests/agent` (full discovery, trước dataset mới & P2) | **Lab** | **207 PASS, 3 FAIL cũ, 6 ERR (4 mock cũ + 2 thiếu shim), 5 SKIP** | 147,231s | [10-agent-all.log](evidence/logs/10-agent-all.log) |
| `test_functional_2612.py` (với shim) | **Lab PASS** | **PASS 9/9** | 1,347s | [10b-agent-functional_2612.log](evidence/logs/10b-agent-functional_2612.log) |
| `tests/server` (16 module) | **Lab PASS** | **37/37 PASS** (`test_rc1_features` chạy riêng `5/5`) | 31,20s | [12-server-all.log](evidence/logs/12-server-all.log), [12b](evidence/logs/12b-server-rc1_features-isolated.log) |
| `scripts/test_final_app_fix.py` + `test_final_timezone` | **Lab PASS** | **PASS 49/49** & **7/7** | 18,38s | [16](evidence/logs/16-focused-final-regression.log), [16b](evidence/logs/16b-focused-timezone.log) |
| `test_t07_ws_client.py` (sau sửa P2) | **Lab PASS** | **PASS 9/9** | 10,875s | [37-p2-t07_ws.log](evidence/logs/37-p2-t07_ws.log) |
| `test_t07_emergency_commands.py` (sau sửa P2) | **Lab PASS** | **PASS 3/3** | 6,192s | [38-p2-t07_emergency.log](evidence/logs/38-p2-t07_emergency.log) |
| `test_t04_t05.py` (sau sửa P2 `device_client.py:189-192` + cập nhật 5 test cũ/harness) | **Lab PASS** *(có mock ranh giới WTS ở T07 lifecycle)* | **16/16 PASS** (trước xử lý: 11 PASS, 3 FAIL, 2 chưa chạy tới) | 23,134s | [35-p2-t04_t05-full-16.log](evidence/logs/35-p2-t04_t05-full-16.log), [34-p2-device_client-diff.log](evidence/logs/34-p2-device_client-diff.log) |
| Regression sau sửa P2 (`bug12`, `ws_client`, `policy_expiry`, `rc1_apps_and_tray`, `rc2_tray_dns`, `service_storage`, `tray_ui_polish`, `server.rc2` + 3 stream checks) | **Lab PASS** | **3/3**, **17/17**, **8/8**, **6/6**, **4/4**, **7+1 SKIP**, **6/6**, **2/2**, **3/3 stream checks** | ~42s | [36-p2-bug12.log](evidence/logs/36-p2-bug12.log), [39-p2-deviceclient-auth-related.log](evidence/logs/39-p2-deviceclient-auth-related.log) |

Xem chi tiết kết quả T04–T05 & bản sửa P2 tại [evidence/T04-service-benchmark.md](evidence/T04-service-benchmark.md).

---

## 4. Bảng Nghiệm thu theo Mã Yêu cầu Giảng viên

| Mã | Nội dung tóm tắt | Trạng thái | Phân biệt Lab / Live & Căn cứ |
|---|---|---|---|
| **F1.01** | Hạn mức ngày (ngày thường / cuối tuần) | **Lab PASS** | Regression `49/49` + `test_functional_2612` `9/9` + `test_t07_emergency_commands` `3/3`. |
| **F1.02** | Lịch 7×48 (khóa ngoài lịch ≤ 5s) | **Live PASS (User Accepted — trước sửa P2)** | Người dùng đã xác nhận nghiệm thu PASS trên bản trước sửa P2. |
| **F1.03** | Chỉ đếm thời gian thực (dừng idle > 5p / locked) | **Live PASS (User Accepted — trước sửa P2)** | Người dùng đã xác nhận nghiệm thu PASS trên bản trước sửa P2 (không chạy lại phép đo 3.600s). |
| **F1.04** | Cảnh báo mốc 10 / 5 / 1 phút | **Lab PASS** | `test_t07_emergency_commands` kích hoạt cảnh báo `1 minute(s) remaining`. |
| **F1.05** | Ân hạn 60 giây | **Lab PASS** | `test_functional_2612` + `tests/agent` PASS. |
| **F1.06** | Chống lùi đồng hồ (`policy/expiry.py`) | **Lab PASS** | `test_policy_expiry` **8/8 PASS** ([39-p2-deviceclient-auth-related.log](evidence/logs/39-p2-deviceclient-auth-related.log)). |
| **F1.07** | Ngân sách nhóm ứng dụng (App Budget) | **Lab PASS** | `test_rc4_ux02_ux03` + `test_family_budget_and_reward_roundtrip` PASS. |
| **F1.08** | Nhiệm vụ thưởng giờ & duyệt 1 lần (≤ 5 minh chứng) | **Lab PASS** | `test_demo_hotfix_unblock_and_evidence` `3/3` + `test_rc1_features` `5/5`. |
| **F2.01** | Chặn/cho phép App theo tên & SHA-256 | **Lab PASS (Real-Process)** | `test_app_control` 14/14 + `test_real_windows_clones...` PASS ([16](evidence/logs/16-focused-final-regression.log)). |
| **F2.02** | Đóng app bị chặn & báo lý do cho trẻ | **PARTIAL (Lab PASS / Live VM NOT VERIFIED)** | Terminate & IPC PASS; popup trực quan trên Tray VM chờ kiểm chứng thêm nếu cần. |
| **F2.03** | Local DNS Proxy (`127.0.0.1:53`) UDP/TCP | **Lab PASS; Live DNS query PASS trước P2** | [22](evidence/logs/22-t13-dns-dataset210.log), [27](evidence/logs/27-isolated-p0-p2-dataset210.log), [Live VM](evidence/Live_VM_2912.md). |
| **F2.04** | Ranh giới tên miền (subdomain vs lookalike) | **Lab PASS (Dataset 210)** | `a.<block>` → `NXDOMAIN`, `not<block>` → allow ([22](evidence/logs/22-t13-dns-dataset210.log)). |
| **F2.05** | Dataset ≥ 200 mục, 6 nhóm, mặc định 6–11 tuổi | **Lab PASS (Dataset 210)** | 210 mục duy nhất, 6 nhóm `75/40/30/30/10/25`, 200 phản hồi A (193 IPv4 công khai, 7 loopback/zero), 10 miền mô phỏng an toàn. [20](evidence/logs/20-dataset210-validation.log), [21](evidence/logs/21-dataset210-live-dns-check.log). |
| **F2.06** | SafeSearch cưỡng chế DNS CNAME | **Lab PASS; Live DNS PASS trước P2** | Google CNAME xác nhận qua nslookup trên VM; thử trình duyệt ở demo trước theo nhóm. [22](evidence/logs/22-t13-dns-dataset210.log), [23](evidence/logs/23-rc1-dns-dataset210.log), [Live VM](evidence/Live_VM_2912.md). |
| **F2.07 / NT6** | Miễn chặn DNS vĩnh viễn + gọi khẩn cấp OS | **PARTIAL toàn tiêu chí; Lab PASS & Live PASS miền giáo dục trước P2** | Lab 6/6 + E2E UDP/TCP chống blacklist và policy_expired; VM hcmus.edu.vn vẫn phân giải v19 dù blacklist. Gọi khẩn cấp OS chưa kiểm chứng. [Live VM](evidence/Live_VM_2912.md). |
| **F2.08** | Benchmark 50 chặn (≥95%) & 20 edu (0% FP) | **Lab PASS (Dataset 210)** | UDP & TCP: **50/50 chặn**, **20/20 edu allow**, **3/3 biên & SafeSearch** (27 fixture lab-only, upstream giả lập). |
| **F2.09** | DoH endpoints & giới hạn công bố | **PARTIAL (Lab PASS / IP DoH Limited)** | 5/5 DoH domain (giữ nguyên trong Dataset 210) + `_dns.resolver.arpa` trả `NXDOMAIN` cổng 53; giới hạn DoH theo IP cứng xem [KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md). |
| **F3.01–F3.05** | Event 7 field, PSL, Báo cáo, Child View, Retention 90d | **Lab PASS** | `tests/server` 37/37 + `test_final_timezone` 7/7 + JS harness PASS. |
| **F3.06** | Xóa toàn bộ dữ liệu trẻ (Purge) | **Live PASS (User Accepted — trước sửa P2)** | Người dùng đã nghiệm thu trên bản trước sửa P2; lab xác nhận lại `HTTP 202` giữ policy v2 ([27](evidence/logs/27-isolated-p0-p2-dataset210.log)). |
| **F3.07** | `PRIVACY.md` khớp thiết kế | **Lab PASS (Static)** | Đã đóng gói trong bản gốc và source ZIP. |
| **F4.01–F4.09** | Multi-child, Enrollment, Heartbeat, ≤60s, WS <5s, HMAC, Offline, Expiry 7d, Audit | **Lab PASS; sync v19 Live PASS trước P2** | T04–T05 16/16, WS 9/9, emergency 3/3 sau P2 (mock WTS ở lifecycle); E2E 56/56 trước P2; Live v19 1469 ms. Chưa đo offline đúng 10 phút trên VM. [Live VM](evidence/Live_VM_2912.md). |
| **F5.01–F5.07** | Argon2id, TOTP 2FA, Cookie/CSRF, TLS+Pin, Token/Revoke, AES-GCM/DPAPI, RBAC/IDOR | **Lab PASS** | `tests/server` 37/37 + `test_rc1_features` 5/5 + 3/3 JS harness PASS. |
| **F5.08** | ACL `ProgramData` (SYSTEM/Admin ghi) | **Live PASS truy cập bị từ chối trước P2; kiểm tra ghi riêng chưa thực hiện** | ChildDemo icacls Access is denied; mã xác thực ACL chỉ SYSTEM/Admin. Test elevated ACL bị skip; chưa có ACL listing từ Administrator. [Live VM](evidence/Live_VM_2912.md). |
| **F5.09 / NT1** | Không chạy ẩn; mất Tray thì Agent tự dừng & khôi phục DNS | **Lab PASS + Live PASS trước P2 (tự dừng/rollback)** | Watchdog recover age=6,34s, stop age=10,41s; Service Stopped; rollback DNS lúc 14:42:17. Backup gốc là loopback nên không xác nhận Internet sau dừng. [Live VM](evidence/Live_VM_2912.md). |
| **F5.10** | Quyền riêng tư | **Lab PASS (Static)** | Đã rà soát, không thu thập dữ liệu nhạy cảm. |
| **S01–S07** | Enrollment, Heartbeat, Rate limit, Tray/Dashboard, Docs, Packaging | **Lab PASS; S03 minh chứng giao diện có, thao tác đầy đủ chưa đo** | Báo cáo Google Docs có ảnh giao diện điện thoại Hình 22–23; chưa có biên bản đầy đủ ở đúng 360 px. |

---

## 5. Phân loại Lỗi / Cảnh báo (cập nhật T04–T05 & Đóng gói sau sửa P2 ngày 29/12/2026)

- **Lỗi sản phẩm P2 (ĐÃ SỬA, PASS REGRESSION & ĐÃ ĐÓNG GÓI LẠI):**
  - **Vị trí:** `agent/ogk_agent/network/device_client.py:189-192` (`DeviceClient.request()`).
  - **Bản sửa:** Chuyển `exc.close()` xuống sau `if exc.code != 401: raise` (diff tại [34-p2-device_client-diff.log](evidence/logs/34-p2-device_client-diff.log)).
  - **Kiểm tra giải phóng stream (7/7 caller):** `command_processor.py:40`, `event_sync.py:115`, `console.py:459`, `console.py:485`, `console.py:966`, `console.py:1081`, `console.py:1437` đều đóng stream `HTTPError`; xác minh trực tiếp bằng 3 bài test vòng đời stream (`401` đóng stream trước refresh, `409` đọc được `pending_time_request_exists` rồi đóng stream, `400` đọc được `detail` rồi đóng stream).
  - **Kết quả sau sửa:** `test_t04_t05.py` **16/16 PASS** (`23,134s`); bộ cài `Final_version_update.zip` và source ZIP đã được đóng gói lại và xác minh 59/59 parity.
  - **Lưu ý Live VM:** Chưa chạy lại demo Live VM sau bản sửa P2; các minh chứng Live VM trước đó thuộc bản trước sửa P2.
- **Lỗi test/mock cũ đã cập nhật (`tests/integration/test_t04_t05.py`):**
  1. `test_family_https_session_and_revocation`: thiếu `'age': None` theo `main.py:2996` (**PASS**).
  2. `test_enroll_refresh_initial_update_restart_and_offline`: thiếu `'manual_locked': False, 'bonus_sec': 0` theo `console.py:402-412` (**PASS**).
  3. `test_t07_agent_lifecycle_with_dns_apps_signed_ws_and_tray`: mock ranh giới WTS (`is_session_locked=True`, `verified_session=7`) vì transport in-memory không có phiên WTS (**Lab/Mock PASS**, không phải Live OS lock PASS) + cập nhật `block_event_text(data)` (**PASS**, hết treo teardown).
  4. `test_t08_rate_limit_keeps_retry_available_and_does_not_log_false_positive`: reject từng yêu cầu trong vòng lặp 10 lần để tuân thủ BUG-12 khi kiểm tra ngưỡng `429` (**PASS**).
  5. `test_t08_time_request_event_atomic_retry_and_privacy`: bổ sung kiểm tra BUG-12 + reject yêu cầu #1 + sửa `asgi_open` truyền `BytesIO(response.content)` cho `HTTPError` → **PASS** sau sửa P2.
- **Lỗi test/mock cũ khác (chưa sửa, không ảnh hưởng logic sản phẩm):**
  1. `test_policy_cache.py` (4 test `StopIteration` do `time.monotonic()` telemetry tại `console.py:590`).
  2. `test_pipe_client.py` (kỳ vọng `WaitNamedPipe` `3000ms` vs thực tế `750ms`).
  3. `test_t07_runtime.py::test_tray_renders_metadata_remaining_and_emergency_reason` (kỳ vọng `'lab-rule'` vs `'Bố/Mẹ đã tạm khóa máy.'`).
  4. `test_tray_readiness.py` (tham số mới `conn_holder=[None]`).
  5. `scripts/t13_lab.py` & `tests/server/test_merge_2712_ui.js` (đã cập nhật trong bản Dataset 210 này).
- **Lỗi môi trường / runner:** `test_rc1_features.py` isolation module khi chạy chung tiến trình (chạy riêng `5/5 PASS`); thiếu `tests` shim khi chạy discovery mặc định; 2 skip do non-elevated ACL & PowerShell ExecutionPolicy.

---

## 6. Tệp Bàn Giao & Hướng dẫn Rollback

Toàn bộ danh sách mã băm đầy đủ nằm tại [SHA256SUMS.txt](SHA256SUMS.txt).

- **Cài đặt / triển khai lại:** Xem [README.md](README.md), [docs/INSTALLATION.md](docs/INSTALLATION.md), [docs/SERVER_SETUP.md](docs/SERVER_SETUP.md) và [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md).
- **Báo cáo nền & phụ lục P2:** Xem [FINAL_REPORT.md](FINAL_REPORT.md), [evidence/T04-service-benchmark.md](evidence/T04-service-benchmark.md), [evidence/T13.md](evidence/T13.md) và [evidence/T13-log.md](evidence/T13-log.md).
- **Rollback an toàn:**
  1. Về đúng **bản đã quay video demo gốc** (trước Dataset 210 & trước sửa P2): `D:\OGK-Transfer\FINAL VERSION\` (đã xác minh **7/7** SHA-256 không đổi).
  2. Về **bản Dataset 210 trước sửa P2**: `C:\workspace\OGK-FINAL-QA-RUN\rollback-pre-p2fix\FINAL VERSION - DATASET210-pre-p2fix\` (đã xác minh **47/47** SHA-256 không đổi).
- **Lưu ý đóng gói bộ cài:** Bộ cài Windows x64 (`Final_version_update.zip`) đã được rebuild sau khi áp dụng bản vá P2 (`40-p2-build-agent.log`), xác minh **3.241/3.241** `SHA256SUMS` nội bộ, chạy đạt `setup_agent.py check` trong môi trường sạch, và khớp từng byte **59/59** tệp dùng chung với `OGK-FINAL-DATASET210-source.zip` (`41-p2-final-handoff-verification.log`).


## Bổ sung đối chiếu độc lập và minh chứng Windows

[Xem kết quả trích từ buổi nghiệm thu Windows ngày 29/12 và kiểm tra độc lập source sau P2](evidence/Live_VM_2912.md). Tổng đợt P2: 84 PASS, 1 SKIP, 0 FAIL. Source và installer không bị thay đổi trong lượt đồng bộ tài liệu; không chạy lại Live VM.
