import logging
import threading
import time
import json
import sys
import os
import math
import sqlite3
import psutil
from copy import deepcopy
from uuid import UUID, uuid4
from datetime import date, datetime
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, NotRequired, TypedDict
from http.client import HTTPException
from urllib.error import HTTPError
from agent.ogk_agent.network.command_processor import CommandConsumer, CommandHandler, CommandProcessor, ServerClock
from agent.ogk_agent.network.device_client import DeviceClient
from agent.ogk_agent.network.event_sync import run_event_sync
from agent.ogk_agent.policy.demo_policy import (get_demo_policy,get_updated_demo_policy,)
from agent.ogk_agent.policy.expiry import ExpiryReason, PolicyConfirmation, PolicyExpiry, VALIDITY_SECONDS
from agent.ogk_agent.policy.validation import validate_policy_data
from agent.ogk_agent.storage.counter_store import CounterStore, EmergencyState
from agent.ogk_agent.storage.event_queue import EventQueue, run_event_purge
from agent.ogk_agent.service.workstation import lock_workstation, configure_locking
from agent.ogk_agent.time_tracking.session import is_session_locked
from agent.ogk_agent.time_tracking.idle import get_idle_seconds
from agent.ogk_agent.time_tracking.tray_readiness import can_use_tray_report, TrayWatchdog
from agent.ogk_agent.time_tracking.schedule import WeeklySchedule
from agent.ogk_agent.time_tracking.grace import GracePeriod
from agent.ogk_agent.time_tracking.warnings import WarningTracker
from agent.ogk_agent.time_tracking.counter import TimeCounter
from agent.ogk_agent.time_tracking.app_budget import AppBudgetTracker
from contracts.app_budget import parse_budgets
from contracts.daily_quota import policy_timezone, base_seconds, DEFAULT_TIMEZONE
from agent.ogk_agent.ipc.app_budget import budget_status, foreground_sample
from multiprocessing.connection import Listener
from agent.ogk_agent.ipc.client import PIPE_NAME, connect_pipe
from agent.ogk_agent.ipc.server import SecurePipeListener
from agent.ogk_agent.ipc.security import get_process_user_sid
if TYPE_CHECKING:
    from agent.ogk_agent.app_control.controller import AppController, AppEvent, LifecycleKind, ProcessKey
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
    foreground: NotRequired[object]
    pid: NotRequired[int]
    sampled_at: NotRequired[float]
    icon_verified_at: NotRequired[float]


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
budgets: AppBudgetTracker
budget_selectors: tuple = ()
foreground_budget = None
foreground_budget_app: str | None = None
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
policy_expiry: PolicyExpiry | None = None
pending_confirmation: PolicyExpiry | None = None
event_queue: EventQueue | None = None


def observe_policy_expiry() -> ExpiryReason | None:
    # Call with state_lock held, or during initialisation before starting workers.
    if policy_expiry is None:
        return None
    before = policy_expiry.confirmation
    reason = policy_expiry.observe(wall=time.time(), monotonic=time.monotonic())
    after = policy_expiry.confirmation
    if after is not None and before is not None and after.clock_rollback and not before.clock_rollback:
        counter_store.checkpoint_policy_confirmation(after)
        logging.warning("policy_clock_rollback detected; quota remains restricted")
    return reason


def initialize_state(data_dir: Path | None = None, device: DeviceClient | None = None) -> None:
    # Chỉ khởi tạo DB khi Start; giữ nguyên logic quota và phục hồi đã học.
    global active_policy, policy_content, counter_store, counter, grace_period
    global warning_tracker, weekly_schedule, time_status, warning_state
    global IDLE_TIMEOUT_SECONDS, activity_status, tray_activity, pending_policy, enrolled_device
    global emergency_status, policy_expiry, pending_confirmation, event_queue
    _applied.clear()
    server_clock.reset()
    enrolled_device = device
    folder = data_dir if data_dir is not None else DEFAULT_DATA_DIR
    if device is not None:
        folder = folder / "enrolled" / device.storage_scope
    counter_store = CounterStore(folder / "agent.db")
    event_queue = EventQueue(counter_store.db_path, device.device_id, device.child_id, expire_pending=True) if device is not None else None
    demo_policy = get_demo_policy()
    confirmation = None
    if device is not None:
        candidate = {**demo_policy, "child_id": device.child_id}
        try:
            saved_policy = counter_store.load_policy()
            if saved_policy is not None:
                verified = device.verify_policy(saved_policy)
                confirmation = counter_store.load_policy_confirmation()
                candidate = {**verified, "server_policy": saved_policy}
        except ValueError as error:
            logging.warning("Cached Policy rejected: %s", error)
    else:
        saved_policy = counter_store.load_policy()
        candidate = saved_policy if saved_policy is not None else demo_policy
        if (type(candidate.get("child_id")) is not int
                or candidate["child_id"] != demo_policy["child_id"]):
            raise ValueError("Cached Policy child does not match")
        if saved_policy is None:
            counter_store.save_policy(candidate)
    policy_expiry = (PolicyExpiry(confirmation, wall=time.time(), monotonic=time.monotonic())
                     if device is not None else None)
    if policy_expiry is not None and policy_expiry.confirmation is not None:
        counter_store.checkpoint_policy_confirmation(policy_expiry.confirmation)
        if policy_expiry.confirmation.clock_rollback:
            logging.warning("policy_clock_rollback at startup; quota remains restricted")
    pending_confirmation = None
    validate_policy_data(candidate)
    active_policy = candidate
    policy_content = active_policy["content"]
    counter = TimeCounter(
        weekday_seconds=policy_content["weekday_seconds"],
        weekend_seconds=policy_content["weekend_seconds"],
        start_day=(server_clock.now().astimezone(policy_timezone(policy_content["timezone"])).date()
                   if "timezone" in policy_content else datetime.now().date()),
    )
    counter.configure_overrides(policy_content.get("daily_quota_overrides", {}))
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

    global budgets, budget_selectors, foreground_budget, foreground_budget_app
    foreground_budget = None
    foreground_budget_app = None
    budgets = AppBudgetTracker(counter.current_day, counter_store.load_budgets(counter.current_day))
    limits, budget_selectors = parse_budgets(policy_content.get("app_budgets", []))
    budgets.configure(limits)
    warning_tracker = WarningTracker()
    weekly_schedule= WeeklySchedule(policy_content["schedule"])
    emergency_status = {
        "locked": bool(saved_emergency["emergency_locked"]),
        "pending_os_lock": bool(saved_emergency["pending_os_lock"]),
    }

    if emergency_status["locked"]:
        time_status = {"state": "blocked", "blocked_reason": "emergency_lock"}
    elif (restriction := observe_policy_expiry()) is not None:
        time_status = {"state": "blocked", "blocked_reason": restriction}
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
def update_tray_activity(activity:object, *, sampled_at=None, pid=None, icon_verified_at=None)->bool:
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
        now = time.monotonic()
        if sampled_at is not None:
            # Both processes use the same Windows monotonic clock. A queued request
            # must not renew readiness after a more recent one or after expiry.
            if (type(sampled_at) not in (int, float) or not now - 3.0 <= sampled_at <= now + 0.05
                    or (tray_activity and sampled_at < tray_activity.get("sampled_at", 0))):
                return False
        if icon_verified_at is not None and (type(icon_verified_at) not in (int, float)
                or not now - 3.0 <= icon_verified_at <= now + 0.05):
            return False
        received_at = now if sampled_at is None else min(sampled_at, now)
        if icon_verified_at is not None:
            received_at = min(received_at, icon_verified_at)
        tray_activity={
            "idle_seconds":idle_seconds,
            "is_locked":is_locked,
            "icon_ready": icon_ready,
            "received_at": received_at
        }
        if sampled_at is not None:
            tray_activity["sampled_at"] = sampled_at
        if pid:
            tray_activity["pid"] = pid
        if "foreground" in activity:
            tray_activity["foreground"] = activity["foreground"]
    return True

