import logging
import threading
import time
import json
import sys
import os
import math
from copy import deepcopy
from uuid import uuid4
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict
from http.client import HTTPException
from urllib.error import HTTPError
from agent.ogk_agent.network.command_processor import CommandConsumer, CommandHandler, CommandProcessor
from agent.ogk_agent.network.device_client import DeviceClient
from agent.ogk_agent.policy.demo_policy import (get_demo_policy,get_updated_demo_policy,)
from agent.ogk_agent.policy.validation import validate_policy_data
from agent.ogk_agent.storage.counter_store import CounterStore, EmergencyState
from agent.ogk_agent.service.workstation import lock_workstation, configure_locking
from agent.ogk_agent.time_tracking.session import is_session_locked
from agent.ogk_agent.time_tracking.idle import get_idle_seconds
from agent.ogk_agent.time_tracking.tray_readiness import can_use_tray_report
from agent.ogk_agent.time_tracking.schedule import WeeklySchedule
from agent.ogk_agent.time_tracking.grace import GracePeriod
from agent.ogk_agent.time_tracking.warnings import WarningTracker
from agent.ogk_agent.time_tracking.counter import TimeCounter
from multiprocessing.connection import Listener
from agent.ogk_agent.ipc.client import PIPE_NAME, connect_pipe
from agent.ogk_agent.ipc.server import SecurePipeListener
from agent.ogk_agent.ipc.security import get_process_user_sid
if TYPE_CHECKING:
    from agent.ogk_agent.app_control.controller import AppController
    from agent.ogk_agent.dns.runtime import DnsRuntime, DnsSettings


class ActivityStatus(TypedDict):
    idle_seconds: float
    is_idle: bool
    is_locked: bool


class TrayActivity(TypedDict):
    idle_seconds: float
    is_locked: bool
    icon_ready: bool
    received_at: float


class NetworkStatus(TypedDict):
    websocket: str
    heartbeat: str
# đặt mức logs  thời gian + mức  độ + nội dung
logging.basicConfig(
    level=logging.INFO,
    format= "%(asctime)s %(levelname)s %(message)s",
)
active_policy: dict
policy_content: dict
counter_store: CounterStore
counter: TimeCounter
grace_period: GracePeriod
warning_tracker: WarningTracker
weekly_schedule: WeeklySchedule
time_status: dict[str, str | None]
emergency_status: dict[str, bool] = {"locked": False, "pending_os_lock": False}
warning_state: dict[str, str | int | None]
IDLE_TIMEOUT_SECONDS: int
activity_status: ActivityStatus
tray_activity: TrayActivity | None = None
app_controller: "AppController | None" = None
dns_runtime: "DnsRuntime | None" = None
network_status: NetworkStatus = {"websocket": "not_started", "heartbeat": "not_started"}


