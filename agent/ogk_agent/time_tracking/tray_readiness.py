"""Điều kiện nghiệp vụ để Counter sử dụng báo cáo từ Tray."""


def can_use_tray_report(
    icon_ready: bool, report_age: float, timeout_seconds: float
) -> bool:
    # SELF-CODE: kết hợp hai điều kiện, trả bool thay vì tuple.
    return icon_ready and (report_age <= timeout_seconds)


class TrayWatchdog:
    """Freshness gates accounting. A separate bounded retry phase guards service shutdown."""

    def __init__(self, cycle_seconds=3.0, retry_seconds=0.35):
        self.window = cycle_seconds + retry_seconds
        self.recovering_since = None

    def decide(self, now, report, peer="unknown"):
        import logging
        if report is not None and not report["icon_ready"]:
            return "stop"
        if self.recovering_since is None:
            self.recovering_since = now
            logging.warning("Tray recovery started peer=%s; accounting suspended, policies retained", peer)
        # A confirmed exit gets one opportunity for the new logon task to reconnect.
        # Otherwise allow one blocked OS call plus one independent replacement attempt.
        attempts = 1 if peer == "exited" else 2
        if now - self.recovering_since >= attempts * self.window:
            return "stop"
        return "recover"

    def fresh(self, now):
        import logging
        if self.recovering_since is not None:
            logging.info("Tray recovered after %.2fs; stale interval excluded", now - self.recovering_since)
            self.recovering_since = None
            return True
        return False