state_lock=threading.Lock()
stop_event=threading.Event()
server_clock = ServerClock()
pending_policy:dict|None = None  # ô chờ dùng chung

DEFAULT_DATA_DIR = Path(__file__).resolve().parents[3] / "data" / "local"
enrolled_device: DeviceClient | None = None

USE_TRAY_ACTIVITY = False
verified_session: int | None = None
_applied = {}


def applied_version():
    with state_lock:
        if "server_policy" not in active_policy:
            return None
        version = active_policy["version"]
        components = ("counter", "apps", "dns") if dns_runtime is not None else ("counter", "apps")
        return version if all(_applied.get(part) == version for part in components) else None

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

def submit_policy(new_policy: dict, *, min_version: int = 1, server_confirmed: bool = False) -> bool:
    global pending_policy, policy_expiry, pending_confirmation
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

    persist_refresh = None
    with state_lock:
        if (type(candidate.get("child_id")) is not int
                or candidate["child_id"] != active_policy["child_id"]):
            raise ValueError("Policy child does not match")
        latest = latest_policy_version()
        if candidate["version"] < latest:
            if server_confirmed:
                raise ValueError("Server returned an older Policy than the local Policy")
            return False
        fresh = None
        if server_confirmed and enrolled_device is not None:
            wall = time.time()
            fresh = PolicyExpiry(PolicyConfirmation(wall, wall), wall=wall, monotonic=time.monotonic())
        if candidate["version"] == latest:
            if fresh is not None:
                current = pending_policy if pending_policy is not None else active_policy
                if current.get("server_policy") != new_policy:
                    raise ValueError("Server Policy content changed without a version increment")
                if pending_policy is not None:
                    pending_confirmation = fresh
                else:
                    persist_refresh = fresh
            else:
                return False
        else:
            pending_policy = candidate
            pending_confirmation = fresh
    if persist_refresh is not None:
        counter_store.save_policy(new_policy, confirmation=persist_refresh.confirmation)
        with state_lock:
            if pending_policy is None and active_policy.get("server_policy") == new_policy:
                if (policy_expiry is None or policy_expiry.confirmation is None
                        or persist_refresh.confirmation.confirmed_at >= policy_expiry.confirmation.confirmed_at):
                    policy_expiry = persist_refresh
        return False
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
            **({"manual_locked": bool(emergency_status["locked"])} if "server_policy" in active_policy else {}),
            "quota_used_sec": int(counter.used_seconds),
            **({"bonus_sec": int(counter.bonus_seconds)} if "server_policy" in active_policy else {}),
            **({"budget_usage": {
                "day": budgets.day.isoformat(),
                **{group: int(budgets.used[group]) for group in budgets.limits},
            }} if budgets.limits and "server_policy" in active_policy else {}),
            "policy_version": active_policy["version"] if "server_policy" in active_policy else 0,
        }


def sync_policy_once(device: DeviceClient, commands: CommandConsumer | None = None) -> None:
    payload = build_heartbeat_payload()
    response = device.request("/devices/heartbeat", method="POST", payload=payload)
    server_clock.observe(response.get("server_time"))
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
    try:
        with state_lock:
            enrolled = device is enrolled_device
            download = (enrolled and version > 0) or (needs_update and version > latest_policy_version())
        if download:
            # A version-only heartbeat does not attest to the Policy contents.
            policy = device.request("/devices/policy")
            if not stop_event.is_set() and submit_policy(policy, min_version=version, server_confirmed=enrolled):
                logging.info("Verified Policy v%s queued", policy["version"])
    finally:
        if commands is not None and not stop_event.is_set():
            pending = response.get("pending_commands")
            if isinstance(pending, list):
                commands.report_heartbeat(device, pending)


def sync_detected_apps(device: DeviceClient) -> None:
    controller = app_controller
    if controller is None or stop_event.is_set():
        return
    items = controller.consume_dirty_detected_apps()
    if not items:
        return
    batch, remaining = items[:100], items[100:]
    controller.requeue_detected_apps(remaining)
    try:
        device.request("/devices/apps/detected", method="POST", payload={"apps": batch})
    except HTTPError as exc:
        code = exc.code
        exc.close()
        if code in (408, 429) or code >= 500:
            controller.requeue_detected_apps(batch)
        logging.debug("Detected app sync skipped (HTTP %s)", code)
    except (OSError, HTTPException, ValueError) as exc:
        controller.requeue_detected_apps(batch)
        logging.debug("Detected app sync deferred (%s)", type(exc).__name__)


def run_detected_app_sync(device: DeviceClient) -> None:
    """Discovery uploads must not wait for the 30/60-second heartbeat."""
    while not stop_event.is_set():
        sync_detected_apps(device)
        if stop_event.wait(2.0):
            break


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
        with state_lock:
            ws_state = network_status.get("websocket")
        interval_seconds = 30 if ws_state in ("disconnected", "connecting", "auth_failed") else 60
        next_send += interval_seconds
        now = time.monotonic()
        if next_send <= now:
            next_send = now + interval_seconds
        if stop_event.wait(next_send - now):
            break

def tray_peer_state(report):
    if not report or not report.get("pid"):
        return "unknown"
    try:
        return "running" if psutil.pid_exists(report["pid"]) else "exited"
    except (OSError, psutil.Error):
        return "unknown"


def _policy_moment_locked() -> datetime:
    if "timezone" in policy_content:
        return server_clock.now().astimezone(policy_timezone(policy_content["timezone"]))
    return datetime.now()


def current_policy_day() -> date:
    with state_lock:
        return counter.current_day