def initialize_state(data_dir: Path | None = None, device: DeviceClient | None = None) -> None:
    # Chỉ khởi tạo DB khi Start; giữ nguyên logic quota và phục hồi đã học.
    global active_policy, policy_content, counter_store, counter, grace_period
    global warning_tracker, weekly_schedule, time_status, warning_state
    global IDLE_TIMEOUT_SECONDS, activity_status, tray_activity, pending_policy, enrolled_device
    global emergency_status
    enrolled_device = device
    folder = data_dir if data_dir is not None else DEFAULT_DATA_DIR
    if device is not None:
        folder = folder / "enrolled" / device.storage_scope
    counter_store = CounterStore(folder / "agent.db")
    demo_policy = get_demo_policy()
    saved_policy = counter_store.load_policy()
    if device is not None:
        if saved_policy is None:
            candidate = {**demo_policy, "child_id": device.child_id}
        else:
            candidate = device.verify_policy(saved_policy)
            candidate["server_policy"] = saved_policy
    else:
        candidate = saved_policy if saved_policy is not None else demo_policy
        if (type(candidate.get("child_id")) is not int
                or candidate["child_id"] != demo_policy["child_id"]):
            raise ValueError("Cached Policy child does not match")
        if saved_policy is None:
            counter_store.save_policy(candidate)
    validate_policy_data(candidate)
    active_policy = candidate
    policy_content = active_policy["content"]
    counter = TimeCounter(
        weekday_seconds=policy_content["weekday_seconds"],
        weekend_seconds=policy_content["weekend_seconds"],
        start_day=datetime.now().date(),
    )
    grace_period=GracePeriod(duration_seconds=policy_content["grace_seconds"])
    saved_state = counter_store.load()
    saved_emergency = counter_store.load_emergency_state(counter.current_day)

    if saved_state is not None:
        saved_day, saved_used, saved_grace = saved_state

        # Phục hồi quota trước để biết đã hết ngân sách của ngày này chưa.
        counter.restore(
            saved_day=saved_day,
            used_seconds=saved_used,
            bonus_seconds=float(saved_emergency["bonus_seconds"]),
        )

        # Chỉ phục hồi ân hạn thuộc ngày Counter đang theo dõi.
        if saved_day == counter.current_day:
            grace_period.restore(
                saved_state=saved_grace,
                quota_exhausted=counter.exhausted,
                monotonic_now=time.monotonic(),
                unix_now=time.time(),
            )
    if float(saved_emergency["bonus_seconds"]) > 0:
        counter.set_bonus_seconds(counter.current_day, float(saved_emergency["bonus_seconds"]))

    warning_tracker = WarningTracker()
    weekly_schedule= WeeklySchedule(policy_content["schedule"])
    emergency_status = {
        "locked": bool(saved_emergency["emergency_locked"]),
        "pending_os_lock": bool(saved_emergency["pending_os_lock"]),
    }

    if emergency_status["locked"]:
        time_status = {"state": "blocked", "blocked_reason": "emergency_lock"}
    else:
        time_status = {
            # IPC phản ánh đúng trạng thái đã phục hồi ngay từ lúc khởi động.
            "state": grace_period.state,
            "blocked_reason": (
                "quota_exhausted" if grace_period.state == "blocked" else None
            ),
        }
    warning_state = {
        "id": None,
        "minutes": None,
    }
    IDLE_TIMEOUT_SECONDS= policy_content["idle_timeout_seconds"] # ngưỡng khi không hoạt động
    # counter cập nhật, IPC đọc dưới cùng state_lock
    activity_status ={
        "idle_seconds":0.0,
        "is_idle":False,
        "is_locked":False,
    }
    tray_activity = None
    pending_policy = None
def update_tray_activity(activity:object)->bool:
    global tray_activity
    if not isinstance(activity, dict):
        return False
    idle_seconds= activity.get("idle_seconds")
    is_locked=activity.get("is_locked")
    icon_ready = activity.get("icon_ready")
    if isinstance(idle_seconds, bool):
        return False
    if not isinstance(idle_seconds, (int, float)):
        return False
    if not isinstance(is_locked, bool):
        return False
    if not isinstance(icon_ready, bool):
        return False
    try:
        idle_seconds=float(idle_seconds)
    except OverflowError:
        return False
    if not math.isfinite(idle_seconds) or idle_seconds <0:
        return False
    with state_lock:
        tray_activity={
            "idle_seconds":idle_seconds,
            "is_locked":is_locked,
            "icon_ready": icon_ready,
            "received_at":time.monotonic()
        }
    return True

state_lock=threading.Lock()
stop_event=threading.Event()
pending_policy:dict|None = None  # ô chờ dùng chung

DEFAULT_DATA_DIR = Path(__file__).resolve().parents[3] / "data" / "local"
enrolled_device: DeviceClient | None = None

USE_TRAY_ACTIVITY = False
TRAY_REPORT_TIMEOUT_SECONDS = 6.0
def wake_ipc() -> None:
    # Kết nối nội bộ để listener.accept() hết chờ.
    try:
        with connect_pipe(PIPE_NAME):
            pass
    except OSError:
        # Pipe có thể đã đóng khi Agent đang kết thúc.
        logging.debug("IPC wake-up skipped; pipe unavailable")


