"""Optional Tray status extension, no window titles, paths or PID history."""
import psutil
from agent.ogk_agent.time_tracking.app_budget import AppBudgetTracker


def foreground_sample() -> dict | None:
    import win32gui
    import win32process
    import pywintypes
    try:
        window = win32gui.GetForegroundWindow()
        if window:
            _, pid = win32process.GetWindowThreadProcessId(window)
            if pid > 4:
                if psutil.Process(pid).name().casefold() == "applicationframehost.exe":
                    candidates = set()
                    def collect(child, _):
                        _, child_pid = win32process.GetWindowThreadProcessId(child)
                        if child_pid > 4 and child_pid != pid:
                            candidates.add(child_pid)
                        return True
                    win32gui.EnumChildWindows(window, collect, None)
                    if len(candidates) != 1:
                        return None
                    pid = candidates.pop()
                return {"pid": pid, "created_at": psutil.Process(pid).create_time()}
    except (OSError, psutil.Error, pywintypes.error, ValueError):
        pass
    return None


def budget_status(tracker: AppBudgetTracker) -> dict:
    if not tracker.limits:
        return {}
    return {"app_budgets": {
        group: {"limit_seconds": tracker.limits[group], "used_seconds": tracker.used[group], "remaining_seconds": tracker.remaining(group)}
        for group in tracker.limits
    }}