def run_counter(watchdog=None):
    global budget_selectors, foreground_budget, foreground_budget_app
    global pending_policy, active_policy, policy_content
    global weekly_schedule, IDLE_TIMEOUT_SECONDS
    global policy_expiry, pending_confirmation
    previous = time.monotonic()
    started_at=previous
    #nếu window chưa khóa được thì chờ ít nhất 2 giây cho lần yêu cầu sau
    next_lock_attemp = previous
    try:
        while not stop_event.wait(1):
            events = event_queue
            event_epoch = events.current_epoch() if events is not None else None
            now= time.monotonic()
            elapsed= now - previous
            previous = now
            with state_lock:
                moment = _policy_moment_locked()
            if USE_TRAY_ACTIVITY:
                # Chỉ giữ lock trong lúc chụp báo cáo Tray.
                with state_lock:
                    if tray_activity is None:
                        report = None
                    else:
                        report = tray_activity.copy()

                report_age = max(0.0, now - (report["received_at"] if report else started_at))
                if report is None and report_age <= TRAY_REPORT_TIMEOUT_SECONDS:
                    continue
                fresh = report is not None and can_use_tray_report(
                    icon_ready=report["icon_ready"] is True, report_age=report_age,
                    timeout_seconds=TRAY_REPORT_TIMEOUT_SECONDS)
                if not fresh:
                    peer = tray_peer_state(report) if watchdog else "unknown"
                    decision = watchdog.decide(now, report, peer) if watchdog else "stop"
                    logging.warning("Tray watchdog decision=%s age=%.2fs peer=%s pid=%s session=%s locked=%s",
                                    decision, report_age, peer, (report or {}).get("pid"),
                                    globals().get("verified_session"), (report or {}).get("is_locked"))
                    if decision == "stop":
                        request_stop()
                        return
                    # Do not infer a lock/unlock event or charge stale activity. Keep
                    # processing policy, midnight rollover, grace deadlines and commands.
                    idle_seconds = 0.0
                    is_locked = bool(activity_status.get("is_locked"))
                    elapsed = 0.0
                else:
                    if (watchdog and watchdog.fresh(now)) or elapsed > TRAY_REPORT_TIMEOUT_SECONDS:
                        elapsed = 0.0
                    idle_seconds = float(report["idle_seconds"])
                    is_locked = bool(report["is_locked"])
            else:
                idle_seconds=get_idle_seconds()
                is_locked=is_session_locked()
            # Resolve potentially slow file hashes outside the shared Agent lock.
            group = None
            foreground_name = None
            foreground_display = None
            sample = (report.get("foreground") if USE_TRAY_ACTIVITY and report and report_age <= 1.5
                  else foreground_sample() if not USE_TRAY_ACTIVITY else None)
            t_fg_start = time.monotonic()
            if app_controller is not None and not is_locked and (not USE_TRAY_ACTIVITY or fresh):
                foreground_name = app_controller.foreground_identity(sample)
                if budget_selectors:
                    group = app_controller.foreground_group(sample, budget_selectors)
                    if group is not None:
                        foreground_display = app_controller.friendly_name_for_sample(sample) or foreground_name
            t_fg_done = time.monotonic()
            # Persist any pending Policy to SQLite outside state_lock so IPC never stalls on disk IO.
            with state_lock:
                staged_policy = pending_policy
                staged_confirmation = pending_confirmation if staged_policy is not None else None
                reset_bonus_day: date | None = None
                if staged_policy is not None:
                    had_applied = "server_policy" in active_policy or globals().get("enrolled_device") is None
                    if had_applied and staged_policy["version"] > active_policy.get("version", 0):
                        today = counter.current_day
                        old_today_quota = counter.quota_for_day(today)
                        sc = staged_policy["content"]
                        from contracts.daily_quota import base_seconds
                        new_today_quota = base_seconds(sc, today)
                        if new_today_quota != old_today_quota:
                            reset_bonus_day = today
            if staged_policy is not None:
                staged_wire = staged_policy.get("server_policy", staged_policy)
                save_policy_kwargs = {}
                if staged_confirmation is not None:
                    save_policy_kwargs["confirmation"] = staged_confirmation.confirmation
                if reset_bonus_day is not None:
                    save_policy_kwargs["reset_bonus_day"] = reset_bonus_day
                counter_store.save_policy(staged_wire, **save_policy_kwargs)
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
                if staged_policy is not None and pending_policy is staged_policy:
                    new_policy= staged_policy
                    new_content=new_policy["content"]
                    # Đã ghi bền ngoài state_lock trước khi công bố version mới.
                    if staged_confirmation is not None:
                        policy_expiry = staged_confirmation
                    elif policy_expiry is not None:
                        policy_expiry = PolicyExpiry(None, wall=time.time(), monotonic=now)
                    if pending_confirmation is staged_confirmation:
                        pending_confirmation = None
                    if reset_bonus_day is not None:
                        counter.set_bonus_seconds(reset_bonus_day, 0.0)
                        logging.info("FR-01 daily bonus reset to 0 for %s due to quota change",
                                     reset_bonus_day.isoformat())
                    counter.configure_overrides(new_content.get("daily_quota_overrides", {}))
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
                    limits, new_selectors = parse_budgets(new_content.get("app_budgets", []))
                    if new_selectors != budget_selectors:
                        group = None  # The sample was resolved under a different mapping.
                    budget_selectors = new_selectors
                    budgets.configure(limits)
                    active_policy = new_policy
                    policy_content = new_content
                    pending_policy = None
                    warning_state["id"] = None
                    warning_state["minutes"] = None

                # Mỗi vòng đều phải xét lại hoạt động và lịch.
                is_idle = idle_seconds >= IDLE_TIMEOUT_SECONDS
                allowed_now = weekly_schedule.is_allowed(moment)
                restriction = observe_policy_expiry()
                snapshot_confirmation = (
                    policy_expiry.confirmation
                    if policy_expiry is not None and policy_expiry.confirmation is not None
                    else None
                )

                # Ngoài lịch hoặc đang khóa khẩn thì không cộng thời gian sử dụng vào quota.
                active = (not USE_TRAY_ACTIVITY or fresh) and restriction is None and allowed_now and not is_idle and not is_locked and not emergency_locked
                counter.update(elapsed_seconds=elapsed, active=active)
                budgets.update(counter.current_day, elapsed, group, active=active)
                foreground_budget = group if active and group in budgets.limits else None
                foreground_budget_app = foreground_display if foreground_budget is not None else None
                budget_selectors_snap = budget_selectors
                exhausted_snap = budgets.exhausted()
                warning_minutes= warning_tracker.check(previous_remaining=previous_remaining, remaining=counter.remaining_seconds)
                grace_period.update(quota_exhausted=counter.exhausted, now= now,)
                if not USE_TRAY_ACTIVITY or fresh:
                    activity_status["idle_seconds"] = idle_seconds
                    activity_status["is_idle"] = is_idle
                    activity_status["is_locked"] = is_locked
                if emergency_locked:
                    time_status["state"] = "blocked"
                    time_status["blocked_reason"] = "emergency_lock"
                elif restriction is not None:
                    time_status.update(state="blocked", blocked_reason=restriction)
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
                if "server_policy" in active_policy and _applied.get("counter") != active_policy["version"]:
                    _applied["counter"] = active_policy["version"]
                    logging.info("Policy counter applied version=%s", active_policy["version"])
                snapshot_used = counter.used_seconds
                snapshot_budgets = budgets.used.copy() if budgets.limits else None
                snapshot_base_quota = float(counter.quota_for_day(snapshot_day))
                snapshot_grace = grace_period.export_state(
                    monotonic_now=time.monotonic(),
                    unix_now=time.time(),
                )
                event_policy_id = active_policy.get("policy_id") if "server_policy" in active_policy else None

            def write_events(connection: sqlite3.Connection) -> None:
                if events is None:
                    return
                if not USE_TRAY_ACTIVITY or fresh:
                    events.observe_lock(is_locked, policy_id=event_policy_id,
                                    subject=lock_reason or "session_locked", connection=connection,
                                    purge_epoch=event_epoch)
                if active and foreground_name and elapsed > 0:
                    events.record_foreground(foreground_name, elapsed, snapshot_day,
                                             server_clock.now(), event_policy_id, connection, event_epoch)
                else:
                    events.flush_foreground(connection, event_epoch)
                if warning_minutes is not None:
                    record = events.prepare("quota_warning", f"remaining_minutes:{warning_minutes}",
                                            policy_id=event_policy_id, purge_epoch=event_epoch)
                    events.record_once(record, f"quota:{snapshot_day}:{warning_minutes}", connection=connection)

            # Persist observations before attempting an external OS action. Failure
            # propagates to the existing worker supervisor instead of dropping events.
            # Release state_lock before updating AppController and writing SQLite.
            if app_controller is not None:
                app_controller.set_budget(budget_selectors_snap, exhausted_snap)
            t_save_start = time.monotonic()
            save_kwargs = {
                "day": snapshot_day,
                "used_seconds": snapshot_used,
                "budgets": snapshot_budgets,
                "grace_state": snapshot_grace,
                "base_quota_seconds": snapshot_base_quota,
                "write_events": write_events if events is not None else None,
            }
            if snapshot_confirmation is not None:
                save_kwargs["policy_confirmation"] = snapshot_confirmation
            counter_store.save(**save_kwargs)
            t_save_done = time.monotonic()
            if t_save_done - now > 2.0:
                logging.warning(
                    "Slow counter tick total_ms=%.0f fg_ms=%.0f policy_and_lock_ms=%.0f save_ms=%.0f",
                    (t_save_done - now) * 1000,
                    (t_fg_done - t_fg_start) * 1000,
                    (t_save_start - t_fg_done) * 1000,
                    (t_save_done - t_save_start) * 1000,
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
    finally:
        events = event_queue
        if events is not None:
            try:
                with events._transaction() as conn:
                    events.flush_foreground(conn)
            except sqlite3.Error:
                logging.warning("Could not flush foreground accumulator on stop")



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

    monotonic_now = time.monotonic()
    with state_lock:
        moment = _policy_moment_locked()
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
        if not emergency_status["locked"] and (restriction := observe_policy_expiry()) is not None:
            new_state, new_reason = "blocked", restriction
        time_status["state"] = new_state
        time_status["blocked_reason"] = new_reason


def enforce_pending_os_lock() -> bool:
    if USE_TRAY_ACTIVITY:
        # LockWorkStation is asynchronous. Confirm independently in the authenticated session.
        deadline = time.monotonic() + 4.5
        while not stop_event.is_set():
            with state_lock:
                session = verified_session
                report = tray_activity
            if session and report and report["icon_ready"] and time.monotonic() - report["received_at"] <= TRAY_REPORT_TIMEOUT_SECONDS:
                try:
                    if is_session_locked(session) and session == verified_session:
                        _clear_pending_os_lock()
                        logging.info("Emergency lock confirmed by WTS session=%s", session)
                        return True
                except OSError as exc:
                    logging.warning("WTS verification failed session=%s error=%s", session, exc)
                    break
            if time.monotonic() >= deadline or stop_event.wait(0.1):
                break
        logging.warning("Emergency lock awaiting WTS confirmation session=%s", verified_session)
        return False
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
        event_queue=event_queue,
        snapshot_policy_id=snapshot_event_policy_id,
        today_fn=current_policy_day,
        clock=server_clock.now,
    )


