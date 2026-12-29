"""Age of a server-confirmed policy, with a durable clock watermark."""

from dataclasses import dataclass
import math
from typing import Literal


VALIDITY_SECONDS = 7 * 24 * 60 * 60
# Tolerate small wall/monotonic differences without granting extra time.
CLOCK_TOLERANCE_SECONDS = 2.0
ExpiryReason = Literal["policy_unconfirmed", "policy_expired", "policy_clock_rollback"]


@dataclass(frozen=True)
class PolicyConfirmation:
    confirmed_at: float
    observed_until: float
    clock_rollback: bool = False


class PolicyExpiry:
    def __init__(self, confirmation: PolicyConfirmation | None, *, wall: float, monotonic: float):
        self._confirmation = confirmation
        self._wall_floor = wall
        self._monotonic = monotonic
        if confirmation is not None:
            self._wall_floor = confirmation.observed_until
            self.observe(wall=wall, monotonic=monotonic)

    @property
    def confirmation(self) -> PolicyConfirmation | None:
        return self._confirmation

    def observe(self, *, wall: float, monotonic: float) -> ExpiryReason | None:
        confirmation = self._confirmation
        if confirmation is None:
            return "policy_unconfirmed"
        rollback = confirmation.clock_rollback or wall < self._wall_floor - CLOCK_TOLERANCE_SECONDS
        self._wall_floor = max(self._wall_floor, wall)
        # Keep aging while Windows wall time moves backwards or stalls.
        observed = max(wall, confirmation.observed_until + max(0.0, monotonic - self._monotonic))
        self._monotonic = max(self._monotonic, monotonic)
        self._confirmation = PolicyConfirmation(confirmation.confirmed_at, observed, rollback)
        if rollback:
            return "policy_clock_rollback"
        if observed - confirmation.confirmed_at >= VALIDITY_SECONDS:
            return "policy_expired"
        return None

    @staticmethod
    def restore(confirmed_at: float | None, observed_until: float | None,
                clock_rollback: bool) -> PolicyConfirmation | None:
        if not isinstance(confirmed_at, (int, float)) or not isinstance(observed_until, (int, float)):
            return None
        if not (math.isfinite(confirmed_at) and math.isfinite(observed_until)
                and 0 < confirmed_at <= observed_until):
            return None
        return PolicyConfirmation(confirmed_at, observed_until, clock_rollback)
