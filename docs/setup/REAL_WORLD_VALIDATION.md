# Kiểm chứng Windows và demo OpenGuard Kids · 20/12/2026

## 1. Xác định có máy lab hay chưa

Trên máy của bạn, mở Start → Windows PowerShell thường. Chạy các lệnh chỉ đọc sau. Không gửi tên máy riêng, địa chỉ IP hoặc tên người dùng.

~~~powershell
Get-CimInstance Win32_ComputerSystem | Select-Object Manufacturer,Model,HypervisorPresent
Get-Service -Name vmms,VBoxSDS,VMAuthdService -ErrorAction SilentlyContinue | Select-Object Name,Status
if (Get-Command Get-VM -ErrorAction SilentlyContinue) {
    Get-VM | Select-Object State,Generation,@{n='Snapshots';e={@(Get-VMSnapshot -VM $_).Count}}
}
if (Test-Path "$env:ProgramFiles\Oracle\VirtualBox\VBoxManage.exe") {
    (& "$env:ProgramFiles\Oracle\VirtualBox\VBoxManage.exe" list vms | Measure-Object).Count
}
~~~

HypervisorPresent=True chưa chứng minh có máy ảo sẵn dùng. Tìm Hyper-V Manager, Oracle VirtualBox hoặc VMware Workstation trong Start. Mở danh sách máy và xem Checkpoints/Snapshots. Nếu không có máy Windows 10/11 x64 được phép, mượn VM của phòng máy hoặc tạo một máy mới từ ISO có bản quyền trong trình quản lý hiện có. Chọn mạng lab riêng có đường tới Server và DNS thử nghiệm. Không dùng máy học tập làm máy trẻ.

Trong VM, chuẩn bị tài khoản quản trị khôi phục và một tài khoản Standard qua Settings → Accounts → Other users. Thử đăng nhập cả hai bằng console VM, tránh Remote Desktop. Tắt VM, tạo Checkpoint hoặc Snapshot có tên OGK-before rồi mở lại. Dùng thiết bị khác để thao tác Dashboard khi VM bị khóa. Nếu chưa có môi trường, dừng trước khi cài và báo lại kết quả kiểm kê.

## 2. Chạy lại đúng ba test còn lỗi

Giải nén OpenGuardKids-lab.zip vào thư mục ngắn, mới và ghi được của tài khoản chuẩn trong VM. Mở PowerShell thường ở thư mục chứa README.md. Bản lab mang nguyên ZIP bộ cài trong dist. Không cần pip cho bước này.

~~~powershell
.\scripts\check_lab_ipc.ps1
~~~

Nếu chính sách máy chặn file PS1, giữ nguyên chính sách. Có thể làm thủ công bằng PowerShell thường từ cùng thư mục.

~~~powershell
$zip = '.\dist\OpenGuardKids-win-x64.zip'
if ((Get-FileHash $zip).Hash -ne 'c9e412d88561a01fd559381e0e1ab4acfe1abff1fc5c82f497855ad9a2623ba3') { throw 'Wrong kit' }
$lab = Join-Path $env:TEMP ('OGK-' + [guid]::NewGuid())
Expand-Archive -LiteralPath $zip -DestinationPath $lab
$kit = Join-Path $lab 'OpenGuardKids-win-x64'
& "$kit\runtime\python.exe" -B -u .\scripts\diagnose_native_ipc.py | Tee-Object -FilePath "$lab\ipc.txt"
$LASTEXITCODE
$lab
~~~

Gửi ipc.txt sau khi che tên người dùng và đường dẫn cá nhân. Đối chiếu AppContainer 0, Elevated 0, Session trùng Console, AccessCheck allowed 1, default roundtrip OK, Ran 3 tests và OK. Nếu còn lỗi, dừng cài, giữ nguyên ACL và gửi cả traceback. Nếu đạt, chỉ xác nhận được IPC cùng tài khoản ngoài sandbox. Service SYSTEM và Tray chuẩn cần bước 3.

Trong PowerShell quản trị **của VM**, dùng bản lab tin cậy đã giải nén riêng bởi quản trị viên vào thư mục chỉ quản trị viên được sửa. Không nâng quyền chạy mã từ thư mục có thể bị tài khoản chuẩn sửa. Từ gốc bản lab đó chạy riêng bài ACL còn thiếu.

~~~powershell
Expand-Archive .\dist\OpenGuardKids-win-x64.zip -DestinationPath .\kit
$kit = (Resolve-Path .\kit\OpenGuardKids-win-x64).Path
& "$kit\runtime\python.exe" -B -m unittest discover -s tests/agent -p test_service_storage.py -k test_native_acl_creation_when_elevated -v
~~~