def snapshot_event_policy_id() -> str | None:
    with state_lock:
        return active_policy.get("policy_id") if "server_policy" in active_policy else None


def record_app_event(event: "AppEvent", created_at: float, policy_id: str | None, version: int) -> None:
    events = event_queue
    if events is None or event["outcome"] not in ("terminated", "access_denied", "termination_pending"):
        return
    # Retain the basename only; no paths, command lines or user account names.
    subject = PureWindowsPath(event["process_name"]).name[:255]
    record = events.prepare("blocked_app", subject, policy_id=policy_id)
    events.record_once(record, f"app:{event['pid']}:{created_at}:{event['rule_id']}:{policy_id}:{version}")


def record_app_lifecycle(kind: "LifecycleKind", key: "ProcessKey", name: str,
                         duration_sec: int, policy_id: str | None) -> bool:
    events = event_queue
    if events is None:
        return False
    subject = PureWindowsPath(name).name[:255]
    if not subject or subject in (".", "..") or any(ord(char) < 32 or ord(char) == 127 for char in subject):
        return False
    event = events.prepare(kind, subject, policy_id=policy_id, duration_sec=0)
    return events.record_app_lifecycle(event, f"{key[0]}:{key[1]}")


def record_dns_event(action: str, subject: str, policy_id: str | None) -> None:
    events = event_queue
    if events is None:
        return
    from agent.ogk_agent.dns.domain_rules import dns_event_subject
    domain = dns_event_subject(subject)
    if domain:
        events.record_dns(domain, blocked=action == "block", policy_id=policy_id)


def forward_time_request(device: DeviceClient, request: dict) -> dict:
    """Forward validated Tray input using the Agent credentials and a stable retry key."""
    key = request.get("request_key")
    minutes = request.get("minutes")
    note = request.get("note")
    try:
        if (not isinstance(key, str) or str(UUID(key)) != key
                or type(minutes) is not int or not 1 <= minutes <= 240
                or not isinstance(note, str) or len(note) > 500):
            raise ValueError("Invalid time request")
    except ValueError:
        return {"ok": False, "error": {"code": "invalid_time_request", "retryable": False}}

    try:
        target = request.get("target")
        if target not in (None, "budget_game", "budget_study"):
            raise ValueError("Invalid time scope")
        result = device.request(
            "/devices/requests", method="POST", expected_status=201, idempotency_key=key,
            payload={"request_type": "extra_time", "requested_minutes": minutes, "reason": note or None,
                     **({"target": target} if target else {})},
        )
        request_id = result.get("id")
        if type(request_id) is not int or request_id < 1:
            raise ValueError("Invalid T08 response")
        return {"ok": True, "data": {"id": request_id}}
    except HTTPError as exc:
        code = exc.code
        detail = None
        if code == 409:
            try:
                detail = json.loads(exc.read(8192)).get("detail")
            except (ValueError, OSError):
                pass
        exc.close()
        if code == 409 and (detail == "pending_time_request_exists" or
                            isinstance(detail, dict) and detail.get("code") == "pending_time_request_exists"):
            return {
                "ok": False,
                "error": {"code": "pending_time_request_exists", "retryable": False},
            }
        retryable = code in (408, 429) or code >= 500
    except (OSError, HTTPException, ValueError):
        retryable = True
    return {"ok": False, "error": {"code": "time_request_not_confirmed", "retryable": retryable}}


