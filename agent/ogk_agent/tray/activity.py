"""Windows Tray activity reports and Agent IPC polling."""

import json
import threading
import logging

from PIL import Image, ImageDraw

from agent.ogk_agent.ipc.client import PIPE_NAME, connect_pipe
from agent.ogk_agent.service.workstation import lock_workstation
from agent.ogk_agent.time_tracking.idle import get_idle_seconds
from agent.ogk_agent.time_tracking.session import is_session_locked


TIMEOUT_SEC = 3        # quá 3 giây không trả lời -> timeout
POLL_SEC = 1           # chu kỳ hỏi Agent
CONNECT_ERRORS = {
    "agent_not_running": "Agent chưa chạy (không thấy pipe)",
    "timeout": f"Agent không trả lời sau {TIMEOUT_SEC} giây",
    "connection_lost": "Kết nối tới Agent bị ngắt giữa chừng",
    "connect_error": "Không kết nối được tới Agent",
    "bad_response": "Phản hồi của Agent không phải JSON hợp lệ",
    "activity_error":"Không đọc được trạng thái phiên người dùng",
    "tray_not_ready": "Biểu tượng khay chưa sẵn sàng",
}


_foreground_slot = threading.BoundedSemaphore(1)


def bounded_foreground(read, wait=0.08):
    """Never queue behind an old UWP enumeration or reuse a late result."""
    if not _foreground_slot.acquire(False):
        return None
    done = threading.Event()
    result = None

    def sample():
        nonlocal result
        try:
            result = read()
        except Exception:
            logging.exception("Optional foreground sample failed")
        finally:
            _foreground_slot.release()
            done.set()

    try:
        threading.Thread(target=sample, name="Tray-foreground", daemon=True).start()
    except RuntimeError:
        _foreground_slot.release()
        return None
    if done.wait(wait):
        return result
    logging.warning("Foreground sample missed deadline; reporting activity without app")
    return None


# ---------------------------------------------------------------- IPC client
def send_command(cmd_type: str, *, icon_ready: bool = False, payload: dict | None = None,
                 include_foreground: bool = False, deadline=None, trace=None, icon_proof=None,
                 conn_holder: list | None = None):
    """
    Gửi {"type": cmd_type}. Trả về (response_dict, None) nếu có phản hồi JSON,
    hoặc (None, mã_lỗi) nếu lỗi kết nối / timeout (khi đó Agent không trả JSON).
    """
    from time import monotonic
    started = monotonic()
    if deadline is None:
        deadline = started + TIMEOUT_SEC
    phase = "start"
    def stage(name):
        nonlocal phase
        phase = name
        if trace is not None:
            trace(name)
    request:dict[str, object]={**(payload or {}), "type":cmd_type}
    if cmd_type =="get_status":
        # Chỉ báo hoạt động sau khi callback tạo icon xác nhận sẵn sàng.
        if icon_ready is not True:
            return None, "tray_not_ready"
        if icon_proof is not None and icon_proof() is None:
            return None, "tray_not_ready"
        try:
            stage("WTS")
            request["sampled_at"] = started
            locked = is_session_locked()
            stage("idle")
            request["activity"]={
                "idle_seconds":0.0 if locked else get_idle_seconds(),
                "is_locked":locked,
                "icon_ready": True,
            }
            if include_foreground and not request["activity"]["is_locked"]:
                stage("foreground")
                from agent.ogk_agent.ipc.app_budget import foreground_sample
                request["activity"]["foreground"] = bounded_foreground(foreground_sample)
        except OSError:
            logging.exception("Tray session sample failed")
            return None, "activity_error"
    try:
        sampled = monotonic()
        if cmd_type == "get_status" and sampled >= deadline:
            logging.warning("Tray sampling timeout elapsed_ms=%.0f", (sampled-started)*1000)
            return None, "timeout"
        stage("connect")
        conn = connect_pipe(PIPE_NAME)
        connected = monotonic()
    except FileNotFoundError:
        return None, "agent_not_running"
    except OSError as exc:
        logging.debug("Pipe connect failed phase=%s winerror=%s", phase, getattr(exc, "winerror", None))
        if getattr(exc, "winerror", None) in (109, 232, 233):
            if cmd_type == "get_status":
                logging.info("Tray pipe closing phase=%s winerror=%s", phase, exc.winerror)
            return None, "connection_lost"
        return None, "connect_error"

    try:
        if conn_holder is not None:
            conn_holder[0] = conn
        with conn:
            if cmd_type == "get_status" and connected >= deadline:
                return None, "timeout"
            if cmd_type == "get_status" and icon_proof is not None:
                proof = icon_proof()
                if proof is None or monotonic() - min(proof, started) >= TIMEOUT_SEC:
                    return None, "tray_not_ready"
                # Preserve WTS sample ordering; Service caps readiness by shell proof separately.
                request["icon_verified_at"] = proof
            stage("send")
            conn.send_bytes(json.dumps(request).encode("utf-8"))
            sent = monotonic()
            stage("poll")
            budget = deadline - sent if cmd_type == "get_status" else (
                30 if cmd_type == "complete_reward" else (
                    16 if cmd_type in ("get_report", "get_requests", "get_rewards", "submit_time_request", "submit_unblock_request")
                    else TIMEOUT_SEC
                )
            )
            ready = budget > 0 and conn.poll(budget)
            polled = monotonic()
            if ready:
                stage("receive")
                max_bytes = 262144 if cmd_type == "get_status" else 4 * 1024 * 1024
                raw = conn.recv_bytes(max_bytes)
            ended = monotonic()
            if cmd_type == "get_status" and (not ready or ended - started > 1):
                logging.warning("Tray phases ms sample=%.0f connect=%.0f send=%.0f poll=%.0f recv=%.0f ready=%s",
                                (sampled-started)*1000, (connected-sampled)*1000, (sent-connected)*1000,
                                (polled-sent)*1000, (ended-polled)*1000, ready)
            if not ready or (cmd_type == "get_status" and ended >= deadline):
                return None, "timeout"
        return json.loads(raw.decode("utf-8")), None
    except (EOFError, OSError) as exc:
        logging.debug("Pipe exchange lost phase=%s winerror=%s", phase, getattr(exc, "winerror", None))
        if cmd_type == "get_status" and getattr(exc, "winerror", None) in (109, 232, 233):
            logging.info("Tray pipe closing phase=%s winerror=%s", phase, exc.winerror)
        return None, "connection_lost"
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, "bad_response"
    finally:
        if conn_holder is not None:
            conn_holder[0] = None