Yêu cầu Ran 1 test và OK, không SKIP. Bài này dùng thư mục tạm. Nếu lỗi, giữ log và dừng trước cài.

## 3. Cài đặt và thu minh chứng

Thực hiện mục 1 của [README](../../README.md) trên máy Server lab riêng. Mở /family bằng trình duyệt tin cậy chứng chỉ. Tạo tài khoản phụ huynh và hồ sơ thử. Trong VM quản trị, giữ cửa sổ PowerShell ở gốc lab, ghi trạng thái trước cài bằng hàm sau. Sau đăng xuất, mở lại cùng thư mục quản trị rồi dán lại hàm.

~~~powershell
function Save-OgkState([string]$Phase) {
    $dest = Join-Path (Get-Location) $Phase
    New-Item -ItemType Directory -Path $dest -ErrorAction Stop | Out-Null
    Get-DnsClientServerAddress | Sort-Object InterfaceIndex,AddressFamily |
        Select-Object InterfaceIndex,AddressFamily,@{n='DNS';e={$_.ServerAddresses -join ','}} |
        Export-Csv "$dest\dns.csv" -NoTypeInformation
    Get-CimInstance Win32_Service -Filter "Name='OpenGuardKidsAgent'" |
        Select-Object Name,State,StartName,StartMode | Out-File "$dest\service.txt"
    Get-ScheduledTask -TaskName 'OpenGuardKids-*' -ErrorAction SilentlyContinue |
        Select-Object TaskName,State | Out-File "$dest\tasks.txt"
    sc.exe qfailure OpenGuardKidsAgent | Out-File "$dest\recovery.txt"
}
Save-OgkState before
Get-NetIPConfiguration
& "$kit\Check.cmd"
~~~

Nếu đã thấy Service hoặc task cũ thì dừng và chọn VM sạch. Chạy Install.cmd từ thư mục kit\OpenGuardKids-win-x64 bằng quyền quản trị theo mục 2 README. Nhập đúng tài khoản chuẩn, HTTPS, pin, CA và khóa policy. Chỉ bật DNS trên adapter lab đã ghi lại upstream. Bấm **Tạo mã ghép máy trong 10 phút** ngay trước khi nhập mã, xác nhận đồng thuận. Không ghi hình lúc nhập bí mật. Đăng xuất rồi đăng nhập tài khoản chuẩn, chờ tác vụ sau 12 giây. Mở PowerShell quản trị riêng ở thư mục cũ, dán lại hàm và chạy Save-OgkState installed. Không khởi chạy Tray bằng quyền quản trị.

## 4. Trình tự demo và kiểm tra

Ghi video hai màn hình hoặc đặt đồng hồ chung trong khung hình. Đánh số tệp 01–13, ghi phiên bản Windows, giờ thao tác, giờ thấy kết quả và trạng thái trước/sau. Che thông tin riêng. Giữ hạn mức đủ dài và lịch mở khi kiểm tra các tính năng khác. Dành bài khóa ngoài lịch, quota ngắn và thử sự cố cho cuối phiên trước purge. Luôn giữ quyền truy cập console quản trị riêng.

