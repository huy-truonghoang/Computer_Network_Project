# Hướng dẫn cấu hình TLS 1.2+ cho Server lab

## 1. Tạo chứng chỉ TLS lab (SAN cho `localhost`, `127.0.0.1` và IP LAN)

Chạy script (tự động nhận diện IP LAN hiện tại hoặc truyền `--lan-ip`):

```powershell
python scripts/generate_lab_tls_cert.py
```

Hoặc chỉ định rõ IP LAN của máy chạy Server:

```powershell
python scripts/generate_lab_tls_cert.py --lan-ip 192.168.1.50
```

Chứng chỉ và khóa bí mật được tạo tại `server/certs/server.crt` và `server/certs/server.key` (đã được `.gitignore` loại trừ khỏi Git).

## 2. Chạy OGK Server với HTTPS (`https://`) và WSS (`wss://`) trên TLS 1.2+

Đặt các biến môi trường bắt buộc rồi chạy:

```powershell
$env:DEVICE_JWT_SECRET = "<random-secret-1>"
$env:POLICY_HMAC_SECRET = "<random-secret-2>"
$env:COMMAND_HMAC_MASTER_KEY = "<64-hex-chars-32-byte-key>"
$env:SERVER_AES_GCM_KEY = "<64-hex-chars-or-32-byte-key>"
python scripts/run_server_tls.py --host 0.0.0.0 --port 8443
```

Script `run_server_tls.py` tự động:
- Nạp `server/certs/server.crt` và `server/certs/server.key`.
- Ép `ssl.minimum_version = ssl.TLSVersion.TLSv1_2` (chặn TLS 1.0/1.1, cho phép TLS 1.2 và TLS 1.3).
- Đặt `COOKIE_SECURE=true` mặc định khi chạy qua HTTPS.

## 3. Kết nối từ Agent / Dashboard

- Base HTTP URL: `https://<LAN-IP>:8443` (hoặc `https://127.0.0.1:8443`)
- WebSocket URL: `wss://<LAN-IP>:8443/ws/device`
- Trên máy lab chạy Agent, cấu hình CA và certificate pin SHA-256 (in ra ở dòng `OGK_CERT_SHA256` khi chạy `generate_lab_tls_cert.py`; không tắt verify TLS trên môi trường thật):

```powershell
$env:OGK_TLS_CA_FILE = "<duong-dan>\server\certs\server.crt"
$env:OGK_CERT_SHA256 = "<64-hex-sha256-tu-generate_lab_tls_cert>"
$env:OGK_POLICY_HMAC_SECRET = $env:POLICY_HMAC_SECRET
```
