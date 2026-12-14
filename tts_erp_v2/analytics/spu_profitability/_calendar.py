"""The calendar shared by profitability windows, daily facts and forecasts."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

REPORTING_TIMEZONE = ZoneInfo("Asia/Ho_Chi_Minh")


def history_end(
    now: datetime, start: date | None, end: date | None, *, legacy: bool
) -> date | None:
    """Only a legacy unbounded request can opt out of the current reporting day."""
    if legacy and start is None and end is None:
        return now.astimezone(REPORTING_TIMEZONE).date() - timedelta(days=1)
    return end