1. Bấm **Tìm thiết bị vừa ghép** trong /family. So tên thiết bị với VM. Kiểm tra Service Running dưới LocalSystem, hai task, biểu tượng và thông báo Tray. Nhấp phải icon → **Mở**. Đối chiếu đồng hồ Tray với Dashboard.
2. Chọn trẻ và thiết bị, chỉnh quota và lịch → **Lưu thời gian và quy tắc**. Quay đến khi Tray đổi trong 60 giây. Dùng hồ sơ mới với 3 phút thực còn lại, ghi mốc cảnh báo 1 phút, ân hạn 60 giây và khóa thật. Dùng lượt dài hơn 10 phút để đo 10/5/1. Đặt một ô sắp tới ngoài lịch, đo từ ranh giới ô đã đồng bộ đến màn hình khóa ≤5 giây. Khôi phục lịch. Đo riêng 1 giờ hoạt động ±30 giây, nghỉ trên 5 phút và khóa để kiểm tra tạm dừng.
3. Dùng ứng dụng lab vô hại, không dùng thành phần Windows. Tạo luật chặn theo tên, lưu rồi mở. Quay tiến trình trong Task Manager, lý do và người đặt luật trên Tray. Bỏ luật tên, thử riêng SHA-256 lấy bằng Get-FileHash trên bản sao đã đổi tên. Kiểm tra số lần chặn rồi bỏ luật.
4. Chặn example.org, lưu và kiểm tra nslookup example.org cùng www.example.org qua DNS mặc định và trình duyệt. Ghi trạng thái Secure DNS, so với một miền trường được phép. Chạy hai lệnh nslookup trong README cho SafeSearch và DoH. Đối chiếu bộ mẫu DNS trong báo cáo, không suy rộng từ một miền. Bỏ luật.
5. Trên thiết bị phụ bấm **Khóa**, **Mở khóa**, **+15 phút**. Đo từng thao tác dưới 5 giây đến hiệu lực, kiểm tra mức tăng 900 giây. Đăng nhập lại Windows bằng tài khoản chuẩn sau khi gỡ hạn chế.
6. Trong Tray gửi xin thêm giờ và báo chặn nhầm qua **Gửi đến Ba/Mẹ**. Bấm **Tải yêu cầu và lịch sử** bên phụ huynh. Chấp thuận một yêu cầu và từ chối yêu cầu kia. Kiểm tra cả hai phản hồi trên Tray và số phút thay đổi.
7. Đặt Study không giới hạn, Game 45 phút → **Lưu ngân sách**. Chuyển qua lại hai app, chạy hai tiến trình cùng nhóm. So thời gian foreground với số dư nhóm và quota chung, kiểm tra khi nhóm hết giờ.
8. **Giao nhiệm vụ** thưởng 5 phút, đánh dấu xong từ Tray, duyệt và tải lại. So mức tăng đúng 300 giây một lần, Game không tăng. Kiểm lại sau bước 12.
9. Từ trình quản lý VM ngắt riêng cáp mạng ảo của máy trẻ trong 10 phút. Mở app bị chặn hai lần, ghi giờ. Nối lại, chờ đồng bộ, so số event với hai lần thao tác rồi tải lại để kiểm tra trùng.
10. Bấm **Báo cáo ngày**, **Báo cáo tuần**, **Nhật ký thay đổi**. Mở Child View từ Tray. Đối chiếu cùng khoảng ngày, top app/domain, chặn, yêu cầu, thay đổi luật. Thử /family trên điện thoại lab.
11. Sau khi lưu minh chứng, chọn đúng hồ sơ thử → **Xóa dữ liệu hoạt động** → **Kiểm tra tiến độ xóa**. So hai view và trạng thái hàng đợi. Tạo hoạt động mới, ngắt mạng VM, lặp lại và chờ pending hết khi nối lại. Xác nhận không tái xuất dữ liệu sau restart, pairing và receipt còn nguyên. Không kết luận xóa cục bộ nếu chỉ thấy báo cáo trống.
12. Dùng services.msc khởi động lại OpenGuardKidsAgent, khởi động lại Server bằng cùng store và khóa. Kiểm tra số dư, kết nối lại, không nhận thưởng lần hai. Thoát Tray có kiểm soát và xác nhận Agent dừng. Đăng nhập lại. Cấu hình qfailure chưa chứng minh phục hồi khi crash, cần thử riêng trên snapshot.
13. Chạy Uninstall.cmd của bản vừa cài bằng quản trị, gõ REMOVE rồi Enter để giữ dữ liệu ở câu hỏi ERASE. Chạy lại hàm và lệnh dưới đây từ thư mục quản trị cũ. Mở service.txt và tasks.txt để xác nhận không còn Service và task. Thu hồi thiết bị lab trên Dashboard. Nếu DNS lệch, giữ bản sao lưu, ngắt mạng VM và quay về snapshot. Lặp lại trên cả Windows 10 và 11 x64.

~~~powershell
Save-OgkState after
Compare-Object (Get-Content .\before\dns.csv) (Get-Content .\after\dns.csv)
~~~

## 5. Sửa staging tại repo gốc trên máy phát triển

Chỉ chạy từ repo gốc bằng PowerShell thường có quyền ghi Git. Đoạn này lưu bản vá staged cũ ngoài repo, sau đó stage toàn bộ phiên bản đã sửa của đúng một template. Tự dừng nếu hai phiên bản đã thay đổi. Không chạy trong thư mục ZIP.

~~~powershell
$f = 'server/ogk_server/templates/index.html'
if ((git rev-parse ":$f") -ne '3305ab291ef284b1bc276e7dcf7185be242e70f7') { throw 'Index changed' }
if ((git hash-object -- $f) -ne '05995958118add7fd9dde0b9ccbc4ab8a6c5a43e') { throw 'Working file changed' }
$backup = Join-Path $env:TEMP ("OGK-staged-" + [guid]::NewGuid() + ".patch")
git diff --cached --binary "--output=$backup" -- $f
if ($LASTEXITCODE -ne 0 -or !(Test-Path $backup) -or (Get-Item $backup).Length -eq 0) { throw 'Backup failed' }
Write-Host $backup
git add -- $f
if ($LASTEXITCODE -ne 0) { throw 'Stage failed' }
git diff --cached --check
if ($LASTEXITCODE -ne 0) { throw 'Check index' }
git diff --exit-code -- $f
git diff --cached --stat
~~~
