# Hướng dẫn Cài đặt, Cập nhật & Gỡ Agent trên Windows (`INSTALLATION.md`)

Tài liệu này căn cứ trực tiếp vào `scripts/AgentSetup.ps1`, `scripts/setup_agent.py` và `scripts/configure_dns_windows.ps1` bên trong [dist/Final_version_update.zip](../dist/Final_version_update.zip).

---

## 1. Chuẩn bị máy con (Windows 10/11 x64)

1. Khuyến nghị thử nghiệm trên **Windows VM có Snapshot** trước khi cài đặt.
2. Chuẩn bị ít nhất **2 tài khoản Windows cục bộ khác nhau**:
   - **Tài khoản Administrator:** Dùng để chạy `Install.cmd`, `Update.cmd`, `Uninstall.cmd` và khôi phục sự cố.
   - **Tài khoản Standard User (không thuộc nhóm Administrators):** Tài khoản trẻ dùng hằng ngày để chạy **Tray UI**. *(Bộ cài từ chối cài đặt nếu chọn tài khoản Administrator hoặc cùng tài khoản đang chạy trình cài.)*
3. Mở PowerShell xem cấu hình mạng và DNS ban đầu của adapter lab (ghi lại `InterfaceIndex` và địa chỉ DNS upstream gốc, **không** phải `127.0.0.1` hay `::1`):
   ```powershell
   Get-NetIPConfiguration
   Get-DnsClientServerAddress | Format-Table -AutoSize
   ```

---

## 2. Kiểm tra tính toàn vẹn bộ cài (`Check.cmd`)

Tải trực tiếp bộ cài tại [dist/Final_version_update.zip](../dist/Final_version_update.zip) (hoặc `https://github.com/huy-truonghoang/Computer_Network_Project/raw/main/dist/Final_version_update.zip`), chép lên máy Windows, đối chiếu SHA-256 với [SHA256SUMS.txt](../SHA256SUMS.txt), rồi giải nén ra một thư mục ngắn thuộc quyền quản trị (ví dụ `C:\Temp\OGK-Install`):

```powershell
Get-FileHash ".\dist\Final_version_update.zip" -Algorithm SHA256
Expand-Archive -LiteralPath ".\dist\Final_version_update.zip" -DestinationPath "C:\Temp\OGK-Install" -Force
Set-Location "C:\Temp\OGK-Install\OpenGuardKids-win-x64"
.\Check.cmd
```

Kết quả mong đợi:
`OK: isolated runtime, Service imports, TLS, SQLite, DNS dataset, Tk Tray`

---

## 3. Cài đặt mới & Ghép nối thiết bị (`Install.cmd`)

1. Trên Dashboard phụ huynh (`https://<SERVER>:8000/family`), đăng nhập → vào mục thêm/ghép thiết bị → bấm **Tạo mã ghép** (mã gồm 8 ký tự, hết hạn sau **10 phút**).
2. Trên máy Windows con, chạy **`Install.cmd`** bằng **Run as Administrator** (hoặc trong PowerShell Administrator tại `C:\Temp\OGK-Install\OpenGuardKids-win-x64`).
3. Nhập lần lượt các thông tin theo màn hình hỏi:
   - `Standard Windows account running Tray (COMPUTER\username)`: tên tài khoản Standard của trẻ (dạng `TENMAY\ChildUser`).
   - `HTTPS Server URL`: URL gốc có `https://`, ví dụ `https://192.168.56.10:8000` (không kèm `/family`).
   - `Server certificate SHA-256 (64 hex)`: chuỗi `Agent leaf SHA-256` đã ghi từ màn hình `start_server.py`.
   - `CA certificate PEM file`: đường dẫn tới file `ca.pem` (nếu dùng CA riêng tự ký; Enter để trống nếu dùng chứng chỉ đã nằm trong Windows trust store).
   - `Server POLICY_HMAC_SECRET (hidden)`: đúng khóa `POLICY_HMAC_SECRET` 64 hex đang chạy trên Server.
   - `Manage Windows DNS on this test machine? Type DNS to enable`: gõ `DNS` để bật lọc DNS hệ thống, sau đó nhập:
     - `Adapter index`: `InterfaceIndex` của card mạng đang kết nối Internet (lấy ở Bước 1).
     - `Original upstream DNS IP`: IP DNS upstream ban đầu của mạng/VM (ví dụ DNS router hoặc `10.0.2.3` trong VirtualBox NAT, không nhập loopback).
   - `Enrollment code`: mã ghép 8 ký tự tạo ở Bước 3.1.
   - `Confirm authorized installation and parental consent (YES)`: gõ `YES` (in hoa) để xác nhận cài đặt hợp lệ và đồng thuận.

