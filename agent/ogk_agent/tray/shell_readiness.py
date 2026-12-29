"""Keep potentially blocking Explorer calls off the activity/GUI paths.

A fresh successful Shell_NotifyIconGetRect is still required for every report.
A timed-out/late probe never renews readiness; two bounded workers permit one
independent replacement. If Explorer really cannot confirm the icon, fail closed.
"""
import logging
import queue
import threading
import time


class IconMonitor:
    def __init__(self, query, repair, running, *, period=.5, max_probe=1.25, max_age=2.5):
        self.query, self.repair, self.running = query, repair, running
        self.period, self.max_probe, self.max_age = period, max_probe, max_age
        self._stop = threading.Event()
        self._slots = threading.BoundedSemaphore(2)
        self._jobs = queue.Queue(maxsize=2)
        self._repair_slot = threading.Lock()
        self._lock = threading.Lock()
        self._latest = None
        self._last_result_start = -1.0
        self._last_repair = -float("inf")
        self._thread = threading.Thread(target=self._run, name="Tray-icon-monitor", daemon=True)

    def start(self):
        for i in range(2):
            threading.Thread(target=self._worker, name=f"Tray-icon-query-{i}", daemon=True).start()
        self._thread.start()

    def stop(self):
        self._stop.set()

    def proof(self):
        # Snapshot only; no Shell/Win32 calls or logging on the activity path.
        if self._stop.is_set() or not self.running():
            return None
        with self._lock:
            stamp = self._latest
        if stamp is None or time.monotonic() - stamp >= self.max_age:
            return None
        return stamp

    def _probe(self):
        started = time.monotonic()
        ok = None
        try:
            ok = bool(self.query())
        except Exception:
            logging.exception("Tray shell probe error")
        ended = time.monotonic()
        timely = ended - started < self.max_probe
        try:
            if timely and ok is not None and not self._stop.is_set() and self.running():
                with self._lock:
                    if started >= self._last_result_start:
                        self._last_result_start = started
                        self._latest = started if ok else None
                if not ok:
                    self._request_repair()
            if not timely:
                logging.warning("Tray shell probe late elapsed_ms=%.0f result=%s (discarded)", (ended-started)*1000, ok)
                if ok is False and not self._stop.is_set() and self.running():
                    self._request_repair()
        finally:
            self._slots.release()

    def _request_repair(self):
        now = time.monotonic()
        if not self.running() or self._stop.is_set() or self.proof() is not None:
            return
        if not self._repair_slot.acquire(False):
            return
        if now - self._last_repair < 2:
            self._repair_slot.release()
            return
        self._last_repair = now

        def restore():
            began = time.monotonic()
            try:
                if self.running() and not self._stop.is_set() and self.proof() is None:
                    logging.warning("Shell icon missing; attempting re-registration")
                    self.repair()
            except Exception:
                logging.exception("Tray shell repair failed")
            finally:
                self._repair_slot.release()
                logging.info("Tray shell repair elapsed_ms=%.0f", (time.monotonic()-began)*1000)
        try:
            threading.Thread(target=restore, name="Tray-icon-repair", daemon=True).start()
        except RuntimeError:
            self._repair_slot.release()

    def _worker(self):
        while not self._stop.is_set():
            try:
                self._jobs.get(timeout=.25)
            except queue.Empty:
                continue
            if self._stop.is_set():
                self._slots.release()
                return
            self._probe()

    def _run(self):
        last = time.monotonic()
        while not self._stop.is_set() and self.running():
            now = time.monotonic()
            if now - last > self.period + 1:
                logging.warning("Tray icon monitor scheduling gap_ms=%.0f", (now-last)*1000)
            last = now
            if self._slots.acquire(False):
                try:
                    self._jobs.put_nowait(True)
                except queue.Full:
                    self._slots.release()
            with self._lock:
                stamp = self._latest
            wait_sec = self.period
            if stamp is not None and (now - stamp) >= self.max_age * 0.48:
                wait_sec = min(self.period, 0.35)
            self._stop.wait(wait_sec)


class ShellNotifications:
    """Bounded one-worker queue; never block Tk or readiness on a toast."""
    def __init__(self, notify):
        self._notify = notify
        self._queue = queue.Queue(maxsize=8)
        self._stop = threading.Event()
        threading.Thread(target=self._run, name="Tray-toast", daemon=True).start()

    def submit(self, message, title, kind="notification"):
        if self._stop.is_set():
            return
        try:
            self._queue.put_nowait((message, title, kind, time.monotonic()))
        except queue.Full:
            logging.warning("Tray toast queue full kind=%s", kind)

    def stop(self):
        self._stop.set()

    def _run(self):
        while not self._stop.is_set():
            try:
                message, title, kind, queued = self._queue.get(timeout=.25)
            except queue.Empty:
                continue
            if self._stop.is_set():
                return
            began = time.monotonic()
            if began - queued > 15:
                logging.warning("Tray toast expired kind=%s", kind)
                continue
            logging.info("Tray toast begin kind=%s", kind)
            try:
                self._notify(message, title)
            except Exception:
                logging.warning("Tray toast failed kind=%s", kind, exc_info=True)
            finally:
                logging.info("Tray toast end kind=%s elapsed_ms=%.0f", kind, (time.monotonic()-began)*1000)