def forward_tray_data(device: DeviceClient, request: dict) -> dict:
    """Keep report and request credentials inside the authorized Agent pipe."""
    kind = request.get("type")
    try:
        if kind == "get_report":
            audit_only = bool(request.get("audit_only"))
            period = request.get("period")
            offset = request.get("tz_offset")
            if period not in ("day", "week") or (offset is not None and (type(offset) is not int or offset not in (0, 7, 9))):
                return {"ok": False, "error": {"code": "data_error", "detail": "Tham số báo cáo không hợp lệ."}}
            def items(path):
                page = device.request(path)
                if not isinstance(page, dict) or not isinstance(page.get("items"), list) or any(
                        not isinstance(x, dict) for x in page["items"]):
                    raise ValueError("Invalid page schema")
                return page["items"]

            zone = globals().get("policy_content", {}).get("timezone", DEFAULT_TIMEZONE)
            data = {"report": {}, "audits": [], "requests": [], "timezone": zone if offset is None else f"UTC{offset:+d}"}
            if audit_only:
                data["audits"] = items("/devices/audits?limit=20")
            else:
                report_path = f"/devices/reports?period={period}"
                if offset is not None:
                    report_path += f"&timezone=UTC%2B{offset}"
                report = device.request(report_path)
                if (not isinstance(report, dict) or type(report.get("total_duration_sec")) is not int
                        or not isinstance(report.get("blocks"), dict)
                        or any(not isinstance(report.get(key), list)
                               for key in ("daily_breakdown", "top_apps", "top_domains"))):
                    raise ValueError("Invalid daily report schema")
                if (not isinstance(report.get("requests"), dict)
                        or not isinstance(report["blocks"].get("top_blocked"), list)
                        or any(not isinstance(row, dict) or not isinstance(row.get("subject"), str)
                               or type(row.get("duration_sec")) is not int
                               for row in report["top_apps"] + report["top_domains"])
                        or any(not isinstance(row, dict) or not {"subject", "type"} <= row.keys()
                               for row in report["blocks"]["top_blocked"])
                        or any(not isinstance(row, dict) for row in report["daily_breakdown"])):
                    raise ValueError("Invalid report rows")
                data["report"] = report
                data["timezone"] = report.get("timezone", data["timezone"])
                data["requests"] = items("/devices/requests?limit=20")
        elif kind == "get_rewards":
            data = device.request("/devices/rewards")
        elif kind == "complete_reward":
            task_id = request.get("task_id")
            if not isinstance(task_id, str) or len(task_id) != 32 or UUID(task_id).hex != task_id:
                return {"ok": False, "error": {"code": "data_error", "detail": "Mã nhiệm vụ không hợp lệ."}}
            payload: dict[str, object] = {}
            evidences = request.get("evidences")
            evidence = request.get("evidence")
            if evidence is not None and evidences is not None:
                return {"ok": False, "error": {"code": "data_error", "detail": "Dữ liệu tệp minh chứng không hợp lệ."}}
            raw_list = evidences if evidences is not None else ([evidence] if evidence is not None else [])
            if not isinstance(raw_list, list) or len(raw_list) > 5:
                return {"ok": False, "error": {"code": "data_error", "detail": "Mỗi nhiệm vụ chỉ được đính kèm tối đa 5 tệp minh chứng."}}
            if raw_list:
                import base64
                validated_items: list[dict[str, str]] = []
                for item in raw_list:
                    if not isinstance(item, dict):
                        return {"ok": False, "error": {"code": "data_error", "detail": "Tệp minh chứng không hợp lệ."}}
                    filename = item.get("filename")
                    b64 = item.get("content_base64")
                    if not isinstance(filename, str) or not filename.strip() or not isinstance(b64, str):
                        return {"ok": False, "error": {"code": "data_error", "detail": "Thiếu tên tệp hoặc nội dung minh chứng."}}
                    try:
                        raw = base64.b64decode(b64, validate=True)
                    except ValueError:
                        return {"ok": False, "error": {"code": "data_error", "detail": "Dữ liệu tệp minh chứng không hợp lệ."}}
                    if not 1 <= len(raw) <= 5 * 1024 * 1024:
                        return {"ok": False, "error": {"code": "data_error", "detail": "Mỗi tệp minh chứng phải có dung lượng từ 1 byte đến 5 MB."}}
                    if not (raw.startswith(b"\xff\xd8\xff") or raw.startswith(b"\x89PNG\r\n\x1a\n") or raw.startswith(b"%PDF-")):
                        return {"ok": False, "error": {"code": "data_error", "detail": "Chỉ chấp nhận tệp JPG, PNG hoặc PDF hợp lệ."}}
                    validated_items.append({"filename": PureWindowsPath(filename).name[:120], "content_base64": b64})
                if evidences is not None:
                    payload["evidences"] = validated_items
                else:
                    payload["evidence"] = validated_items[0]
            data = device.request(f"/devices/rewards/{task_id}/complete", method="POST", payload=payload, timeout=30)
        elif kind == "get_requests":
            data = device.request("/devices/requests?limit=20")
        else:
            target, note, key = request.get("target"), request.get("note"), request.get("request_key")
            if not isinstance(target, str) or not 0 < len(target) <= 255 or not isinstance(note, str) or len(note) > 500:
                return {"ok": False, "error": {"code": "data_error", "detail": "Nội dung yêu cầu không hợp lệ."}}
            if not isinstance(key, str) or str(UUID(key)) != key:
                return {"ok": False, "error": {"code": "data_error", "detail": "Khóa yêu cầu không hợp lệ."}}
            data = device.request("/devices/requests", method="POST", expected_status=201, idempotency_key=key, payload={
                "request_type": "unblock_mistake", "target": target, "reason": note or None,
            })
        return {"ok": True, "data": data}
    except HTTPError as exc:
        code = exc.code
        detail = ""
        try:
            body = json.loads(exc.read(4096))
            if isinstance(body, dict) and isinstance(body.get("detail"), str):
                detail = body["detail"]
        except (ValueError, OSError):
            pass
        exc.close()
        err_code = "unauthorized" if code in (401, 403) else "data_error"
        logging.warning("Tray data command %s failed (HTTP %s)", kind, code)
        return {"ok": False, "error": {"code": err_code, "status": code, "detail": detail or f"Lỗi tải dữ liệu (HTTP {code})."}}
    except (OSError, HTTPException) as exc:
        logging.warning("Tray data command %s server unreachable (%s)", kind, type(exc).__name__)
        return {"ok": False, "error": {"code": "server_offline", "detail": "Chưa kết nối được với máy chủ."}}
    except ValueError as exc:
        logging.warning("Tray data command %s invalid data (%s)", kind, exc)
        return {"ok": False, "error": {"code": "data_error", "detail": "Dữ liệu trả về chưa đúng định dạng."}}


