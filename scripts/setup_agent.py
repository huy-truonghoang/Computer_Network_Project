"""Provision a fresh installed Agent. Called by the Windows installer only."""
import os
import socket
import sys
import time
from getpass import getpass
from pathlib import Path
from uuid import uuid4

import win32crypt

from agent.ogk_agent.dns.windows_config import restore_lease
from agent.ogk_agent.network.device_client import DeviceClient, PAIRING_FILE, enroll, server_origin
from agent.ogk_agent.network.tls import transport_context
from agent.ogk_agent.policy.expiry import PolicyConfirmation
from agent.ogk_agent.service.config import normalize_service_config
from agent.ogk_agent.service.storage_location import (
    program_data_dir, protect_config_file, provision_managed_storage, validate_cache_tree,
    require_service_stopped, _set_admin_owner,
)
from agent.ogk_agent.storage.counter_store import CounterStore


def seal(path, raw):
    # Machine scope bridges elevated installer -> LocalSystem. The directory
    # and each file must be accessible exclusively to Administrators and SYSTEM.
    encrypted = win32crypt.CryptProtectData(raw, "OpenGuard Kids", None, None, None, 1 | 4)
    tmp = path.with_suffix(".new")
    with tmp.open("xb") as stream:
        stream.write(encrypted)
    protect_config_file(tmp)
    tmp.replace(path)


def setup(folder, sid):
    if folder.exists():
        raise FileExistsError("Existing Agent data. Refusing to replace enrollment.")
    origin = server_origin(input("HTTPS Server URL: ").strip())
    os.environ["OGK_REQUIRE_TLS"] = "1"
    os.environ["OGK_CERT_SHA256"] = input("Server certificate SHA-256 (64 hex): ").strip()
    ca = input("CA certificate PEM file (blank for Windows trust): ").strip().strip('"')
    if ca:
        os.environ["OGK_TLS_CA_FILE"] = ca
    else:
        os.environ.pop("OGK_TLS_CA_FILE", None)
    transport_context(origin)
    secret = getpass("Server POLICY_HMAC_SECRET (hidden): ")
    if not secret.strip() or len(secret.encode()) < 32:
        raise ValueError("POLICY_HMAC_SECRET is required (at least 32 UTF-8 bytes)")
    config = dict(allowed_user_sid=sid, data_dir=str(folder), installed=True,
                  cert_pin=os.environ["OGK_CERT_SHA256"], private_ca=bool(ca))
    if input("Manage Windows DNS on this test machine? Type DNS to enable: ") == "DNS":
        config["dns"] = dict(enabled=True, manage_windows_dns=True, ipv6=True, port=53,
                             interface_index=int(input("Adapter index: ")),
                             upstream=input("Original upstream DNS IP: ").strip())
    if "dns" in config:
        import subprocess
        from uuid import UUID
        index = config["dns"]["interface_index"]
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        output = subprocess.check_output([powershell, "-NoProfile", "-NonInteractive", "-Command",
            f"[string](Get-NetAdapter -InterfaceIndex {index} -ErrorAction Stop).InterfaceGuid"], timeout=20, text=True)
        config["dns"]["interface_guid"] = str(UUID(output.strip()))
    normalize_service_config(config)
    code = getpass("Enrollment code: ").strip().upper()
    if input("Confirm authorized installation and parental consent (YES): ") != "YES":
        raise ValueError("Installation cancelled")
    provision_managed_storage(folder, config)
    if ca:
        target = folder / "ca.pem"
        target.write_bytes(Path(ca).read_bytes())
        protect_config_file(target)
        os.environ["OGK_TLS_CA_FILE"] = str(target)
    fingerprint = uuid4().hex
    fp = folder / "device-fingerprint"
    fp.write_text(fingerprint, encoding="ascii")
    protect_config_file(fp)
    seal(folder / "policy.dpapi", secret.encode())
    enroll(folder, origin, code, socket.gethostname()[:100], fingerprint)
    pairing = folder / PAIRING_FILE
    protect_config_file(pairing)
    device = DeviceClient.load(folder, secret.encode())
    if not device or not device.command_key:
        raise ValueError("Server must issue a command signing key")
    policy = device.request("/devices/policy")
    try:
        device.verify_policy(policy)
    except ValueError as error:
        raise ValueError("Policy verification failed. Check POLICY_HMAC_SECRET and the signed Server policy.") from error
    # Prepare the first verified policy before any enforcement. Do not start
    # the service with demo defaults or an unconfirmed quota.
    cache = CounterStore(folder / "enrolled" / device.storage_scope / "agent.db")
    now = time.time()
    cache.save_policy(policy, confirmation=PolicyConfirmation(now, now))
    for entry in (folder / "enrolled").rglob("*"):
        _set_admin_owner(entry)
    _set_admin_owner(folder / "enrolled")
    raw = win32crypt.CryptUnprotectData(pairing.read_bytes(), None, None, None, 1)[1]
    seal(pairing, raw)
    validate_cache_tree(folder)
    print("Verified device", device.device_id, "policy version", policy["version"])


def check():
    import tkinter as tk
    from agent.ogk_agent.tray.tray_ui_custom import OpenGuardTrayUI
    from agent.ogk_agent.service.windows_service import OpenGuardAgentService
    from agent.ogk_agent.dns.domain_rules import DATASET_PATH, load_rules, dns_event_subject
    from agent.ogk_agent.network.ws_client import DeviceWebSocketClient
    from agent.ogk_agent.ipc.app_budget import foreground_sample
    from agent.ogk_agent.dns.windows_config import SCRIPT
    if not SCRIPT.is_file() or not load_rules(DATASET_PATH) or dns_event_subject("www.example.com") != "example.com":
        raise RuntimeError("Missing DNS resources")
    root = tk.Tk()
    root.withdraw()
    try:
        ui = OpenGuardTrayUI(root)
        root.update_idletasks()
        if not ui.page_more.winfo_exists():
            raise RuntimeError("Tray unavailable")
    finally:
        root.destroy()
    print("OK: isolated runtime, Service imports, TLS, SQLite, DNS dataset, Tk Tray")


if __name__ == "__main__":
    if sys.argv[1:] == ["check"]:
        check()
    elif sys.argv[1:] == ["restore"]:
        require_service_stopped()
        data = program_data_dir()
        validate_cache_tree(data)
        restore_lease(data / "dns-runtime")
    elif len(sys.argv) == 3 and sys.argv[1] == "install":
        setup(program_data_dir(), sys.argv[2])
    else:
        sys.exit("Use the Windows installer.")