def request_stop() -> None:
    # Gọi nhiều lần cũng chỉ phát tín hiệu dừng một lần.
    if stop_event.is_set():
        return

    stop_event.set()

    # Luồng phụ ngắn để hàm Stop không phải chờ kết nối Pipe.
    threading.Thread(
        target=wake_ipc,
        name="ipc-stop-wakeup",
        daemon=True,
    ).start()

def submit_policy(new_policy: dict, *, min_version: int = 1) -> bool:
    global pending_policy
    if not isinstance(new_policy, dict):
        raise ValueError("Policy must be an object")
    candidate = deepcopy(new_policy)
    if enrolled_device is not None:
        wire_policy = candidate
        candidate = enrolled_device.verify_policy(wire_policy)
        candidate["server_policy"] = wire_policy
    else:
        validate_policy_data(candidate)
    if candidate["version"] < min_version:
        raise ValueError("GET Policy returned an older version than Heartbeat")

    with state_lock:
        if (type(candidate.get("child_id")) is not int
                or candidate["child_id"] != active_policy["child_id"]):
            raise ValueError("Policy child does not match")
        if candidate["version"] <= latest_policy_version():
            return False
        pending_policy = candidate
    return True


def latest_policy_version() -> int:
    # Call with state_lock held. The paired Agent advertises v0 until signed Policy applies.
    applied = (
        active_policy["version"]
        if enrolled_device is None or "server_policy" in active_policy
        else 0
    )
    return max(applied, pending_policy["version"]) if pending_policy is not None else applied


def run_demo_policy_update():
    # Chờ 5 giây; Agent dừng sớm thì kết thúc luôn.
    if stop_event.wait(5):
        return

    # Mô phỏng nhận được Policy version 2.
    new_policy = get_updated_demo_policy()
    accepted = submit_policy(new_policy)

    logging.info(
        "Demo Policy v%s queued=%s",
        new_policy["version"],
        accepted,
    )
def build_heartbeat_payload() -> dict:
    with state_lock:
        status = "online"
        if activity_status["is_locked"] or time_status["state"] == "blocked":
            status = "locked"
        elif activity_status["is_idle"]:
            status = "idle"
        return {
            "status": status,
            "quota_used_sec": int(counter.used_seconds),
            "policy_version": active_policy["version"] if "server_policy" in active_policy else 0,
        }


def sync_policy_once(device: DeviceClient, commands: CommandConsumer | None = None) -> None:
    payload = build_heartbeat_payload()
    response = device.request("/devices/heartbeat", method="POST", payload=payload)
    version = response.get("latest_policy_version")
    needs_update = response.get("needs_policy_update")
    if type(version) is not int or version < 0 or type(needs_update) is not bool:
        raise ValueError("Invalid Heartbeat response")
    if needs_update != (version > payload["policy_version"]):
        raise ValueError("Inconsistent Heartbeat response")
    with state_lock:
        network_status["heartbeat"] = "online"
    logging.info("Heartbeat accepted; applied=v%s server=v%s", payload["policy_version"], version)
    if stop_event.is_set():
        return
    with state_lock:
        download = needs_update and version > latest_policy_version()
    if download:
        policy = device.request("/devices/policy")
        if not stop_event.is_set() and submit_policy(policy, min_version=version):
            logging.info("Verified Policy v%s queued", policy["version"])
    if commands is not None and not stop_event.is_set():
        pending = response.get("pending_commands")
        if isinstance(pending, list):
            commands.report_heartbeat(device, pending)


def run_heartbeat(device: DeviceClient, commands: CommandConsumer | None = None) -> None:
    interval_seconds = 60
    next_send = time.monotonic()
    while not stop_event.is_set():
        try:
            sync_policy_once(device, commands)
        except HTTPError as exc:
            with state_lock:
                network_status["heartbeat"] = "error"
            exc.close()
            logging.warning("Heartbeat/Policy request failed (HTTP %s)", exc.code)
        except (OSError, HTTPException, ValueError) as exc:
            with state_lock:
                network_status["heartbeat"] = "offline"
            logging.warning("Heartbeat/Policy sync failed (%s)", type(exc).__name__)

        # Cả thành công và thất bại đều chờ nhịp tiếp theo.
        next_send += interval_seconds
        now = time.monotonic()
        if next_send <= now:
            next_send = now + interval_seconds
        if stop_event.wait(next_send - now):
            break

