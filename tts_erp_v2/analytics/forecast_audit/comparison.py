"""Read the latest paired V15/V16 aggregates in one consistent snapshot."""

from __future__ import annotations

from typing import Any

from sqlalchemy import BigInteger, column, select, table
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability import consistent_read_snapshot

COMPARISON_SCOPES = ("signed_all", "whole", "signed_unbilled", "signed_d14")
MAX_DAILY_ROWS = 100

# Project aggregate fields explicitly. The views own pairing and scoring.
_SUMMARY = table(
    "profit_forecast_comparison_summary",
    column("shop_pk", BigInteger),
    column("scope"),
    column("complete_shop_days"),
    column("backfill_shop_days"),
    column("incomplete_shop_days"),
    column("empty_shop_days"),
    column("tie_shop_days"),
    *(
        column(f"{model}_{metric}")
        for model in ("v15", "v16")
        for metric in (
            "wape_pct",
            "mae_cny",
            "bias_cny",
            "win_shop_days",
            "stress_coverage_pct",
        )
    ),
    schema="reporting",
)
_DAILY = table(
    "profit_forecast_comparison_daily",
    column("as_of_date"),
    column("shop_pk", BigInteger),
    column("scope"),
    column("baseline_run_id"),
    column("shadow_run_id"),
    column("is_backfill"),
    column("order_count", BigInteger),
    column("confirmed_count", BigInteger),
    column("complete"),
    column("actual_cny"),
    column("matched_actual_cny"),
    *(
        column(f"{prefix}{model}_{metric}_cny")
        for prefix in ("", "matched_")
        for model in ("v15", "v16")
        for metric in ("expected", "stress", "bias", "abs_error", "stress_bias")
    ),
    schema="reporting",
)


def compare_forecasts(
    session: Session, *, scope: str, shop_pk: int | None, daily: int | None
) -> dict[str, Any]:
    """Return one all-time summary and optionally the newest shop-days."""
    if shop_pk is not None and not 1 <= shop_pk <= 2**63 - 1:
        raise ValueError("--shop-pk must be a positive bigint")
    if daily is not None and not 1 <= daily <= MAX_DAILY_ROWS:
        raise ValueError(f"--daily must be between 1 and {MAX_DAILY_ROWS}")

    # The NULL shop row is the cross-shop summary. Daily rows have actual shop IDs.
    summary = select(_SUMMARY).where(
        _SUMMARY.c.scope == scope, _SUMMARY.c.shop_pk == shop_pk
    )
    with consistent_read_snapshot(session) as calculated_at:
        row = session.execute(summary).mappings().one_or_none()
        report: dict[str, Any] = {
            "calculated_at": calculated_at,
            "summary": dict(row) if row is not None else None,
        }
        if daily is not None:
            d = _DAILY.c
            details = select(
                _DAILY, (d.order_count - d.confirmed_count).label("unconfirmed_count")
            ).where(d.scope == scope)
            if shop_pk is not None:
                details = details.where(d.shop_pk == shop_pk)
            details = details.order_by(
                d.as_of_date.desc(), d.shop_pk, d.baseline_run_id, d.shadow_run_id
            ).limit(daily)
            report["daily"] = [dict(r) for r in session.execute(details).mappings()]
        return report
