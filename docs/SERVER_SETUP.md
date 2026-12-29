# Hướng dẫn Khởi tạo & Vận hành Server (`SERVER_SETUP.md`)

Tài liệu này mô tả chính xác quy trình dựng và chạy Server **OpenGuard Kids** dựa trên `scripts/start_server.py`, `scripts/set_role.py` và `requirements-server.txt` trên nhánh `main` của repository GitHub chính thức.

---

## 1. Chuẩn bị môi trường Python trên máy Server

- Yêu cầu **Python 3.12** (64-bit).
- Clone repository GitHub vào thư mục cố định, ví dụ `D:\OGK-Server-App\Computer_Network_Project`:

```powershell
git clone https://github.com/huy-truonghoang/Computer_Network_Project.git "D:\OGK-Server-App\Computer_Network_Project"
Set-Location "D:\OGK-Server-App\Computer_Network_Project"
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements-server.txt
.\.venv\Scripts\python.exe -m pip check
```

> Lưu ý: Không đặt hoặc chạy trực tiếp bên trong thư mục chứa dữ liệu cũ chưa sao lưu. Tách riêng **thư mục mã nguồn** (`Computer_Network_Project`) và **thư mục dữ liệu** (`--store`, nơi chứa `ogk.db` và `ogk_uploads/`).

---

## 2. Cấu hình HTTPS / TLS

Agent bắt buộc giao tiếp qua **HTTPS và WSS có Certificate Pinning** (`OGK_REQUIRE_TLS=1`, chỉ ngoại lệ HTTP cho kiểm thử trên `127.0.0.1` / `::1`).

1. Chuẩn bị chứng chỉ lá dạng PEM (`server.pem`, có thể chứa kèm chuỗi CA nếu dùng CA nội bộ) và khóa bí mật (`server.key`).
2. **Bắt buộc SAN (Subject Alternative Name)** trong chứng chỉ phải khớp đúng IP hoặc tên miền mà Dashboard và Agent sẽ gọi tới (ví dụ `IP:192.168.56.10` hoặc `DNS:server.example`).
3. Trên máy dùng trình duyệt mở Dashboard (`/family`), import CA gốc (nếu tự ký) vào **Trusted Root Certification Authorities** của Windows/trình duyệt để tránh cảnh báo TLS khi đăng nhập hoặc dùng cookie `Secure`.
4. Nếu dùng CA nội bộ cho Agent, lưu file `ca.pem` để cung cấp đường dẫn khi cài đặt Agent trên Windows VM.

---

## 3. Khởi tạo 4 khóa bảo mật (Secrets)

`scripts/start_server.py` yêu cầu **4 khóa độc lập**, mỗi khóa là chuỗi **64 ký tự hex** (32 byte ngẫu nhiên):

1. `SERVER_AES_GCM_KEY` — Mã hóa dữ liệu nhạy cảm trong SQLite (tên hồ sơ, tên máy, tiêu đề nhiệm vụ, nội dung yêu cầu, TOTP, tên tệp minh chứng). **Nếu mất hoặc nhập sai khóa này khi khởi động lại trên DB cũ, Server sẽ từ chối khởi động để bảo vệ dữ liệu.**
2. `DEVICE_JWT_SECRET` — Ký token xác thực thiết bị (`/devices/*`).
3. `POLICY_HMAC_SECRET` — Ký toàn vẹn mọi phiên bản Policy gửi xuống Agent. Cần nhập chính xác khóa này (trùng giữa Server và bước cài Agent).
4. `COMMAND_HMAC_MASTER_KEY` — Khóa chủ dẫn xuất khóa ký lệnh điều khiển khẩn cấp (`lock`, `unlock`, `add_time`, `reward`, `purge`).

Tạo nhanh 4 khóa độc lập trong PowerShell (chỉ thực hiện **một lần** khi khởi tạo Server mới và lưu giữ an toàn):

```powershell
1..4 | ForEach-Object { python -c "import secrets; print(secrets.token_hex(32))" }
```

Có thể truyền 4 khóa qua biến môi trường trước khi chạy `start_server.py`, hoặc bỏ trống để `start_server.py` hỏi nhập ẩn từng khóa theo thứ tự trên. **Không để trùng bất kỳ 2 khóa nào trong 4 khóa.**

---

## 4. Khởi động Server (lần đầu hoặc máy mới)

```powershell
Set-Location "D:\OGK-Server-App\Computer_Network_Project"

# (Tùy chọn) Đặt qua biến môi trường hoặc bỏ qua để start_server.py hỏi ẩn:
$env:SERVER_AES_GCM_KEY     = "<64_HEX_1>"
$env:DEVICE_JWT_SECRET      = "<64_HEX_2>"
$env:POLICY_HMAC_SECRET     = "<64_HEX_3>"
$env:COMMAND_HMAC_MASTER_KEY = "<64_HEX_4>"

.\.venv\Scripts\python.exe -B scripts\start_server.py `
  --store "D:\OGK-Server-Data" `
  --cert  "D:\OGK-TLS\server.pem" `
  --key   "D:\OGK-TLS\server.key" `
  --host  0.0.0.0 `
  --port  8000
```

Khi chạy:
- `start_server.py` tự đặt `OGK_REQUIRE_TLS=1`, `os.chdir(args.store)`, tạo `ogk.db` (SQLite WAL) và `ogk_uploads/` bên trong `--store`, đồng thời **in ra `Agent leaf SHA-256: <64_hex>`**. Ghi lại giá trị SHA-256 này để nhập khi cài Agent.
- **Lưu ý quan trọng:** Chỉ chạy **1 worker** (`start_server.py` đã cấu hình 1 process uvicorn) vì `WebSocketManager` quản lý kết nối thiết bị trong bộ nhớ tiến trình.

---

## 5. Khởi động lại Server (giữ nguyên DB, TLS và Secrets)

1. Dừng Server hiện tại bằng `Ctrl+C` trong cửa sổ terminal đang chạy Server.
2. **Không đổi `--store` và không đổi 4 khóa bí mật.** (Nên sao lưu `ogk.db`, `ogk.db-wal`, `ogk.db-shm` và `ogk_uploads/` trước khi nâng cấp mã nguồn).
3. Mở terminal mới tại thư mục mã nguồn `Computer_Network_Project` (sau khi `git pull` nếu cập nhật), giữ nguyên biến môi trường / nhập lại **đúng 4 khóa cũ**, rồi chạy lại chính xác lệnh `scripts\start_server.py --store ... --cert ... --key ... --host 0.0.0.0 --port 8000`.
4. Trình duyệt mở lại Dashboard bấm `Ctrl+F5` để tải lại tệp JS/CSS mới nhất; các Agent đang chạy sẽ tự động kết nối lại sau khi Server lên.

---

## 6. Cấp quyền Admin xem thống kê tổng (tùy chọn)

Mặc định tài khoản tạo từ `/family` có vai trò `parent`. Nếu cần cấp quyền xem thống kê tổng hợp (`/admin/summary`) trên máy Server:

```powershell
# Cấp quyền admin:
.\.venv\Scripts\python.exe scripts\set_role.py "D:\OGK-Server-Data\ogk.db" <ten_tai_khoan> admin

# Thu hồi về parent:
.\.venv\Scripts\python.exe scripts\set_role.py "D:\OGK-Server-Data\ogk.db" <ten_tai_khoan> parent
```
*(Thao tác này tự thu hồi phiên cũ và ghi nhật ký `role_changes`.)*