def run_counter():
    global pending_policy, active_policy, policy_content
    global weekly_schedule, IDLE_TIMEOUT_SECONDS
    previous = time.monotonic()
    started_at=previous
    #nếu window chưa khóa được thì chờ ít nhất 2 giây cho lần yêu cầu sau
    next_lock_attemp = previous
    while not stop_event.wait(1):
        now= time.monotonic()
        elapsed= now - previous
        previous = now
        moment = datetime.now()
        if USE_TRAY_ACTIVITY:
            # Chỉ giữ lock trong lúc chụp báo cáo Tray.
            with state_lock:
                if tray_activity is None:
                    report = None
                else:
                    report = tray_activity.copy()

            # Cho Tray thời gian khởi động trước báo cáo đầu tiên.
            if report is None:
                if now - started_at > TRAY_REPORT_TIMEOUT_SECONDS:
                    logging.error("Tray activity report unavailable")
                    request_stop()
                    return
                continue  # Chưa có dữ liệu thì chưa cộng thời gian.
            report_age = max(0.0, now - float(report["received_at"]))
            if not can_use_tray_report(
                icon_ready=report["icon_ready"] is True,
                report_age=report_age,
                timeout_seconds=TRAY_REPORT_TIMEOUT_SECONDS,
            ):
                logging.error("Tray icon not ready or activity report stale")
                request_stop()
                return
            idle_seconds = float(report["idle_seconds"])
            is_locked = bool(report["is_locked"])
        else:
            idle_seconds=get_idle_seconds()
            is_locked=is_session_locked()
        with state_lock:
            em_state = globals().get("emergency_status") or {}
            emergency_locked = bool(em_state.get("locked"))
            pending_os_lock = bool(em_state.get("pending_os_lock"))
            day_changed=counter.advance_day(moment.date())
            if day_changed:
                # cảnh báo và ấn của ngày cũ không sang ngày mới
                warning_state["id"]=None
                warning_state["minutes"]=None
                grace_period.update(quota_exhausted=False, now= now )
            previous_remaining = counter.remaining_seconds
            if pending_policy is not None:
                new_policy= pending_policy
                new_content=new_policy["content"]
                # Ghi bền trước khi công bố version mới; lỗi ghi sẽ dừng worker.
                counter_store.save_policy(new_policy.get("server_policy", new_policy))
                counter.set_quota(
                    weekday_seconds=new_content["weekday_seconds"],
                    weekend_seconds=new_content["weekend_seconds"]
                )
                weekly_schedule = WeeklySchedule(new_content["schedule"])
                IDLE_TIMEOUT_SECONDS= new_content["idle_timeout_seconds"]
                # đỏi thời lượng cấu hình và không cấp lại ân hạn đang chạy
                grace_period.duration_seconds= new_content["grace_seconds"]
                if grace_period.deadline is not None:
                    grace_period.deadline= min(grace_period.deadline, now+grace_period.duration_seconds)

                # Công bố bản mới dù hiện có hoặc chưa có ân hạn.
                active_policy = new_policy
                policy_content = new_content
                pending_policy = None
                warning_state["id"] = None
                warning_state["minutes"] = None

            # Mỗi vòng đều phải xét lại hoạt động và lịch.
            is_idle = idle_seconds >= IDLE_TIMEOUT_SECONDS
            allowed_now = weekly_schedule.is_allowed(moment)

            # Ngoài lịch hoặc đang khóa khẩn thì không cộng thời gian sử dụng vào quota.
            counter.update(
                elapsed_seconds=elapsed,
                active=allowed_now and not is_idle and not is_locked and not emergency_locked,
            )
            warning_minutes= warning_tracker.check(previous_remaining=previous_remaining, remaining=counter.remaining_seconds)
            grace_period.update(quota_exhausted=counter.exhausted, now= now,)
            activity_status["idle_seconds"]= idle_seconds
            activity_status["is_idle"]= is_idle
            activity_status["is_locked"] = is_locked
            if emergency_locked:
                time_status["state"] = "blocked"
                time_status["blocked_reason"] = "emergency_lock"
            elif not allowed_now:
                time_status["state"]="blocked"
                time_status["blocked_reason"]="outside_schedule"
            else:
                time_status["state"]=grace_period.state
                time_status["blocked_reason"]=(
                    "quota_exhausted"
                    if grace_period.state=="blocked"
                    else None
                )
            if warning_minutes is not None:
                warning_state["id"]= uuid4().hex
                warning_state["minutes"] = warning_minutes
            #chụp quyết định để thực hiện hành động sau nhả lock
            should_lock= time_status["state"]=="blocked"
            lock_reason= time_status["blocked_reason"]
            # Chụp hai giá trị thuộc cùng một lần cập nhật.
            snapshot_day = counter.current_day
            snapshot_used = counter.used_seconds
            snapshot_base_quota = float(counter.quota_for_day(snapshot_day))
            snapshot_grace = grace_period.export_state(
                monotonic_now=time.monotonic(),
                unix_now=time.time(),
            )
        # Chế độ console khóa trực tiếp, sau khi đã nhả state_lock.
        if not USE_TRAY_ACTIVITY and pending_os_lock and is_locked:
            clear_pending = globals().get("_clear_pending_os_lock")
            if clear_pending is not None:
                clear_pending()
        elif (
            not USE_TRAY_ACTIVITY
            and should_lock
            and not is_locked
            and now >= next_lock_attemp
        ):
            next_lock_attemp= now+2
            try:
                locked = lock_workstation()
                logging.info("Workstation lock reason=%s; physical=%s", lock_reason, locked)
                if pending_os_lock:
                    clear_pending = globals().get("_clear_pending_os_lock")
                    if clear_pending is not None:
                        clear_pending()
            except OSError as exc:
                logging.error("Could not request workstation lock: %s", exc)
        if warning_minutes is not None:
            logging.warning("Quota warning: %s minute(s) remaining", warning_minutes)

        # Vẫn trong vòng while: lưu mỗi lần cập nhật, sau khi nhả lock.
        counter_store.save(
            day=snapshot_day,
            used_seconds=snapshot_used,
            grace_state=snapshot_grace,
            base_quota_seconds=snapshot_base_quota,
        )


