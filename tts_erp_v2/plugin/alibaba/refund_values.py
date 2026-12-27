"""Safe scalar conversions shared by the 1688 refund views."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

SH = ZoneInfo("Asia/Shanghai")


def stamp(value: datetime | None) -> str | None:
    return value.astimezone(SH).isoformat() if value else None


def number(value: Any) -> int | None:
    if re.fullmatch("[0-9]{1,16}", str(value)) and int(value) <= 2**53 - 1:
        return int(value)
    return None


def obj(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def string(value: Any) -> str | None:
    return (value.strip() or None) if isinstance(value, str) else None
