"""Per-process tracking transport budget, shared across serial shop jobs."""
from __future__ import annotations

import math
import time
from contextvars import ContextVar
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime


def retry_delay(value: str | None, now: datetime | None = None) -> float:
    if not value:
        return 60
    try:
        delay = float(value)
        if not math.isfinite(delay) or delay < 0:
            return 60
    except ValueError:
        try:
            delay = (parsedate_to_datetime(value) - (now or datetime.now(UTC))).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return 60
    return max(1, delay)


class Gate:
    def __init__(self, clock=time.monotonic, sleep=time.sleep):
        self.clock = clock
        self.sleep = sleep
        self.next_start = 0.0
        self.attempts = 0
        self.blocked_until = 0.0
        self.stopped = False
        self.check = None

    def acquire(self) -> None:
        while (delay := max(self.next_start, self.blocked_until) - self.clock()) > 0:
            self.sleep(delay)
        self.next_start = self.clock() + 0.25
        self.attempts += 1


active: ContextVar[Gate | None] = ContextVar("tracking_transport", default=None)
round_gate: ContextVar[Gate | None] = ContextVar("tracking_round", default=None)