def build_status_data(activity_accepted: bool = False) -> dict:
    # Snapshot App/DNS outside state_lock to prevent lock-order inversion stalls.
    apps = app_controller.status() if app_controller is not None else {"state": "not_started", "last_event": None}
    dns_state = dns_runtime.status() if dns_runtime is not None else {"state": "not_started", "last_event": None}
    with state_lock:
        restriction = observe_policy_expiry()
        confirmation = policy_expiry.confirmation if policy_expiry is not None else None
        expiry_state = ("not_applicable" if policy_expiry is None else {
            "policy_unconfirmed": "unconfirmed", "policy_expired": "expired",
            "policy_clock_rollback": "clock_rollback", None: "valid",
        }[restriction])
        reason = time_status["blocked_reason"]
        if restriction is None and reason in ("policy_unconfirmed", "policy_expired", "policy_clock_rollback"):
            # The lease can renew between counter ticks. Re-evaluate instead of reporting a stale block.
            from agent.ogk_agent.service.emergency_commands import evaluate_time_status

            state, reason = evaluate_time_status(weekly_schedule.is_allowed(_policy_moment_locked()), grace_period.state,
                                                 emergency_status["locked"])
        else:
            state = time_status["state"]
        effective_reason = restriction if restriction is not None and reason != "emergency_lock" else reason
        effective_state = "blocked" if restriction is not None else state
        app_ev = apps.get("last_event")
        dns_ev = dns_state.get("last_event")
        # Never show a fake "blocked app" banner on Tray if OS termination failed.
        events = [
            ev for ev in (app_ev, dns_ev)
            if isinstance(ev, dict) and (
                "outcome" not in ev or ev.get("outcome") in ("terminated", "termination_pending")
            )
        ]
        last_block = max(events, key=lambda item: float(item.get("observed_at", 0)), default=None)
        if last_block and last_block.get("process_name"):
            reason = ("Đã hết ngân sách của nhóm ứng dụng"
                      if last_block.get("blocked_reason") == "app_budget_exhausted"
                      else "Ứng dụng nằm trong danh sách chặn")
            last_block = {
                **last_block,
                "subject": last_block["process_name"],
                "reason": reason,
                **({"display_name": last_block["display_name"]} if last_block.get("display_name") else {}),
                **({"detected_filename": last_block["detected_filename"]} if last_block.get("detected_filename") else {}),
                **({"rename_detected": bool(last_block["rename_detected"])} if "rename_detected" in last_block else {}),
            }
        if effective_state == "blocked":
            last_block = {"blocked_reason": effective_reason,
                          "rule_id": active_policy.get("policy_id"), "set_by": None, "source": "time"}
        tray_report_ready = (
            tray_activity is not None
            and can_use_tray_report(
                icon_ready=tray_activity["icon_ready"] is True,
                report_age=max(0.0, time.monotonic() - float(tray_activity["received_at"])),
                timeout_seconds=TRAY_REPORT_TIMEOUT_SECONDS,
            )
        )
        effective_locked = (
            bool(tray_activity["is_locked"])
            if (USE_TRAY_ACTIVITY and activity_accepted and tray_report_ready and tray_activity is not None)
            else activity_status["is_locked"]
        )
        return {
            "agent_state": "running",
            "activity_source": "tray" if USE_TRAY_ACTIVITY else "local",
            "tray_report_ready": tray_report_ready,
            "policy_version": active_policy["version"],
            "policy_source": "server" if "server_policy" in active_policy else "demo",
            "policy_expiry": {"state": expiry_state, "reason": restriction,
                              "confirmed_at_unix": confirmation.confirmed_at if confirmation else None,
                              "expires_at_unix": confirmation.confirmed_at + VALIDITY_SECONDS if confirmation else None},
            "dns_state": dns_state["state"],
            "dns_control": dns_state,
            "network": network_status.copy(),
            "app_control": apps,
            **budget_status(budgets),
            **({"foreground_budget": foreground_budget, "foreground_budget_app": foreground_budget_app,
                "budget_day": budgets.day.isoformat()}
               if budgets.limits else {}),
            "last_block": last_block,
            "rule_id": last_block.get("rule_id") if last_block is not None else None,
            "set_by": last_block.get("set_by") if last_block is not None else None,
            "used_seconds": round(counter.used_seconds,1),
            "remaining_seconds": round(counter.remaining_seconds, 1),
            "quota_exhausted":counter.exhausted,
            "warning": warning_state.copy(),
            "time_state": effective_state,
            "blocked_reason": effective_reason,
            "grace_remaining_seconds": round(grace_period.remaining_seconds, 1),
            "idle_seconds":round(activity_status["idle_seconds"],1),
            "is_idle":activity_status["is_idle"],
            "is_locked": effective_locked,
            "schedule_allowed": weekly_schedule.is_allowed(_policy_moment_locked()),
            "quota_day": counter.current_day.isoformat(),
            "quota_seconds": counter.quota_seconds,
            "lock_requested": (
                USE_TRAY_ACTIVITY
                and activity_accepted
                and tray_report_ready
                and effective_state == "blocked"
            ),
        }

def run_app_control() -> None:
    controller = app_controller
    if controller is None:
        return
    while not stop_event.is_set():
        with state_lock:
            rules = deepcopy(active_policy["content"].get("app_rules", []))
            policy_id = active_policy.get("policy_id") if "server_policy" in active_policy else None
            policy_version = active_policy["version"]
        try:
            controller.set_rules(rules, policy_id=policy_id, policy_version=policy_version)
            controller.scan_once()
            with state_lock:
                _applied["apps"] = policy_version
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
            restriction = observe_policy_expiry()
            policy_id = active_policy.get("policy_id") if "server_policy" in active_policy else None
        runtime.set_policy(rules, version, restriction=restriction, policy_id=policy_id)
        if not runtime.healthy():
            raise RuntimeError("DNS listener or rollback watchdog stopped unexpectedly")
        with state_lock:
            _applied["dns"] = version
        if stop_event.wait(0.5):
            return