def _clear_pending_os_lock() -> None:
    counter_store.clear_pending_os_lock()
    with state_lock:
        emergency_status["pending_os_lock"] = False


def snapshot_ram_usage() -> tuple[date, float, float]:
    with state_lock:
        return (
            counter.current_day,
            counter.used_seconds,
            float(counter.quota_for_day(counter.current_day)),
        )


def sync_emergency_state(state: EmergencyState) -> None:
    from agent.ogk_agent.service.emergency_commands import evaluate_time_status

    moment = datetime.now()
    monotonic_now = time.monotonic()
    with state_lock:
        today = counter.current_day
        bonus = float(state["bonus_seconds"]) if state.get("bonus_day") == today.isoformat() else 0.0
        counter.set_bonus_seconds(today, bonus)
        grace_period.update(quota_exhausted=counter.exhausted, now=monotonic_now)
        emergency_status["locked"] = bool(state.get("emergency_locked"))
        emergency_status["pending_os_lock"] = bool(state.get("pending_os_lock"))
        new_state, new_reason = evaluate_time_status(
            weekly_schedule.is_allowed(moment),
            grace_period.state,
            emergency_status["locked"],
        )
        time_status["state"] = new_state
        time_status["blocked_reason"] = new_reason


def enforce_pending_os_lock() -> bool:
    if USE_TRAY_ACTIVITY:
        _clear_pending_os_lock()
        return True
    try:
        already_locked = is_session_locked()
    except OSError as exc:
        logging.warning("Could not query workstation lock state: %s", exc)
        already_locked = False
    if already_locked:
        _clear_pending_os_lock()
        return True
    try:
        locked = lock_workstation()
    except OSError as exc:
        logging.error("Could not request emergency workstation lock: %s", exc)
        return False
    logging.info("Workstation lock reason=emergency_lock; physical=%s", locked)
    _clear_pending_os_lock()
    return True


