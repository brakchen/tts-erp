"""解析公共 helper：费用打平、时间与金额归一化。"""


from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from tts_erp_v2.plugin.orders.repository import (
    _to_decimal,
    _ts_to_datetime,
)

log = logging.getLogger("tts_erp_v2.plugin.orders.parser")


# ── helpers ─────────────────────────────────────────────────────────


def flatten_fees(fee_list: list[dict] | None) -> list[dict]:
    """递归展开 fee_list 为扁平 [{code, amount, currency}]。"""
    if not fee_list:
        return []
    result: list[dict] = []
    for fee in fee_list:
        code = fee.get("type", "UNKNOWN")
        amount_obj = fee.get("amount") or {}
        amount = amount_obj.get("amount", "0")
        currency = amount_obj.get("currency", "")
        result.append({"code": code, "amount": amount, "currency": currency})
        result.extend(flatten_fees(fee.get("sub_fees")))
    return result


# ── 物流解析 ────────────────────────────────────────────────────────


def _parse_track_time(value: Any) -> datetime | None:
    """track_list[].time → datetime。ISO 字符串或时间戳。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return _ts_to_datetime(value)
    if isinstance(value, str):
        value = value.strip()
        if value in ("", "0"):
            return None
        try:
            numeric_value = float(value)
        except ValueError:
            numeric_value = None
        if numeric_value is not None:
            return _ts_to_datetime(numeric_value)
        try:
            dt = datetime.fromisoformat(value)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt
        except (ValueError, TypeError):
            return None
    return None


# ── 结算解析 ────────────────────────────────────────────────────────


def _parse_amount(amount_obj: dict | None) -> Decimal | None:
    """TikTok {amount, currency} 对象 → Decimal。"""
    if not amount_obj:
        return None
    return _to_decimal(amount_obj.get("amount"), field="fee_component.amount")


def _parse_iso_dt(value: str | None) -> datetime | None:
    """ISO 字符串 → datetime(UTC)。"""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt
    except (ValueError, TypeError):
        return None