def run_agent(
    use_tray_activity: bool = False, *, secure_pipe: bool = False,
    allowed_user_sid: str | None = None, allowed_session_id: int | None = None,
    data_dir: Path | None = None,
    command_handler: "CommandHandler | None" = None,
    dns_config: "DnsSettings | None" = None,
    policy_key: bytes | None = None,
    check_profile_erasure: bool = False,
) -> None:
    global USE_TRAY_ACTIVITY, app_controller, dns_runtime, verified_session, tray_activity
    verified_session = None
    USE_TRAY_ACTIVITY = use_tray_activity
    folder = data_dir if data_dir is not None else DEFAULT_DATA_DIR
    if policy_key is None:
        policy_key = os.environ.get("OGK_POLICY_HMAC_SECRET", "").encode("utf-8")
    device = DeviceClient.load(folder, policy_key)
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
    app_controller = AppController(
        target_user=target_user, target_session=allowed_session_id, on_blocked=record_app_event,
        on_lifecycle=record_app_lifecycle if device is not None else None,
    )
    app_controller.set_budget(budget_selectors, budgets.exhausted())
    commands: CommandConsumer | None = None
    if command_handler is not None:
        if device is None or device.command_key is None:
            raise ValueError("Re-enroll the device to load its command signing key")
        commands = CommandProcessor(
            counter_store.db_path, device.device_id, device.command_key, command_handler,
            clock=server_clock.now,
        )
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
        app_controller.bind_budget_session(listener.allowed_session_id)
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

    retiring = threading.Event()

    def watch_profile_erasure():
        from agent.ogk_agent.service.profile_erasure import prepare_erasure

        while not stop_event.is_set():
            try:
                if prepare_erasure(folder, device):
                    retiring.set()
                    request_stop()
                    return
            except (OSError, ValueError):
                logging.debug("Profile erasure check unavailable")
            if stop_event.wait(15):
                return

    worker_threads: list[threading.Thread] = []
    has_semaphore = hasattr(threading, "BoundedSemaphore")
    ipc_slots = threading.BoundedSemaphore(8) if has_semaphore else None
    ipc_threads_lock = threading.Lock() if hasattr(threading, "Lock") else None
    ipc_threads: set[threading.Thread] = set()
    time_request_slot = threading.BoundedSemaphore(2) if has_semaphore and secure_pipe and device is not None else None
    time_request_workers: set[threading.Thread] = set()

    def reply_to_time_request(client, request: dict, paired: DeviceClient, slot: "threading.BoundedSemaphore"):
        try:
            kind = request.get("type")
            if kind == "submit_time_request":
                response = forward_time_request(paired, request)
            else:
                response = forward_tray_data(paired, request)
            client.send_bytes(json.dumps(response, ensure_ascii=False).encode("utf-8"))
        except (OSError, EOFError):
            pass  # The Tray can retry with the same request key.
        finally:
            try:
                client.close()
            finally:
                slot.release()
                if ipc_threads_lock is not None:
                    with ipc_threads_lock:
                        time_request_workers.discard(threading.current_thread())

    try:
        if dns_config is not None and dns_config.enabled:
            from agent.ogk_agent.dns.runtime import DnsRuntime
            dns_runtime = DnsRuntime(dns_config, recovery_hostname=device.server_hostname if device else None,
                                     on_decision=record_dns_event)
            dns_runtime.set_policy(active_policy["content"].get("dns_rules", {}), active_policy["version"],
                                   restriction=observe_policy_expiry(), policy_id=snapshot_event_policy_id())
            dns_runtime.start()
            dns_thread = threading.Thread(target=worker, args=(run_dns_control,), name="agent-dns-policy", daemon=True)
            worker_threads.append(dns_thread)
            dns_thread.start()
        counter_args = (run_counter, TrayWatchdog()) if use_tray_activity else (run_counter,)
        timer_thread = threading.Thread(target=worker, args=counter_args, name="screen-time-counter", daemon=True)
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
            discovery_thread = threading.Thread(
                target=worker, args=(run_detected_app_sync, device),
                name="agent-app-discovery-sync", daemon=True,
            )
            worker_threads.append(discovery_thread)
            discovery_thread.start()
            if check_profile_erasure:
                erasure_thread = threading.Thread(
                    target=worker, args=(watch_profile_erasure,), name="profile-erasure", daemon=True,
                )
                worker_threads.append(erasure_thread)
                erasure_thread.start()
            if event_queue is not None:
                event_thread = threading.Thread(
                    target=worker, args=(run_event_sync, device, event_queue, stop_event, build_heartbeat_payload, commands, server_clock.observe),
                    name="agent-event-sync", daemon=True,
                )
                worker_threads.append(event_thread)
                event_thread.start()
                purge_thread = threading.Thread(
                    target=worker, args=(run_event_purge, event_queue, stop_event),
                    name="agent-event-purge", daemon=True,
                )
                worker_threads.append(purge_thread)
                purge_thread.start()
        if commands is not None and device is not None:
            from agent.ogk_agent.network.ws_client import DeviceWebSocketClient

            policy_change = threading.Event()
            announced_version = 0

            def announce_policy(version: int):
                nonlocal announced_version
                with state_lock:
                    if version > latest_policy_version():
                        announced_version = max(version, announced_version)
                        policy_change.set()

            def fetch_announced_policy():
                retry_delays = (2.0, 4.0, 8.0)
                while not stop_event.is_set():
                    if not policy_change.wait(0.5):
                        continue
                    with state_lock:
                        version = announced_version
                        policy_change.clear()
                        if version <= latest_policy_version():
                            continue
                    for attempt in range(len(retry_delays) + 1):
                        if stop_event.is_set():
                            return
                        with state_lock:
                            version = max(version, announced_version)
                            if version <= latest_policy_version():
                                break
                        retryable = False
                        try:
                            policy = device.request("/devices/policy")
                            if not stop_event.is_set():
                                submit_policy(policy, min_version=version, server_confirmed=True)
                            break
                        except HTTPError as error:
                            error.close()
                            retryable = error.code in (408, 429) or error.code >= 500
                            logging.warning("Immediate Policy sync unavailable (HTTP %s, attempt=%s)", error.code, attempt + 1)
                        except (OSError, HTTPException, ValueError) as error:
                            retryable = isinstance(error, (OSError, HTTPException))
                            logging.warning("Immediate Policy sync unavailable (%s, attempt=%s)", type(error).__name__, attempt + 1)
                        if not retryable or attempt >= len(retry_delays):
                            break
                        if stop_event.wait(retry_delays[attempt]):
                            return

            policy_thread = threading.Thread(
                target=worker, args=(fetch_announced_policy,), name="agent-policy-change", daemon=True,
            )
            worker_threads.append(policy_thread)
            policy_thread.start()
            client = DeviceWebSocketClient(
                device, commands.process, signed_commands=True,
                on_state_change=update_ws_state, on_policy_changed=announce_policy, applied_version=applied_version,
                on_server_time=server_clock.observe,
            )
            ws_thread = threading.Thread(
                target=worker, args=(client.run_forever, stop_event), name="agent-commands", daemon=True,
            )
            worker_threads.append(ws_thread)
            ws_thread.start()
        if "--demo-policy-update" in sys.argv:
            threading.Thread(target=run_demo_policy_update, name="demo-policy-update", daemon=True).start()
        def handle_ipc_connection(connection, accepted_at: float) -> None:
            global tray_activity, verified_session
            request_ready = False
            request_deadline = accepted_at + 1.0
            while not stop_event.is_set():
                try:
                    if connection.poll(0.2):
                        request_ready = True
                        break
                except (EOFError, OSError) as exc:
                    logging.warning("IPC disconnected before request: %s", exc)
                    break
                if time.monotonic() >= request_deadline:
                    break

            if stop_event.is_set():
                connection.close()
                return
            if not request_ready:
                logging.warning("IPC client idle before request; closing")
                connection.close()
                return
            #xử lý client có thể rời đi trước khi gửi request
            try:
                raw_request = connection.recv_bytes(40 * 1024 * 1024)
                if secure_pipe and isinstance(listener, SecurePipeListener):
                    listener.authorize(connection)
                    tray_pid = listener.client_pid(connection)
                    if app_controller is not None and tray_pid:
                        app_controller.bind_tray_pid(tray_pid)
                    session_changed = False
                    with state_lock:
                        session_id = listener.allowed_session_id
                        if verified_session != session_id:
                            previous_session = verified_session
                            tray_activity = None
                            verified_session = session_id
                            session_changed = True
                    if session_changed:
                        logging.info("Authenticated Tray session=%s previous=%s", session_id, previous_session)
                        app_controller.bind_session(session_id)
                request = json.loads(raw_request.decode("utf-8"))
                if not isinstance(request, dict):
                    raise ValueError("IPC request must be an object")
            except (EOFError, OSError, UnicodeError, ValueError) as exc:
                logging.warning("Rejected IPC request: %s", type(exc).__name__)
                connection.close()
                return
            logging.debug("IPC type=%s", request.get("type"))

        # IPC v1 AGREED: response cho get_status.
            if request.get("type")=="get_status":
                activity_accepted=False
                if "activity" in request:
                    if secure_pipe:
                        activity_accepted = update_tray_activity(request["activity"], sampled_at=request.get("sampled_at"),
                                                                 pid=listener.client_pid(connection),
                                                                 icon_verified_at=request.get("icon_verified_at"))
                    else:
                        activity_accepted = update_tray_activity(request["activity"])
                    if not activity_accepted:
                        sample_age = "invalid"
                        try:
                            stamp = request.get("sampled_at")
                            if type(stamp) in (int, float) and math.isfinite(stamp):
                                sample_age = round((time.monotonic()-stamp)*1000)
                        except (OverflowError, ValueError):
                            pass
                        logging.warning("Rejected malformed, expired or out-of-order Tray activity sample_age_ms=%s", sample_age)
                received_at = time.monotonic()
                data = build_status_data(activity_accepted)
                prepared_at = time.monotonic()
                if prepared_at - accepted_at > 0.5:
                    logging.warning("Slow get_status session=%s read_auth_ms=%.0f build_ms=%.0f",
                                    globals().get("verified_session"), (received_at-accepted_at)*1000, (prepared_at-received_at)*1000)
                if activity_accepted:
                    logging.info("Tray session=%s ready=%s locked=%s requested=%s reason=%s",
                                 globals().get("verified_session"), data["tray_report_ready"], request["activity"]["is_locked"],
                                 data["lock_requested"], data.get("blocked_reason"))
                if "activity" in request:
                    data["activity_accepted"] = activity_accepted
                data["time_request_available"] = time_request_slot is not None
                response ={
                    "type":"get_status",
                    "ok" : True,
                    "data": data,
                }

            elif request.get("type") in ("submit_time_request", "get_report", "get_requests", "submit_unblock_request",
                                           "get_rewards", "complete_reward"):
                if device is not None and time_request_slot is not None and time_request_slot.acquire(blocking=False):
                    # Keep the IPC listener available for Tray readiness/lock reports.
                    req_worker = threading.Thread(
                        target=reply_to_time_request, args=(connection, request, device, time_request_slot),
                        name="agent-time-request", daemon=True,
                    )
                    if ipc_threads_lock is not None:
                        with ipc_threads_lock:
                            time_request_workers.add(req_worker)
                    try:
                        req_worker.start()
                    except RuntimeError:
                        if ipc_threads_lock is not None:
                            with ipc_threads_lock:
                                time_request_workers.discard(req_worker)
                        time_request_slot.release()
                    else:
                        return
                response = {"ok": False, "error": {"code": "time_request_unavailable", "retryable": True}}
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

        def run_ipc_worker(conn, accepted_at: float) -> None:
            try:
                handle_ipc_connection(conn, accepted_at)
            except Exception:
                logging.exception("IPC worker failed")
                try:
                    conn.close()
                except OSError:
                    pass
            finally:
                if ipc_slots is not None:
                    ipc_slots.release()
                if ipc_threads_lock is not None:
                    with ipc_threads_lock:
                        ipc_threads.discard(threading.current_thread())

        while not stop_event.is_set():
            logging.debug("Waiting for Tray on %s", pipe_name)
            try:
                connection = listener.accept(stop_event) if secure_pipe else listener.accept()
            except InterruptedError:
                if stop_event.is_set():
                    break
                raise
            if stop_event.is_set():
                connection.close()
                break
            logging.debug("Tray connected")
            accepted_at = time.monotonic()
            if ipc_slots is None:
                handle_ipc_connection(connection, accepted_at)
                continue
            if not ipc_slots.acquire(timeout=0.5):
                logging.warning("IPC worker pool busy; closing connection")
                connection.close()
                continue
            ipc_worker = threading.Thread(
                target=run_ipc_worker, args=(connection, accepted_at),
                name="agent-ipc-worker", daemon=True,
            )
            if ipc_threads_lock is not None:
                with ipc_threads_lock:
                    ipc_threads.add(ipc_worker)
            try:
                ipc_worker.start()
            except RuntimeError:
                if ipc_threads_lock is not None:
                    with ipc_threads_lock:
                        ipc_threads.discard(ipc_worker)
                ipc_slots.release()
                connection.close()
    except KeyboardInterrupt:
        logging.info("Agent stopped by user") # Chỉ liên quan Ctrl+C tại terminal Agent, không phải lệnh disconnect của client.
    finally:
        request_stop()
        deadline = time.monotonic() + 8.0
        for thread in worker_threads:
            if thread.ident is not None:
                thread.join(timeout=max(0.0, deadline - time.monotonic()))
        if ipc_threads_lock is not None:
            with ipc_threads_lock:
                extra_threads = list(ipc_threads) + list(time_request_workers)
        else:
            extra_threads = list(ipc_threads) + list(time_request_workers)
        for thread in extra_threads:
            if thread.ident is not None:
                thread.join(timeout=max(0.0, deadline - time.monotonic()))
        if dns_runtime is not None:
            try:
                dns_runtime.close()
            except Exception as error:
                worker_errors.append(error)
                logging.error("DNS rollback failed; recovery backup retained (%s)", type(error).__name__)
        listener.close()
    if ipc_threads_lock is not None:
        with ipc_threads_lock:
            remaining_extra = list(ipc_threads) + list(time_request_workers)
    else:
        remaining_extra = list(ipc_threads) + list(time_request_workers)
    if retiring.is_set() and (any(thread.is_alive() for thread in worker_threads)
                              or any(thread.is_alive() for thread in remaining_extra)):
        raise RuntimeError("Agent workers still shutting down; retry pending erasure on restart")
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