def build_emergency_controller(device: DeviceClient):
    from agent.ogk_agent.service.emergency_commands import EmergencyCommandController

    if device.command_key is None:
        raise ValueError("Re-enroll the device to load its command signing key")
    return EmergencyCommandController(
        counter_store,
        device.device_id,
        device.command_key,
        on_state_synced=sync_emergency_state,
        snapshot_ram_usage=snapshot_ram_usage,
        enforce_os_lock=enforce_pending_os_lock,
    )


def build_status_data(activity_accepted: bool = False) -> dict:
    with state_lock:
        apps = app_controller.status() if app_controller is not None else {"state": "not_started", "last_event": None}
        dns_state = dns_runtime.status() if dns_runtime is not None else {"state": "not_started", "last_event": None}
        events = [event for component in (apps, dns_state)
                  if isinstance(event := component.get("last_event"), dict)]
        last_block = max(events, key=lambda item: float(item.get("observed_at", 0)), default=None)
        if time_status["state"] == "blocked":
            last_block = {"blocked_reason": time_status["blocked_reason"],
                          "rule_id": active_policy.get("policy_id"), "set_by": None, "source": "time"}
        tray_report_ready = (
            tray_activity is not None
            and can_use_tray_report(
                icon_ready=tray_activity["icon_ready"] is True,
                report_age=max(0.0, time.monotonic() - float(tray_activity["received_at"])),
                timeout_seconds=TRAY_REPORT_TIMEOUT_SECONDS,
            )
        )
        return {
            "agent_state": "running",
            "activity_source": "tray" if USE_TRAY_ACTIVITY else "local",
            "tray_report_ready": tray_report_ready,
            "policy_version": active_policy["version"],
            "policy_source": "server" if "server_policy" in active_policy else "demo",
            "dns_state": dns_state["state"],
            "dns_control": dns_state,
            "network": network_status.copy(),
            "app_control": apps,
            "last_block": last_block,
            "rule_id": last_block.get("rule_id") if last_block is not None else None,
            "set_by": last_block.get("set_by") if last_block is not None else None,
            "used_seconds": round(counter.used_seconds,1),
            "remaining_seconds": round(counter.remaining_seconds, 1),
            "quota_exhausted":counter.exhausted,
            "warning": warning_state.copy(),
            "time_state": time_status["state"],
            "blocked_reason": time_status["blocked_reason"],
            "grace_remaining_seconds": round(grace_period.remaining_seconds, 1),
            "idle_seconds":round(activity_status["idle_seconds"],1),
            "is_idle":activity_status["is_idle"],
            "is_locked": activity_status["is_locked"],
            "quota_day": counter.current_day.isoformat(),
            "quota_seconds": counter.quota_seconds,
            "lock_requested": (
                USE_TRAY_ACTIVITY
                and activity_accepted
                and tray_report_ready
                and time_status["state"] == "blocked"
            ),
        }

def run_app_control() -> None:
    controller = app_controller
    if controller is None:
        return
    while not stop_event.is_set():
        with state_lock:
            rules = deepcopy(active_policy["content"].get("app_rules", []))
        try:
            controller.set_rules(rules)
            controller.scan_once()
        except (OSError, ValueError) as error:
            logging.warning("App control scan skipped (%s)", type(error).__name__)
        if stop_event.wait(1.0):
            return


def update_ws_state(state: str) -> None:
    with state_lock:
        network_status["websocket"] = state


def run_dns_control() -> None:
    runtime = dns_runtime
    if runtime is None:
        return
    while not stop_event.is_set():
        with state_lock:
            rules, version = deepcopy(active_policy["content"].get("dns_rules", {})), active_policy["version"]
        runtime.set_policy(rules, version)
        if not runtime.healthy():
            raise RuntimeError("DNS listener or rollback watchdog stopped unexpectedly")
        if stop_event.wait(0.5):
            return


