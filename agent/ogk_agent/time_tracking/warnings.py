class WarningTracker:
    def __init__(self) -> None:
        # Các mốc 10, 5 và 1 phút
        self.thresholds_seconds = (600, 300, 60)

    def check(self, previous_remaining: float, remaining: float) -> int | None:
        crossed: list[int] = []
        for threshold in self.thresholds_seconds:
            # Chỉ cảnh báo khi vừa đi qua mốc, tránh lặp mỗi giây.
            if previous_remaining > threshold >= remaining:
                crossed.append(threshold)
        if not crossed:
            return None
        # Nếu đi qua nhiều mốc, chọn mốc ít thời gian nhất.
        return min(crossed) // 60
