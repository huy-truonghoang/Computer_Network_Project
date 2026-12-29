"""SCM host và lệnh cài/gỡ cho Windows lab."""

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys
import threading

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import servicemanager
import win32service
import win32serviceutil

from agent.ogk_agent.service import console
from agent.ogk_agent.service.config import load_service_config, service_config_path
from agent.ogk_agent.service.storage_location import SERVICE_NAME, validate_cache_tree, validate_managed_config
from agent.ogk_agent.network.device_client import PAIRING_FILE
from agent.ogk_agent.dns.windows_config import restore_lease
from agent.ogk_agent.service.profile_erasure import JOURNAL, finish_erasure
from urllib.error import URLError


class OpenGuardAgentService(win32serviceutil.ServiceFramework):
    _svc_name_ = SERVICE_NAME
    _svc_display_name_ = "OpenGuard Kids Agent"
    _svc_description_ = "OpenGuard Kids Agent background service."
    # Chạy script bằng Python hiện tại, không phụ thuộc cwd của SCM.
    _exe_name_ = sys.executable
    _exe_args_ = f'"{Path(__file__).resolve()}"'

    def __init__(self, args):
        super().__init__(args)
        self._service_stopping = threading.Event()

    def SvcDoRun(self):
        handler = None
        try:
            source = service_config_path()
            validate_managed_config(source)
            config = load_service_config(source)
            folder = config["data_dir"]
            if not folder.is_absolute() or ".." in folder.parts:
                raise ValueError("Use an absolute, protected Service cache")
            validate_cache_tree(folder)
            dns = config.get("dns")
            if dns is not None and dns.manage_windows_dns:
                if dns.backup_dir is None or not dns.backup_dir.resolve().is_relative_to(folder.resolve()):
                    raise ValueError("DNS backups must be inside protected Agent storage")
            if config.get("installed"):
                os.environ["OGK_CERT_SHA256"] = config["cert_pin"]
                os.environ.pop("OGK_TLS_CA_FILE", None)
                if config.get("private_ca"):
                    os.environ["OGK_TLS_CA_FILE"] = str(folder / "ca.pem")
                if (folder / JOURNAL).exists():
                    self._finish_erasure(folder, dns)
                    return
                if not (folder / PAIRING_FILE).is_file():
                    servicemanager.LogInfoMsg("OpenGuard Kids has no active profile")
                    return
            handler = RotatingFileHandler(
                folder / "agent.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
            )
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            logging.getLogger().addHandler(handler)
            logging.info("Service starting; secure Pipe; target session=%s", config["allowed_session_id"])
            policy_key = None
            if config.get("installed"):
                import win32crypt
                policy_key = win32crypt.CryptUnprotectData(
                    (folder / "policy.dpapi").read_bytes(), None, None, None, 1
                )[1]
            if not (folder / PAIRING_FILE).exists():
                if any(config.get(key) for key in ("heartbeat_url", "policy_url", "api_access_token")):
                    raise ValueError("Enroll the device to replace the legacy URL/token configuration")
                logging.warning("Device is unpaired; starting with demo Policy")
            console.run_agent(
                use_tray_activity=True, secure_pipe=True,
                allowed_user_sid=config["allowed_user_sid"],
                allowed_session_id=config["allowed_session_id"], data_dir=folder,
                dns_config=config.get("dns"), check_profile_erasure=bool(config.get("installed")),
                **({"policy_key": policy_key} if policy_key is not None else {}),
            )
        except Exception:
            logging.exception("Service startup/runtime failed")
            servicemanager.LogErrorMsg("OpenGuard Agent failed; check config and agent.log")
            raise
        finally:
            if handler is not None:
                logging.getLogger().removeHandler(handler)
                handler.close()

        if config.get("installed") and (folder / JOURNAL).exists():
            self._finish_erasure(folder, dns)

    def _finish_erasure(self, folder, dns):
        def restore_dns():
            if dns is not None and dns.manage_windows_dns:
                restore_lease(dns.backup_dir)

        while not self._service_stopping.is_set():
            try:
                finish_erasure(folder, restore_dns=restore_dns)
                return
            except URLError as error:
                if hasattr(error, "close"):
                    error.close()
                self._service_stopping.wait(15)

    def SvcStop(self):
        self._service_stopping.set()
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING, waitHint=15000)
        console.request_stop()


def configure_recovery(_options=None, *, name=SERVICE_NAME, delay_ms=60000):
    """Restart twice on process crashes, never restart a clean Tray-loss stop."""
    manager = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
    try:
        rights = win32service.SERVICE_CHANGE_CONFIG | win32service.SERVICE_START | win32service.SERVICE_QUERY_CONFIG
        service = win32service.OpenService(manager, name, rights)
        try:
            actions = [(win32service.SC_ACTION_RESTART, delay_ms)] * 2 + [(win32service.SC_ACTION_NONE, 0)]
            level = win32service.SERVICE_CONFIG_FAILURE_ACTIONS
            win32service.ChangeServiceConfig2(
                service,
                level,
                {"ResetPeriod": 86400, "RebootMsg": "", "Command": "", "Actions": tuple(actions)},
            )
            win32service.ChangeServiceConfig2(service, win32service.SERVICE_CONFIG_FAILURE_ACTIONS_FLAG, True)
            actual = win32service.QueryServiceConfig2(service, level)
            enabled = win32service.QueryServiceConfig2(service, win32service.SERVICE_CONFIG_FAILURE_ACTIONS_FLAG)
            if not enabled or list(map(tuple, actual["Actions"])) != actions or actual["ResetPeriod"] != 86400:
                raise RuntimeError("SCM did not retain Agent recovery settings")
        finally:
            win32service.CloseServiceHandle(service)
    finally:
        win32service.CloseServiceHandle(manager)


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] in ("-h", "--help"):
        print("Usage: windows_service.py install|start|stop|restart|remove|debug|recovery")
        print("Prepare config first: python scripts/configure_t04.py")
        print("Service control commands require an Administrator terminal on the lab machine.")
    elif sys.argv[1:] == ["recovery"]:
        configure_recovery()
    elif len(sys.argv) == 1:
        os.environ["OGK_REQUIRE_TLS"] = "1"
        # SCM gọi script không có subcommand.
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(OpenGuardAgentService)
        servicemanager.StartServiceCtrlDispatcher()
    else:
        sys.exit(win32serviceutil.HandleCommandLine(OpenGuardAgentService, customOptionHandler=configure_recovery))
