"""Tạo cấu hình lab cho tài khoản hiện tại, không cài hay khởi động Service."""

import argparse
import json
from pathlib import Path
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.ogk_agent.ipc.security import get_process_user_sid
from agent.ogk_agent.service.config import DEFAULT_CONFIG, load_service_config

parser = argparse.ArgumentParser()
parser.add_argument("--sid", help="SID tài khoản Tray; mặc định là tài khoản chạy lệnh này")
parser.add_argument("--force", action="store_true", help="Cho phép thay cấu hình cũ")
parser.add_argument("--check", action="store_true", help="Đọc và kiểm tra cấu hình hiện có")
args = parser.parse_args()
if args.check:
    current = load_service_config()
    print("Config OK:", DEFAULT_CONFIG)
    print("Tray account SID:", current["allowed_user_sid"])
    raise SystemExit(0)
if DEFAULT_CONFIG.exists() and not args.force:
    parser.error("Config already exists; use --force only if you intend to replace it")
config = json.loads((ROOT / "scripts" / "service-config.example.json").read_text(encoding="utf-8"))
config["allowed_user_sid"] = args.sid or get_process_user_sid()
import win32security
config["allowed_user_sid"] = win32security.ConvertSidToStringSid(
    win32security.ConvertStringSidToSid(config["allowed_user_sid"])
)
DEFAULT_CONFIG.parent.mkdir(parents=True, exist_ok=True)
DEFAULT_CONFIG.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
load_service_config()
print("Config:", DEFAULT_CONFIG)
print("Tray account SID:", config["allowed_user_sid"])
print("No Service installed. Set the real API URLs before end-to-end acceptance.")