def run_agent(
    use_tray_activity: bool = False, *, secure_pipe: bool = False,
    allowed_user_sid: str | None = None, allowed_session_id: int | None = None,
    data_dir: Path | None = None,
    command_handler: "CommandHandler | None" = None,
    dns_config: "DnsSettings | None" = None,
) -> None:
    global USE_TRAY_ACTIVITY, app_controller, dns_runtime
    USE_TRAY_ACTIVITY = use_tray_activity
    folder = data_dir if data_dir is not None else DEFAULT_DATA_DIR
    device = DeviceClient.load(folder, os.environ.get("OGK_POLICY_HMAC_SECRET", "").encode("utf-8"))
    if device is not None and "--demo-policy-update" in sys.argv:
        raise ValueError("Demo updates require an unpaired Agent")
    initialize_state(data_dir, device)
    dns_runtime = None
    with state_lock:
        network_status.update(websocket="not_started", heartbeat="not_started")
    from agent.ogk_agent.app_control.controller import AppController
    target_user = None
    if allowed_user_sid is not None:
        import win32security
        name, domain, _ = win32security.LookupAccountSid(None, win32security.ConvertStringSidToSid(allowed_user_sid))
        target_user = f"{domain}\\{name}" if domain else name
    app_controller = AppController(target_user=target_user, target_session=allowed_session_id)
    commands: CommandConsumer | None = None
    if command_handler is not None:
        if device is None or device.command_key is None:
            raise ValueError("Re-enroll the device to load its command signing key")
        commands = CommandProcessor(counter_store.db_path, device.device_id, device.command_key, command_handler)
    elif device is not None:
        if device.command_key is not None:
            commands = build_emergency_controller(device)
        else:
            logging.warning("Device pairing lacks command_key; re-enroll to enable emergency commands")
    # Tạo Pipe để Agent chờ kết nối từ Tray trên cùng máy.
    pipe_name = PIPE_NAME
    if secure_pipe:
        if allowed_user_sid is None:
            raise ValueError("Secure Pipe requires the Tray account SID")
        listener = SecurePipeListener(pipe_name, allowed_user_sid, allowed_session_id)
    else:
        listener = Listener(pipe_name, family="AF_PIPE")
    logging.info("Agent console started; Pipe ready to connect")
    worker_errors = []

    def worker(target, *args):
        try:
            target(*args)
        except Exception as exc:
            worker_errors.append(exc)
            logging.exception("Agent worker failed")
            request_stop()

    worker_threads: list[threading.Thread] = []
    try:
        if dns_config is not None and dns_config.enabled:
            from agent.ogk_agent.dns.runtime import DnsRuntime
            dns_runtime = DnsRuntime(dns_config)
            dns_runtime.set_policy(active_policy["content"].get("dns_rules", {}), active_policy["version"])
            dns_runtime.start()
            dns_thread = threading.Thread(target=worker, args=(run_dns_control,), name="agent-dns-policy", daemon=True)
            worker_threads.append(dns_thread)
            dns_thread.start()
        timer_thread=threading.Thread(target=worker, args=(run_counter,), name="screen-time-counter", daemon=True)
        worker_threads.append(timer_thread)
        timer_thread.start()
        app_thread = threading.Thread(target=worker, args=(run_app_control,), name="agent-app-control", daemon=True)
        worker_threads.append(app_thread)
        app_thread.start()
        heartbeat_thread:threading.Thread|None=None
        ws_thread: threading.Thread | None = None
        if device is not None:
            heartbeat_thread= threading.Thread(
                    target=worker,
                    args=(run_heartbeat, device, commands),
                    name="agent-heartbeat",
                    daemon=True,
                )
            worker_threads.append(heartbeat_thread)
            heartbeat_thread.start()
        if commands is not None and device is not None:
            from agent.ogk_agent.network.ws_client import DeviceWebSocketClient

            client = DeviceWebSocketClient(device, commands.process, signed_commands=True,
                                          on_state_change=update_ws_state)
            ws_thread = threading.Thread(
                target=worker, args=(client.run_forever, stop_event), name="agent-commands", daemon=True,
            )
            worker_threads.append(ws_thread)
            ws_thread.start()
        if "--demo-policy-update" in sys.argv:
            threading.Thread(target=run_demo_policy_update, name="demo-policy-update", daemon=True).start()
        while not stop_event.is_set():
            logging.info("Waiting for Tray on %s", pipe_name)
            connection = listener.accept()
            if stop_event.is_set():
                connection.close()
                break
            logging.info("Tray connected")
            request_ready = False
            request_deadline = time.monotonic() + 3.0
            while not stop_event.is_set():
                if connection.poll(0.2):
                    request_ready = True
                    break
                if time.monotonic() >= request_deadline:
                    break

            if stop_event.is_set():
                connection.close()
                break
            if not request_ready:
                connection.close()
                continue
            #xử lý client có thể rời đi trước khi gửi request
            try:
                raw_request = connection.recv_bytes(65536)
                if secure_pipe and isinstance(listener, SecurePipeListener):
                    listener.authorize(connection)
                request = json.loads(raw_request.decode("utf-8"))
                if not isinstance(request, dict):
                    raise ValueError("IPC request must be an object")
            except (EOFError, OSError, UnicodeError, ValueError) as exc:
                logging.warning("Rejected IPC request: %s", type(exc).__name__)
                connection.close()
                continue # quay lại đàu while để chờ client tiếp theo
            logging.info("Recieved command: %s", request.get("type"))

        # IPC v1 AGREED: response cho get_status.
            if request.get("type")=="get_status":
                activity_accepted=False
                if "activity" in request:
                    activity_accepted= update_tray_activity(request["activity"])
                    if not activity_accepted:
                        logging.warning("Invalid Tray acitivity report")
                data = build_status_data(activity_accepted)
                response ={
                    "type":"get_status",
                    "ok" : True,
                    "data": data,
                }

            else:
                logging.warning("Unsupported command")
                response ={
                "type": "error",
                "ok" : False,
                "error": {"code": "unknown_command"},
                }
            try:
                connection.send_bytes(json.dumps(response).encode("utf-8"))
            except OSError as exc:
                logging.error("Could not send response: %s", exc)
            connection.close()
    except KeyboardInterrupt:
        logging.info("Agent stopped by user") # Chỉ liên quan Ctrl+C tại terminal Agent, không phải lệnh disconnect của client.
    finally:
        request_stop()
        deadline = time.monotonic() + 8.0
        for thread in worker_threads:
            if thread.ident is not None:
                thread.join(timeout=max(0.0, deadline - time.monotonic()))
        if dns_runtime is not None:
            try:
                dns_runtime.close()
            except Exception as error:
                worker_errors.append(error)
                logging.error("DNS rollback failed; recovery backup retained (%s)", type(error).__name__)
        listener.close()
    if worker_errors:
        raise RuntimeError("Agent worker failed; inspect the log") from worker_errors[0]