def handle_lock_request(response:object)->None:
    if not isinstance(response, dict):
        return
    if response.get("ok") is not True:
        return
    data=response.get("data")
    if not isinstance(data, dict):
        return
    if data.get("lock_requested") is not True or data.get("is_locked") is True:
        return
    try:
        if not is_session_locked():
            logging.info("Windows lock requested physical=%s", lock_workstation())
    except OSError as exc:
        logging.error("Windows lock failed: %s", exc)
def icon_registered(icon) -> bool:
    """Query the shell registration, including icons in the overflow panel."""
    import ctypes as ct
    from ctypes import wintypes as wt

    class IconId(ct.Structure):
        _fields_ = [("size", wt.DWORD), ("hwnd", wt.HWND), ("uid", wt.UINT), ("guid", ct.c_byte * 16)]

    hwnd = getattr(icon, "_hwnd", None)
    if not icon.visible or not hwnd:
        return False
    # pystray 0.19.5 passes hID to NOTIFYICONDATAW, whose actual uID stays zero.
    key = IconId(ct.sizeof(IconId), hwnd, 0)
    rect = wt.RECT()
    return ct.windll.shell32.Shell_NotifyIconGetRect(ct.byref(key), ct.byref(rect)) >= 0


class AgentPoller(threading.Thread):
    """Luồng nền hỏi get_status định kỳ, giữ kết quả mới nhất cho giao diện đọc."""

    def __init__(self, icon_ready: threading.Event) -> None:
        super().__init__(daemon=True)
        self._icon_ready = icon_ready
        self.icon_present = None
        self.icon_proof = None
        self._received = None
        self._slots = threading.BoundedSemaphore(3)
        self._lock_inflight = threading.Lock()
        self._last_lock_dispatch = 0.0
        self._lock = threading.Lock()
        self._latest = (None, "agent_not_running")
        self._stop_event = threading.Event()
        import queue
        self._jobs = queue.Queue(maxsize=3)
        self._workers_started = False

    def _dispatch_lock(self, response, started) -> None:
        from time import monotonic
        data = response.get("data") if isinstance(response, dict) else None
        if (not isinstance(data, dict) or data.get("lock_requested") is not True
                or data.get("is_locked") is True):
            return
        if not self._icon_ready.is_set() or self._stop_event.is_set():
            return
        now = monotonic()
        if now - started >= TIMEOUT_SEC:
            logging.warning("Tray lock path skipped; sample stale elapsed_ms=%.0f", (now - started) * 1000)
            return
        if now - self._last_lock_dispatch < 1.5:
            return
        if not self._lock_inflight.acquire(blocking=False):
            return
        self._last_lock_dispatch = now

        def run_lock():
            try:
                if self._icon_ready.is_set() and not self._stop_event.is_set():
                    handle_lock_request(response)
            except Exception:
                logging.exception("Tray lock dispatch failed")
            finally:
                self._lock_inflight.release()

        try:
            threading.Thread(target=run_lock, name="Tray-lock", daemon=True).start()
        except RuntimeError:
            self._lock_inflight.release()
            raise

    def _ensure_workers(self):
        if self._workers_started:
            return
        import queue

        def worker():
            while not self._stop_event.is_set():
                try:
                    job = self._jobs.get(timeout=.25)
                except queue.Empty:
                    continue
                job()

        for i in range(3):
            threading.Thread(target=worker, name=f"Tray-status-{i}", daemon=True).start()
        self._workers_started = True

    def _attempt(self, include_foreground):
        # Replacement workers prevent one stalled Explorer, WTS or pipe call from starving activity.
        # Workers only return data. A late worker cannot lock or update the UI.
        from time import monotonic
        self._ensure_workers()
        if not self._slots.acquire(blocking=False):
            return None, "timeout"
        done = threading.Event()
        start = monotonic()
        phase = "worker-start"
        result = (None, "activity_error")
        conn_holder = [None]

        def stage(name):
            nonlocal phase
            phase = name

        def exchange():
            nonlocal result, phase
            try:
                if self._stop_event.is_set() or monotonic() - start >= TIMEOUT_SEC:
                    result = (None, "timeout")
                    return
                phase = "icon-proof"
                if self.icon_proof is not None and self.icon_proof() is None:
                    result = (None, "tray_not_ready")
                    return
                if self.icon_present is not None and not self.icon_present():
                    result = (None, "tray_not_ready")
                    return
                if self._stop_event.is_set() or monotonic() - start >= TIMEOUT_SEC:
                    result = (None, "timeout")
                    return
                phase = "sample/pipe"
                kwargs = {"icon_ready": self._icon_ready.is_set(), "deadline": start + TIMEOUT_SEC,
                          "trace": stage, "conn_holder": conn_holder}
                if self.icon_proof is not None:
                    kwargs["icon_proof"] = self.icon_proof
                if include_foreground:
                    kwargs["include_foreground"] = True
                result = send_command("get_status", **kwargs)
            except Exception:
                logging.exception("Tray cycle failed phase=%s", phase)
            finally:
                self._slots.release()
                done.set()

        import queue
        try:
            self._jobs.put_nowait(exchange)
        except queue.Full:
            self._slots.release()
            return None, "timeout"
        launched = monotonic()
        if not done.wait(max(0, TIMEOUT_SEC - (launched - start))) or monotonic() - start >= TIMEOUT_SEC:
            ended = monotonic()
            stale_conn = conn_holder[0]
            if stale_conn is not None:
                try:
                    stale_conn.close()
                except OSError:
                    pass
            logging.warning("Tray cycle deadline phase=%s elapsed_ms=%.0f enqueue_ms=%.0f wait_ms=%.0f",
                            phase, (ended-start)*1000, (launched-start)*1000, (ended-launched)*1000)
            return None, "timeout"
        return result

    def run(self) -> None:
        self._ensure_workers()
        include_foreground = False
        while not self._stop_event.is_set():
            # Có thể dừng trong lúc chờ icon, không gửi IPC quá sớm.
            if not self._icon_ready.wait(0.2):
                continue
            if self._stop_event.is_set():
                break
            from time import monotonic
            started = monotonic()
            try:
                result = self._attempt(include_foreground)
                response, error = result
                data = response.get("data") if isinstance(response, dict) else None
                if isinstance(data, dict) and data.get("activity_accepted") is False:
                    result = (None, "activity_error")
                    response, error, data = None, "activity_error", None
                include_foreground = isinstance(data, dict)
                if (not error and isinstance(data, dict) and data.get("lock_requested") is True
                        and self._icon_ready.is_set() and not self._stop_event.is_set()):
                    self._dispatch_lock(response, started)
            except Exception:
                logging.exception("Tray activity cycle failed")
                result = (None, "activity_error")
            with self._lock:
                changed = result[1] != self._latest[1]
                self._latest = result
                self._received = started
            if changed:
                logging.info("Tray IPC transition error=%s elapsed=%.2fs", result[1], monotonic() - started)
            delay = 0.35 if result[1] else POLL_SEC
            self._stop_event.wait(max(0.1, delay - (monotonic() - started)))

    def latest(self):
        from time import monotonic
        with self._lock:
            if self._received is not None and monotonic() - self._received >= 6:
                return None, "timeout"
            return self._latest

    def stop(self) -> None:
        self._stop_event.set()
        if self.is_alive() and threading.current_thread() is not self:
            self.join(timeout=4.0)


# ---------------------------------------------------------------- Icon
def make_icon_image(color: str = "#2e8b57") -> Image.Image:
    img = Image.new("RGB", (64, 64), "white")
    draw = ImageDraw.Draw(img)
    draw.ellipse((6, 6, 58, 58), fill=color)
    draw.text((24, 22), "OG", fill="white")
    return img

def block_event_text(data: dict) -> str:
    event = data.get("last_block_event")
    if isinstance(event, dict) and event.get("reason"):
        return f"Sự kiện: {event['reason']}"
    return ""