Bộ cài sẽ cài Service `OpenGuardKidsAgent` (vào `C:\Program Files\OpenGuardKids`), lưu dữ liệu bảo vệ DPAPI tại `C:\ProgramData\OpenGuardKids`, và tạo 2 tác vụ đăng nhập (`OpenGuardKids-Tray` cho tài khoản trẻ và `OpenGuardKids-Service` chạy `sc start OpenGuardKidsAgent` sau 12 giây dưới quyền `SYSTEM`).

4. **Hoàn tất kích hoạt:** **Đăng xuất** khỏi tài khoản Admin và **đăng nhập trực tiếp vào tài khoản Standard của trẻ trên console VM**. Chờ ~12 giây, biểu tượng OpenGuard Kids sẽ xuất hiện ở khay hệ thống và Dashboard báo thiết bị **Trực tuyến**.

Kiểm tra nhanh trạng thái bất kỳ lúc nào bằng lệnh:

```powershell
Set-Location "C:\Temp\OGK-Install\OpenGuardKids-win-x64"
.\scripts\AgentSetup.ps1 Status
```

---

## 4. Cập nhật Agent mà KHÔNG mất enrollment (`Update.cmd`)

> **Quan trọng:** Không chạy `Uninstall.cmd` hoặc xóa `C:\ProgramData\OpenGuardKids` khi nâng cấp để giữ nguyên ghép nối thiết bị, khóa DPAPI, bộ đếm quota và hàng đợi sự kiện.

1. Cho trẻ **đăng xuất (Sign out)** khỏi phiên Windows của trẻ (không để `pythonw.exe` của Tray đang chạy; `Update.cmd` sẽ kiểm tra cả 2 Scheduled Task ở trạng thái `Ready` và từ chối chạy nếu Tray còn mở).
2. Đăng nhập bằng tài khoản **Administrator**.
3. Giải nén bộ cài mới ra một thư mục mới (không giải nén trực tiếp vào `C:\Program Files\OpenGuardKids`), ví dụ `C:\Temp\OGK-Update`:
   ```powershell
   Expand-Archive -LiteralPath ".\dist\Final_version_update.zip" -DestinationPath "C:\Temp\OGK-Update" -Force
   Set-Location "C:\Temp\OGK-Update\OpenGuardKids-win-x64"
   .\Check.cmd
   if ($LASTEXITCODE -ne 0) { throw "Check failed!" }
   .\Update.cmd
   ```
   `Update.cmd` tự kiểm chứng SHA-256 từng tệp trong manifest, dừng Service tạm thời, phục hồi DNS an toàn, thay thế binary (giữ lại thư mục backup `C:\Program Files\OpenGuardKids.previous-<id>` để rollback nếu lỗi), và kiểm tra lại trước khi kết thúc.
4. Đăng xuất Admin và đăng nhập lại bằng tài khoản **Standard của trẻ** để khởi động Tray và Service phiên bản mới. (Tùy chọn chạy `ipconfig /flushdns` nếu vừa kiểm thử DNS ngay trước đó.)

---

## 5. Gỡ cài đặt Agent (`Uninstall.cmd`)

1. Dùng đúng thư mục bộ cài đã giải nén (`C:\Temp\OGK-Update\OpenGuardKids-win-x64` hoặc bộ cài đang dùng), mở **PowerShell (Run as Administrator)** hoặc chuột phải `Uninstall.cmd` → **Run as Administrator**.
2. Khi được hỏi `Stop Agent, restore its DNS and remove this installation? Type REMOVE` → gõ **`REMOVE`**.
3. Bộ gỡ sẽ xóa 2 Scheduled Task, dừng `OpenGuardKidsAgent`, chạy `setup_agent.py restore` để **khôi phục DNS gốc trên card mạng**, rồi xóa Windows Service.
4. Khi được hỏi `Delete local pairing, database, logs and DNS backups too? Type ERASE or Enter to keep`:
   - Nhấn **Enter** để giữ lại `C:\ProgramData\OpenGuardKids` (an toàn để kiểm tra backup/log sau khi gỡ), **hoặc**
   - Gõ **`ERASE`** nếu muốn xóa sạch dữ liệu cục bộ để chuẩn bị cài mới hoàn toàn.
5. Vào Dashboard `/family` để **Thu hồi thiết bị (Revoke)** nếu không còn sử dụng.
6. Kiểm tra lại DNS đã về đúng ban đầu:
   ```powershell
   Get-DnsClientServerAddress | Format-Table -AutoSize
   Get-Service OpenGuardKidsAgent -ErrorAction SilentlyContinue
   ```
