"""T13 native lab launcher. Use --vm only on a disposable, locally controlled Windows VM."""
import argparse
from contextlib import ExitStack
from datetime import datetime
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PY = sys.executable


def wait_for(predicate, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(.2)
    raise TimeoutError(f"Timeout after {timeout}s")


def host(name):
    """An isolated instance of the actual Service. The lab never uses the installed Agent."""
    import servicemanager
    os.environ["OGK_SERVICE_CONFIG"] = str(ROOT.parent / "service_config.json")
    os.environ["OGK_PIPE_NAME"] = r"\\.\pipe" + "\\" + name
    os.environ["OGK_REQUIRE_TLS"] = "1"
    from agent.ogk_agent.service.config import load_service_config
    from agent.ogk_agent.service.windows_service import OpenGuardAgentService
    if ROOT.parent.name != name or not name.startswith("OGK-T13-"):
        raise RuntimeError("Not a disposable T13 service")
    check_lab_config(ROOT.parent, load_service_config())
    OpenGuardAgentService._svc_name_ = name
    servicemanager.Initialize()
    servicemanager.PrepareToHostSingle(OpenGuardAgentService)
    servicemanager.StartServiceCtrlDispatcher()


def check_lab_config(folder, config):
    if (config["data_dir"] != folder or config["dns"].enabled
            or (folder / "device-pairing.dpapi").exists()):
        raise RuntimeError("Refusing to start outside the unpaired isolated cache")


def probe(path):
    import win32api
    import win32security as sec
    import win32con
    token = sec.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    groups = sec.GetTokenInformation(token, sec.TokenGroups)
    if any(sec.ConvertSidToStringSid(sid) == "S-1-5-32-544" for sid, _ in groups):
        raise RuntimeError("Use a genuine standard user, not a filtered administrator")
    if path.parent != Path(os.environ["ProgramData"]) or not path.name.startswith("OGK-T13-"):
        raise ValueError("Expected a disposable lab directory")
    for filename in ("agent.db", "service_config.json"):
        try:
            with (path / filename).open("r+b"):
                raise RuntimeError("Unexpected write access")
        except PermissionError as e:
            if e.winerror != 5:
                raise
            print(filename, "expected denial actual WinError 5 PASS")


def scm_lab(folder, name, out, check_user):
    import win32service as scm
    import win32serviceutil
    import pystray
    from agent.ogk_agent.service.windows_service import configure_recovery
    from agent.ogk_agent.tray import activity
    from agent.ogk_agent.ipc.client import LOCAL_PIPE_PREFIX
    code = folder / "code"
    # Only the protected snapshot is used by the disposable service.
    for package in ("agent", "contracts"):
        for src in (ROOT / package).rglob("*.py"):
            target = code / src.relative_to(ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)
    launcher = code / "scripts" / "verify_t13.py"
    launcher.parent.mkdir()
    shutil.copyfile(__file__, launcher)
    dataset = Path("data/classification/domains_classification.json")
    (code / dataset).parent.mkdir(parents=True)
    shutil.copyfile(ROOT / dataset, code / dataset)
    from agent.ogk_agent.service import storage_location as storage
    for path in storage._manifest(folder):
        storage._set_admin_owner(path)
    storage.validate_cache_tree(folder)
    command = subprocess.list2cmdline([PY, "-I", "-B", str(launcher), "--host", name])
    activity.PIPE_NAME = LOCAL_PIPE_PREFIX + name
    icon = pystray.Icon(name, activity.make_icon_image(), "T13 lab only")
    ready = threading.Event()
    poller = activity.AgentPoller(ready)
    poller.icon_present = lambda: activity.icon_registered(icon)

    def setup(tray):
        tray.visible = True
        ready.set()

    with ExitStack() as stack:
        manager = scm.OpenSCManager(None, None, scm.SC_MANAGER_CREATE_SERVICE)
        stack.callback(scm.CloseServiceHandle, manager)
        service = scm.CreateService(manager, name, name, scm.SERVICE_ALL_ACCESS, scm.SERVICE_WIN32_OWN_PROCESS,
                                    scm.SERVICE_DEMAND_START, scm.SERVICE_ERROR_NORMAL, command,
                                    None, 0, None, None, None)
        stack.callback(scm.CloseServiceHandle, service)
        stack.callback(scm.DeleteService, service)
        configure_recovery(name=name, delay_ms=5000)
        print("SCM actions", scm.QueryServiceConfig2(service, scm.SERVICE_CONFIG_FAILURE_ACTIONS))
        icon.run_detached(setup=setup)
        stack.callback(icon.stop)
        wait_for(lambda: ready.is_set() and activity.icon_registered(icon), 8)
        poller.start()
        stack.callback(poller.stop)

        def state():
            return scm.QueryServiceStatusEx(service)

        def running():
            status, _ = poller.latest()
            return (state()["CurrentState"] == scm.SERVICE_RUNNING and status and status.get("ok")
                    and status["data"].get("tray_report_ready"))

        def stopped():
            return state()["CurrentState"] == scm.SERVICE_STOPPED

        try:
            scm.StartService(service, None)
            wait_for(running, 18)
            for attempt in (1, 2):
                import psutil
                pid = state()["ProcessId"]
                child = psutil.Process(pid)
                if child.cmdline()[-2:] != ["--host", name] or str(launcher) not in child.cmdline():
                    raise RuntimeError("Refusing to crash a process outside this lab")
                child.terminate()
                child.wait(10)
                start = time.monotonic()
                wait_for(lambda: state()["ProcessId"] not in (0, pid) and running(), 25)
                time.sleep(2.5)
                if not running():
                    raise RuntimeError("No fresh Tray report after restart")
                print("Recovery", attempt, "PASS", pid, "->", state()["ProcessId"],
                      "verified after", round(time.monotonic()-start, 2), "s")
            icon.visible = False
            start = time.monotonic()
            wait_for(stopped, 15)
            elapsed = time.monotonic() - start
            time.sleep(7)
            if not stopped() or not 3 <= elapsed <= 12:
                raise RuntimeError("Unexpected Tray-loss stop/restart")
            log = (folder / "agent.log").read_text("utf8")
            if "activity report stale" not in log:
                raise RuntimeError("No Tray-loss reason in Service log")
            print("Tray lost PASS stop", round(elapsed, 2), "s; no restart after 7s")
            if check_user:
                if not (folder / "agent.db").is_file():
                    raise RuntimeError("No Agent cache for probe")
                print("Run in a separate STANDARD Windows account from this checkout:")
                print(f'python scripts/verify_t13.py --probe-cache "{folder}"')
                input("Save that terminal output before pressing Enter here. ")
                print("ACL verdict is in the standard-user terminal only.")
        finally:
            if not stopped():
                if state()["CurrentState"] != scm.SERVICE_STOP_PENDING:
                    win32serviceutil.StopService(name)
                wait_for(stopped, 25)
            log = folder / "agent.log"
            if log.exists():
                shutil.copyfile(log, out / "lab-agent.log")


def dns_rollback(adapter, folder):
    from agent.ogk_agent.dns.windows_config import WindowsDnsLease, restore_lease
    from agent.ogk_agent.dns.transport import DnsServerGroup
    from t13_lab import upstream_answer

    def snapshot():
        # Only an explicitly selected, non-default-route virtual interface in a VM.
        script = f"""$ErrorActionPreference='Stop'
        $a=Get-NetAdapter -InterfaceIndex {adapter}
        if ($a.HardwareInterface -or (Get-NetRoute -InterfaceIndex {adapter} |
            Where-Object {{$_.DestinationPrefix -in @('0.0.0.0/0','::/0')}})) {{throw 'Not an isolated NIC'}}
        Get-DnsClientServerAddress -InterfaceIndex {adapter} |
            Sort-Object AddressFamily | Select-Object AddressFamily,ServerAddresses | ConvertTo-Json -Compress"""
        return subprocess.check_output(["powershell.exe", "-NoProfile", "-Command", script], text=True).strip()

    before = snapshot()
    if "127.0.0.1" in before or '"::1"' in before:
        raise RuntimeError("Adapter already points to loopback")
    servers = DnsServerGroup(53, upstream_answer, ipv6=True)
    servers.start()
    lease = WindowsDnsLease(adapter, folder)
    try:
        lease.start()
        if "127.0.0.1" not in snapshot():
            raise RuntimeError("DNS was not applied")
        # Simulate abrupt parent closure of stdin, leaving the actual watchdog running.
        child = lease._watchdog
        child.stdin.close()
        if child.wait(120) != 0 or (folder / "active.json").exists() or before != snapshot():
            raise RuntimeError("Watchdog did not restore baseline")
        print("DNS watchdog EOF PASS; IPv4/IPv6 baseline restored")
    finally:
        try:
            if (folder / "active.json").exists():
                restore_lease(folder, lease.lease_id)
            if snapshot() != before:
                raise RuntimeError(f"DNS differs; inspect backup in {folder}")
        finally:
            servers.close()


def native(args, out):
    import win32security as sec
    from agent.ogk_agent.ipc.security import get_process_user_sid
    from agent.ogk_agent.service import storage_location as storage
    if not sec.CheckTokenMembership(None, sec.ConvertStringSidToSid(storage.ADMIN_SID)):
        raise PermissionError("Administrator required on a disposable VM")
    if not any(Path(PY).resolve().is_relative_to(Path(os.environ[k]).resolve())
               for k in ("ProgramFiles", "ProgramFiles(x86)") if k in os.environ):
        raise PermissionError("Use a trusted machine-wide Python installation for the SYSTEM lab")
    name = "OGK-T13-" + uuid4().hex
    folder = Path(os.environ["ProgramData"]) / name
    from agent.ogk_agent.service.config import load_service_config
    storage.provision_managed_storage(folder, {"allowed_user_sid": get_process_user_sid(), "data_dir": str(folder)})
    try:
        check_lab_config(folder, load_service_config(folder / storage.CONFIG_NAME))
        scm_lab(folder, name, out, args.check_user)
    finally:
        storage.validate_managed_storage(folder)
        if folder.name == name and folder.parent == Path(os.environ["ProgramData"]):
            shutil.rmtree(folder)
    if args.adapter:
        dns_rollback(args.adapter, out / "dns-backup")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--vm", action="store_true", help="Disposable VM only: temporary SCM service and Tray")
    parser.add_argument("--check-user", action="store_true")
    parser.add_argument("--adapter", type=int, help="Optional dedicated lab virtual adapter for DNS rollback")
    parser.add_argument("--quota", action="store_true", help="Measure 3600 real seconds")
    parser.add_argument("--host", help=argparse.SUPPRESS)
    parser.add_argument("--probe-cache", type=Path)
    args = parser.parse_args()
    if args.host:
        host(args.host)
        return
    if args.probe_cache:
        probe(args.probe_cache)
        return
    if (args.check_user or args.adapter is not None) and not args.vm:
        parser.error("--check-user and --adapter require --vm")
    if args.adapter is not None and args.adapter <= 0:
        parser.error("Expected a positive virtual NIC index")
    os.chdir(ROOT)
    out = Path(tempfile.mkdtemp(prefix="OGK-T13-results-"))
    print("Logs:", out, flush=True)
    if args.vm:
        print("VM lab includes two controlled crashes of a unique temporary service.", flush=True)
    failures = []
    env = dict(os.environ, PYTHONUTF8="1", OGK_RUN_NATIVE_TESTS="1", PYTHONDONTWRITEBYTECODE="1")
    for key in ("OGK_REQUIRE_TLS", "OGK_CERT_SHA256", "OGK_TLS_CA_FILE", "OGK_SERVICE_CONFIG"):
        env.pop(key, None)

    def run(label, *cmd):
        with (out / f"{label}.log").open("w", encoding="utf8") as log:
            print(datetime.now().isoformat(), label, file=log, flush=True)
            result = subprocess.run([PY, *cmd], stdout=log, stderr=subprocess.STDOUT, env=env)
        content = (out / f"{label}.log").read_text("utf8", errors="replace")
        verdict = "FAIL" if result.returncode else "SKIP" if "skipped=" in content else "PASS"
        print(label, verdict, flush=True)
        if verdict != "PASS":
            failures.append(label)

    for family, pattern in (("agent", "test_secure_pipe_native.py"), ("agent", "test_service_storage.py"),
                            ("agent", "test_t04_rules_and_config.py"), ("agent", "test_tray_readiness.py"),
                            ("agent", "test_policy_expiry.py"),
                            ("agent", "test_ws_client.py"), ("agent", "test_t07_runtime.py"),
                            ("integration", "test_t07_emergency_commands.py")):
        run(pattern[:-3], "-m", "unittest", "discover", "-s", "tests/" + family, "-p", pattern, "-v")
    for mode in ("dns", "tray-loss"):
        run(mode, "scripts/t13_lab.py", mode)
    if args.vm:
        from contextlib import redirect_stdout
        import traceback
        with (out / "native.log").open("w", encoding="utf8") as log:
            class Tee:
                def write(self, text):
                    sys.__stdout__.write(text)
                    log.write(text)
                def flush(self):
                    sys.__stdout__.flush()
                    log.flush()
            with redirect_stdout(Tee()):
                try:
                    native(args, out)
                except Exception:
                    traceback.print_exc(file=log)
                    failures.append("native")
                    print("Native lab failed. Inspect native.log and DNS backup before continuing.")
                    raise
    if args.quota:
        print("Starting 3600s. Use this session normally, record active time on a stopwatch.", flush=True)
        run("quota", "scripts/t13_lab.py", "quota")
    print("Review logs for manual/omitted tests. Failed or skipped:", failures)
    sys.exit(int(bool(failures)))


if __name__ == "__main__":
    main()
