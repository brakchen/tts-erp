"""上游 payload 的纯解析与类型转换（金额、时间、ID），不触碰数据库。"""


from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from ._constants import ParseError


def _epoch_seconds_to_utc(seconds: int | None):
    if seconds is None or seconds <= 0:
        return None
    try:
        return datetime.fromtimestamp(_safe_int(seconds), tz=UTC)
    except (TypeError, ValueError, OverflowError):
        return None


def _to_decimal(v) -> Decimal | None:
    if v is None or v == "":
        return None
    try:
        return Decimal(str(v))
    except Exception:  # noqa: BLE001
        return None


def _money_of(
    value, *, fallback_currency: str | None = None
) -> tuple[Decimal | None, str | None]:
    """Coerce a TikTok 202309 money field to ``(amount, currency)``.

    Live 202309 ``/payments`` payloads carry amounts as NESTED objects
    ``{"value": "3928553", "currency": "VND"}`` — reading them as flat
    scalars silently drops the field (audit 2026-09-05: every
    ``finance.payouts`` row had amount=NULL currency=NULL). Older / legacy
    shapes (statements payloads, test fixtures) are flat scalars with a
    sibling top-level ``currency``. Handles both.
    """
    if isinstance(value, dict):
        return _to_decimal(value.get("value")), value.get(
            "currency"
        ) or fallback_currency
    return _to_decimal(value), fallback_currency


def _safe_int(value: Any, default: int = 0) -> int:
    """Coerce to int without raising; ``None``/garbage → ``default``."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_payout(raw: dict) -> dict:
    pid = raw.get("payment_id") or raw.get("id")
    if not pid:
        raise ParseError("payment_id missing")
    # Live 202309 payments: ``amount`` == ``settlement_amount`` ==
    # ``payment_amount_before_exchange`` (exchange_rate="1" for VND
    # stores), all nested objects. Prefer the top-level ``amount`` and
    # fall back to ``settlement_amount`` for payloads that omit it.
    amount, currency = _money_of(
        raw.get("amount"), fallback_currency=raw.get("currency")
    )
    if amount is None:
        amount, currency = _money_of(
            raw.get("settlement_amount"), fallback_currency=raw.get("currency")
        )
    return {
        "external_payout_id": str(pid),
        "status": raw.get("payment_status") or raw.get("status"),
        "currency": currency,
        "amount": amount,
        "source_created_at": _epoch_seconds_to_utc(raw.get("create_time")),
        "source_updated_at": _epoch_seconds_to_utc(raw.get("update_time")),
    }


def _parse_statement(raw: dict, payout_id: int) -> dict:
    sid = raw.get("id") or raw.get("statement_id")
    if not sid:
        raise ParseError("statement_id missing")
    period = raw.get("period") or {}
    return {
        "payout_id": payout_id,
        "external_statement_id": str(sid),
        "statement_time": _epoch_seconds_to_utc(raw.get("statement_time")),
        "period_start": period.get("start_date"),
        "period_end": period.get("end_date"),
        "currency": raw.get("currency"),
    }


def _parse_transaction(raw: dict) -> dict:
    tid = raw.get("transaction_id") or raw.get("id")
    if not tid:
        raise ParseError("transaction_id missing")
    # 202309 transaction payloads carry NO ``transaction_time``; the
    # authoritative timestamp is ``order_create_time`` (also the endpoint's
    # required sort_field). The archived migration mapped it the same way;
    # pre-audit the column stayed NULL for every row.
    return {
        "external_transaction_id": str(tid),
        "transaction_time": _epoch_seconds_to_utc(
            raw.get("transaction_time") or raw.get("order_create_time")
        ),
    }
