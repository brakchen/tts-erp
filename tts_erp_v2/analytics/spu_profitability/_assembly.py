"""Assembly of v10 formula and projection inputs from already-read fact rows.

Single owner of the normalization "fact row dicts + unit cost/fee/FX ->
FormulaInput / ProjectionInput": the window engine (``_query_spu_roi``), the
listing reader (``_listing.py``) and the cockpit shop-daily forecasts all
assemble here, so the three paths cannot drift apart.  The daily
pre-aggregation path keeps its own assembly in ``_daily_aggregates`` until the
final integration pass.

This module is pure: no SQL, no DB sessions, no clock access.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from tts_erp_v2.analytics.spu_profitability._formula_v10 import (
    FormulaInput,
    FormulaOutput,
    ProjectionInput,
)


def row_int(value: Any) -> int:
    """Coerce a raw fact value to int; None and non-numeric values are 0."""
    try:
        return int(value) if value is not None else 0
    except (TypeError, ValueError):
        return 0


def _dec(value: Any) -> Decimal:
    return Decimal(value) if value is not None else Decimal(0)


@dataclass(frozen=True, slots=True)
class SpuWindowFacts:
    """One SPU's normalized window facts, from the window fact rows.

    Field names follow the FormulaInput concept they feed; the few facts the
    formula does not consume (``ad_count``, ``ad_first_day``/``ad_last_day``,
    ``settled_order_count``, ``refund_cancelled_*``) stay here so the row
    builder does not re-normalize the raw rows.
    """

    spend_usd: Decimal = Decimal(0)
    ad_gmv_usd: Decimal = Decimal(0)
    ad_orders: int = 0
    ad_count: int = 0
    ad_first_day: date | None = None
    ad_last_day: date | None = None
    order_count: int = 0
    settled_order_count: int = 0
    units_sold: int = 0
    sales_vnd: Decimal = Decimal(0)
    settled_net_vnd: Decimal = Decimal(0)
    settled_sales_vnd: Decimal = Decimal(0)
    unsettled_sales_vnd: Decimal = Decimal(0)
    confirmed_unsettled_refund_vnd: Decimal = Decimal(0)
    cancelled_orders: int = 0
    domestic_cancelled_orders: int = 0
    overseas_cancelled_orders: int = 0
    refund_order_count: int = 0
    cancelled_sales_vnd: Decimal = Decimal(0)
    refund_only_qty: int = 0
    refund_return_qty: int = 0
    refund_cancelled_qty: int = 0
    refund_cancelled_missing_lines: int = 0
    refund_only_vnd: Decimal = Decimal(0)
    refund_return_vnd: Decimal = Decimal(0)
    refund_cancelled_vnd: Decimal = Decimal(0)
    strict_full_loss_cancelled_qty: int = 0
    strict_full_loss_qty: int = 0
    strict_full_loss_order_count: int = 0

    def formula_input(
        self,
        *,
        unit_cost_cny: Decimal,
        usd_cny: Decimal,
        usd_vnd: Decimal,
        fee_rate: Decimal,
    ) -> FormulaInput:
        """The one FormulaInput construction for window-shaped facts."""
        return FormulaInput(
            spend_usd=self.spend_usd,
            ad_gmv_usd=self.ad_gmv_usd,
            ad_orders=self.ad_orders,
            order_count=self.order_count,
            cancelled_orders=self.cancelled_orders,
            domestic_cancelled_orders=self.domestic_cancelled_orders,
            overseas_cancelled_orders=self.overseas_cancelled_orders,
            units_sold=self.units_sold,
            strict_full_loss_cancelled_qty=self.strict_full_loss_cancelled_qty,
            strict_full_loss_qty=self.strict_full_loss_qty,
            strict_full_loss_order_count=self.strict_full_loss_order_count,
            refund_order_count=self.refund_order_count,
            refund_only_qty=self.refund_only_qty,
            refund_return_qty=self.refund_return_qty,
            sales_vnd=self.sales_vnd,
            settled_net_vnd=self.settled_net_vnd,
            settled_sales_vnd=self.settled_sales_vnd,
            unsettled_sales_vnd=self.unsettled_sales_vnd,
            confirmed_unsettled_refund_vnd=self.confirmed_unsettled_refund_vnd,
            refund_only_vnd=self.refund_only_vnd,
            refund_return_vnd=self.refund_return_vnd,
            refund_cancelled_vnd=self.refund_cancelled_vnd,
            cancelled_sales_vnd=self.cancelled_sales_vnd,
            unit_cost_cny=unit_cost_cny,
            usd_cny=usd_cny,
            usd_vnd=usd_vnd,
            unsettled_fee_rate=fee_rate,
        )


def spu_window_facts_from_rows(
    *,
    ad: Mapping[str, Any] | None = None,
    sales: Mapping[str, Any] | None = None,
    row_status: Mapping[str, Any] | None = None,
    refunds: Mapping[str, Any] | None = None,
    full_loss: Mapping[str, Any] | None = None,
) -> SpuWindowFacts:
    """Normalize the window fact rows (ads/sales/row_status/refunds/full loss).

    ``full_loss`` is any row carrying the shared classification CTE's
    ``current_strict_full_loss_*`` columns (the merged projection row in the
    window engine, the current-only loss read in the listing).  Missing rows
    and missing keys normalize to zero.
    """
    ad = ad or {}
    sales = sales or {}
    row_status = row_status or {}
    refunds = refunds or {}
    full_loss = full_loss or {}
    return SpuWindowFacts(
        spend_usd=_dec(ad.get("spend")),
        ad_gmv_usd=_dec(ad.get("gmv_ad")),
        ad_orders=row_int(ad.get("ad_orders")),
        ad_count=row_int(ad.get("ad_count")),
        ad_first_day=ad.get("ad_first_day"),
        ad_last_day=ad.get("ad_last_day"),
        order_count=row_int(sales.get("order_count")),
        settled_order_count=row_int(sales.get("settled_order_count")),
        units_sold=row_int(sales.get("units_sold")),
        sales_vnd=_dec(sales.get("sales_vnd")),
        settled_net_vnd=_dec(sales.get("settled_net_vnd")),
        settled_sales_vnd=_dec(sales.get("settled_sales_vnd")),
        unsettled_sales_vnd=_dec(sales.get("unsettled_sales_vnd")),
        confirmed_unsettled_refund_vnd=_dec(
            sales.get("confirmed_unsettled_refund_vnd")
        ),
        cancelled_orders=row_int(row_status.get("cancelled_order_count")),
        domestic_cancelled_orders=row_int(
            row_status.get("domestic_cancelled_order_count")
        ),
        overseas_cancelled_orders=row_int(
            row_status.get("overseas_cancelled_order_count")
        ),
        refund_order_count=row_int(row_status.get("refund_order_count")),
        cancelled_sales_vnd=_dec(row_status.get("cancelled_sales")),
        refund_only_qty=row_int(refunds.get("refund_only_qty")),
        refund_return_qty=row_int(refunds.get("refund_return_qty")),
        refund_cancelled_qty=row_int(refunds.get("refund_cancelled_qty")),
        refund_cancelled_missing_lines=row_int(
            refunds.get("refund_cancelled_missing_lines")
        ),
        refund_only_vnd=_dec(refunds.get("refund_only_amount")),
        refund_return_vnd=_dec(refunds.get("refund_return_amount")),
        refund_cancelled_vnd=_dec(refunds.get("refund_cancelled_amount")),
        strict_full_loss_cancelled_qty=row_int(
            full_loss.get("current_strict_full_loss_cancelled_qty")
        ),
        strict_full_loss_qty=row_int(full_loss.get("current_strict_full_loss_qty")),
        strict_full_loss_order_count=row_int(
            full_loss.get("current_strict_full_loss_order_count")
        ),
    )


def shop_daily_formula_input(
    *,
    sales: Mapping[str, Any] | None,
    full_loss: Mapping[str, Any] | None,
    unit_cost_cny: Decimal,
    vnd_per_cny: Decimal,
    fee_rate: Decimal,
) -> FormulaInput:
    """The cockpit shop-daily shape: only sales and full-loss facts exist.

    Ads, refunds and row-status facts are not read per shop-day, so they stay
    zero; ``usd_cny`` is 1 and ``usd_vnd`` is the VND-per-CNY rate, which keeps
    the VND->CNY conversion identical without an FX snapshot.
    """
    sales = sales or {}
    full_loss = full_loss or {}
    facts = SpuWindowFacts(
        order_count=row_int(sales.get("order_count")),
        units_sold=row_int(sales.get("units_sold")),
        sales_vnd=_dec(sales.get("sales_vnd")),
        settled_net_vnd=_dec(sales.get("settled_net_vnd")),
        settled_sales_vnd=_dec(sales.get("settled_sales_vnd")),
        unsettled_sales_vnd=_dec(sales.get("unsettled_sales_vnd")),
        confirmed_unsettled_refund_vnd=_dec(
            sales.get("confirmed_unsettled_refund_vnd")
        ),
        strict_full_loss_cancelled_qty=row_int(
            full_loss.get("full_loss_cancelled_qty")
        ),
        strict_full_loss_qty=row_int(full_loss.get("current_strict_full_loss_qty")),
    )
    return facts.formula_input(
        unit_cost_cny=unit_cost_cny,
        usd_cny=Decimal(1),
        usd_vnd=vnd_per_cny,
        fee_rate=fee_rate,
    )


@dataclass(frozen=True, slots=True)
class AssembledProjection:
    """One SPU's ProjectionInput plus the pre-fee amounts responses expose.

    The four pre-fee amounts are not ProjectionInput fields (the input carries
    their after-fee counterparts), but both the per-SPU row and the scope
    totals expose them directly.
    """

    input: ProjectionInput
    full_loss_exposure_unsettled_sales_cny: Decimal
    confirmed_unsettled_refund_amount_cny: Decimal
    confirmed_full_loss_exposure_refund_amount_cny: Decimal
    unresolved_unsettled_sales_cny: Decimal


def assemble_projection(
    row: Mapping[str, Any] | None,
    *,
    formula: FormulaOutput,
    fee_rate: Decimal,
    vnd_per_cny: Decimal,
) -> AssembledProjection:
    """The one raw projection row -> ProjectionInput conversion.

    Reads the merged projection row's VND columns (converted to CNY), derives
    the after-fee amounts with the shop fee rate and the COGS amounts with the
    formula's unit cost, and takes the current-window fields from the already
    computed FormulaOutput.  A missing row contributes zero facts.
    """
    row = row or {}
    unit_cost = formula.unit_cost_cny
    one_minus_fee = Decimal(1) - fee_rate

    def count(key: str) -> int:
        return row_int(row.get(key))

    def qty(key: str) -> Decimal:
        return Decimal(count(key))

    def vnd(key: str) -> Decimal:
        return _dec(row.get(key)) / vnd_per_cny

    full_loss_exposure_unsettled_sales_cny = vnd(
        "full_loss_exposure_unsettled_sales_vnd"
    )
    confirmed_unsettled_refund_amount_cny = vnd("confirmed_unsettled_refund_amount_vnd")
    confirmed_full_loss_exposure_refund_amount_cny = vnd(
        "confirmed_full_loss_exposure_refund_amount_vnd"
    )
    unresolved_unsettled_sales_cny = vnd("unresolved_unsettled_sales_vnd")
    return AssembledProjection(
        input=ProjectionInput(
            projection_basis_order_count=count("projection_basis_order_count"),
            projection_basis_qty=qty("projection_basis_qty"),
            projection_basis_sales_cny=vnd("projection_basis_sales_vnd"),
            projection_basis_refund_amount_cny=vnd(
                "projection_basis_refund_amount_vnd"
            ),
            projection_terminal_basis_order_count=count(
                "projection_terminal_basis_order_count"
            ),
            projection_terminal_basis_sales_cny=vnd(
                "projection_terminal_basis_sales_vnd"
            ),
            projection_terminal_full_loss_sales_cny=vnd(
                "projection_terminal_full_loss_sales_vnd"
            ),
            projection_terminal_full_loss_order_count=count(
                "projection_terminal_full_loss_order_count"
            ),
            projection_terminal_full_loss_qty=qty("projection_terminal_full_loss_qty"),
            projection_completed_basis_order_count=count(
                "projection_completed_basis_order_count"
            ),
            projection_completed_full_loss_order_count=count(
                "projection_completed_full_loss_order_count"
            ),
            projection_delivered_basis_order_count=count(
                "projection_delivered_basis_order_count"
            ),
            projection_delivered_full_loss_order_count=count(
                "projection_delivered_full_loss_order_count"
            ),
            unsettled_order_count=count("unsettled_order_count"),
            confirmed_unsettled_full_loss_order_count=count(
                "confirmed_unsettled_full_loss_order_count"
            ),
            confirmed_unsettled_full_loss_qty=qty("confirmed_unsettled_full_loss_qty"),
            unresolved_unsettled_order_count=count("unresolved_unsettled_order_count"),
            full_loss_exposure_unsettled_order_count=count(
                "full_loss_exposure_unsettled_order_count"
            ),
            confirmed_full_loss_exposure_order_count=count(
                "confirmed_full_loss_exposure_order_count"
            ),
            confirmed_full_loss_exposure_qty=qty("confirmed_full_loss_exposure_qty"),
            unresolved_full_loss_exposure_order_count=count(
                "unresolved_full_loss_exposure_order_count"
            ),
            unresolved_full_loss_exposure_qty=qty("unresolved_full_loss_exposure_qty"),
            unresolved_full_loss_exposure_cogs_cny=qty(
                "unresolved_full_loss_exposure_qty"
            )
            * unit_cost,
            unsettled_sales_after_fee_cny=(formula.unsettled_sales_cny * one_minus_fee),
            full_loss_exposure_unsettled_sales_after_fee_cny=(
                full_loss_exposure_unsettled_sales_cny * one_minus_fee
            ),
            confirmed_unsettled_refund_after_fee_cny=(
                confirmed_unsettled_refund_amount_cny * one_minus_fee
            ),
            confirmed_full_loss_exposure_refund_after_fee_cny=(
                confirmed_full_loss_exposure_refund_amount_cny * one_minus_fee
            ),
            unresolved_unsettled_qty=qty("unresolved_unsettled_qty"),
            unresolved_unsettled_sales_after_fee_cny=(
                unresolved_unsettled_sales_cny * one_minus_fee
            ),
            unresolved_unsettled_cogs_cny=(qty("unresolved_unsettled_qty") * unit_cost),
            settled_net_cny=formula.settled_net_cny,
            observed_full_loss_qty=qty("current_strict_full_loss_qty"),
            observed_full_loss_cost_cny=formula.strict_full_loss_cost_cny,
            current_unsettled_net_cny=formula.unsettled_net_cny,
            current_cogs_kept_cny=formula.cogs_kept_cny,
            cogs_total_cny=formula.cogs_all_cny,
            spend_cny=formula.spend_cny,
            ad_gmv_cny=formula.ad_gmv_cny,
            current_net_revenue_cny=formula.net_revenue_cny,
            current_net_profit_cny=formula.net_profit_cny,
        ),
        full_loss_exposure_unsettled_sales_cny=(full_loss_exposure_unsettled_sales_cny),
        confirmed_unsettled_refund_amount_cny=(confirmed_unsettled_refund_amount_cny),
        confirmed_full_loss_exposure_refund_amount_cny=(
            confirmed_full_loss_exposure_refund_amount_cny
        ),
        unresolved_unsettled_sales_cny=unresolved_unsettled_sales_cny,
    )
