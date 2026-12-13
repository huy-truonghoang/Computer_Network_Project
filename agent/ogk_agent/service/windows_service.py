"""SCM host và lệnh cài/gỡ cho Windows lab."""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import servicemanager
import win32service
import win32serviceutil

from agent.ogk_agent.service import console
from agent.ogk_agent.service.config import load_service_config
from agent.ogk_agent.service.storage_location import SERVICE_NAME, program_data_dir, validate_managed_storage
from agent.ogk_agent.network.device_client import PAIRING_FILE


class OpenGuardAgentService(win32serviceutil.ServiceFramework):
    _svc_name_ = SERVICE_NAME
    _svc_display_name_ = "OpenGuard Kids Agent"
    _svc_description_ = "OpenGuard Kids Agent background service."
    # Chạy script bằng Python hiện tại, không phụ thuộc cwd của SCM.
    _exe_name_ = sys.executable
    _exe_args_ = f'"{Path(__file__).resolve()}"'

    def SvcDoRun(self):
        handler = None
        try:
            config = load_service_config()
            folder = config["data_dir"]
            managed = program_data_dir()
            if folder.resolve().is_relative_to(managed.resolve()):
                validate_managed_storage(managed)
                dns = config.get("dns")
                if dns is not None and dns.manage_windows_dns:
                    if dns.backup_dir is None or not dns.backup_dir.is_relative_to(managed.resolve()):
                        raise ValueError("Managed DNS backups must be inside OpenGuardKids storage")
            folder.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                folder / "agent.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
            )
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            logging.getLogger().addHandler(handler)
            logging.info("Service starting; secure Pipe; target session=%s", config["allowed_session_id"])
            if not (folder / PAIRING_FILE).exists():
                if any(config.get(key) for key in ("heartbeat_url", "policy_url", "api_access_token")):
                    raise ValueError("Enroll the device to replace the legacy URL/token configuration")
                logging.warning("Device is unpaired; starting with demo Policy")
            console.run_agent(
                use_tray_activity=True, secure_pipe=True,
                allowed_user_sid=config["allowed_user_sid"],
                allowed_session_id=config["allowed_session_id"], data_dir=folder,
                dns_config=config.get("dns"),
            )
        except Exception:
            logging.exception("Service startup/runtime failed")
            servicemanager.LogErrorMsg("OpenGuard Agent failed; check config and agent.log")
            raise
        finally:
            if handler is not None:
                logging.getLogger().removeHandler(handler)
                handler.close()

    def SvcStop(self):
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING, waitHint=15000)
        console.request_stop()


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] in ("-h", "--help"):
        print("Usage: windows_service.py install|start|stop|restart|remove|debug")
        print("Prepare config first: python scripts/configure_t04.py")
        print("Service control commands require an Administrator terminal on the lab machine.")
    elif len(sys.argv) == 1:
        # SCM gọi script không có subcommand.
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(OpenGuardAgentService)
        servicemanager.StartServiceCtrlDispatcher()
    else:
        win32serviceutil.HandleCommandLine(OpenGuardAgentService)
