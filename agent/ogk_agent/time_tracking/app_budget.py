"""Daily foreground usage. The caller owns the clock and state lock."""
from datetime import date
import math


class AppBudgetTracker:
    def __init__(self, day: date, saved: dict[str, float]) -> None:
        self.day = day
        self.used = {group: saved.get(group, 0.0) for group in ("study", "game")}
        if any(not math.isfinite(value) or value < 0 for value in self.used.values()):
            raise ValueError("Invalid group usage")
        self.limits: dict[str, int | None] = {}

    def configure(self, limits: dict[str, int | None]) -> None:
        # Removing and re-adding a group must not refund today's usage.
        if any(group not in self.used or (cap is not None and (type(cap) is not int or cap < 0))
               for group, cap in limits.items()):
            raise ValueError("Invalid group budget")
        self.limits = limits.copy()

    def update(self, day: date, elapsed: float, group: str | None, *, active: bool) -> None:
        if not math.isfinite(elapsed) or elapsed < 0:
            raise ValueError("Invalid elapsed time")
        if day > self.day:
            self.day = day
            self.used = dict.fromkeys(self.used, 0.0)
        if active and group is not None and group in self.limits:
            if self.remaining(group) != 0:
                self.used[group] += elapsed

    def remaining(self, group: str) -> float | None:
        limit = self.limits[group]
        if limit is None:
            return None
        # Floating-point accumulation must not defer enforcement by a full tick.
        left = limit - self.used[group]
        return 0.0 if left <= 1e-6 else left

    def exhausted(self) -> frozenset[str]:
        return frozenset(group for group in self.limits if self.remaining(group) == 0)