# Chạy bằng terminal thì gọi Agent tại đây.
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="OpenGuard Agent console / lab runner")
    parser.add_argument("--tray-activity", action="store_true")
    parser.add_argument("--secure-pipe", action="store_true")
    parser.add_argument("--tray-user-sid")
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--demo-policy-update", action="store_true")
    parser.add_argument("--dns-upstream", help="Enable DNS proxy using this explicit upstream IP; does not change Windows DNS")
    parser.add_argument("--dns-port", type=int, default=53, help="Use 1053 first for a DNS lab")
    parser.add_argument("--dns-ipv4-only", action="store_true")
    parser.add_argument("--allow-workstation-lock", action="store_true",
                        help="Enable REAL desktop locking; default is simulation")
    options = parser.parse_args()
    configure_locking(options.allow_workstation_lock)
    from agent.ogk_agent.dns.runtime import parse_dns_settings
    dns_options = parse_dns_settings({"enabled": True, "upstream": options.dns_upstream,
                                     "port": options.dns_port, "ipv6": not options.dns_ipv4_only}, DEFAULT_DATA_DIR) if options.dns_upstream else None
    run_agent(
        use_tray_activity=options.tray_activity, secure_pipe=options.secure_pipe,
        allowed_user_sid=(options.tray_user_sid or get_process_user_sid()) if options.secure_pipe else None,
        data_dir=options.data_dir,
        dns_config=dns_options,
    )
