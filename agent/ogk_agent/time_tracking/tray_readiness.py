"""Điều kiện nghiệp vụ để Counter sử dụng báo cáo từ Tray."""


def can_use_tray_report(
    icon_ready: bool, report_age: float, timeout_seconds: float
) -> bool:
    # SELF-CODE: kết hợp hai điều kiện, trả bool thay vì tuple.
    return icon_ready and (report_age <= timeout_seconds)
