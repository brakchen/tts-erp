"""Shared daily-fact core of the SPU profitability readers.

The three daily products -- the daily net profit/ROI, the full native
``SpuDailyFacts`` read and the scope-level daily counts -- all align
multi-source facts on ``(spu_pk, day)`` over one scope window.  This module
owns that shared shape exactly once: the reporting window and the
projection parameters, the catalog sets, the ``(spu_pk, day)`` alignment
and the native-field normalization.

The products keep their own query packages: the daily profit/ROI read does
not pay for the row-status and refund queries only the full facts need, and
the scope counts keep their own (shop, day) global-dedup aggregation.  What
the products share is the semantics, not the SQL bundle.

The window engine primitives (``_window_dates``, ``_row_int``, the status
constants) are imported directly from their owning modules, so there is still
exactly one definition of each without importing ``_implementation``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, tzinfo
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability._assembly import row_int as _row_int
from tts_erp_v2.analytics.spu_profitability._context import (
    _CASE_COMPLETED_STATUSES,
    _DELIVERY_TERMINAL_ORDER_STATUSES,
    _DELIVERY_TERMINAL_SHIPMENT_STATUSES,
    _TRACK_ACTION_CODE_DELIVERED,
    _TRACK_ACTION_CODE_OVERSEAS,
    _TRACK_ACTION_CODE_RETURNED_TO_SELLER,
    _ad_window_dates,
    _shop_reporting_timezone,
    _window_dates,
)
from tts_erp_v2.analytics.spu_profitability._projection import ProjectionPolicy
from tts_erp_v2.analytics.spu_profitability._selection import (
    selected_spu_query,
    wide_spu_query,
)
from tts_erp_v2.analytics.spu_profitability._types import (
    ProfitScope,
    SpuDailyFacts,
)
from tts_erp_v2.db.constants import PAID_SALES_ORDER_STATUSES


def scope_reporting_timezone(sess: Session, scope: ProfitScope) -> tzinfo:
    """Share one Vietnam calendar across single-shop and cross-shop readers."""
    return _shop_reporting_timezone(sess, shop_pk=scope.shop_pk)


def daily_scope_catalog(
    sess: Session, scope: ProfitScope
) -> Sequence[Mapping[str, Any]]:
    """Read the same authorized catalog the window path reads for one scope."""

    query = selected_spu_query(
        selection=scope.effective_selection,
        shop_pk=scope.shop_pk,
        catalog_search=None,
        active_only=not scope.include_inactive,
    )
    return list(sess.execute(query.statement, query.params).mappings().all())


def wide_scope_catalog(
    sess: Session, scope: ProfitScope
) -> Sequence[Mapping[str, Any]]:
    """Read the wide (大盘) catalog of one scope: no directory filter.

    Same shop and same authorization as the listing catalog, but every
    catalog filter (status, spu_ids, focused membership, search text) is
    dropped.  The window totals use exactly this set, so the daily facts
    of a scope must be able to cover it.
    """

    query = wide_spu_query(shop_pk=scope.shop_pk, only_spu_pk=None)
    return list(sess.execute(query.statement, query.params).mappings().all())


def counting_scope_pks(sess: Session, scope: ProfitScope) -> list[int]:
    """Read the SPU set the scope-level counts are defined over.

    Every SPU of the scope's shop(s) regardless of the catalog status: the
    non-active SPUs carry real orders, and a day pre-aggregation job cannot
    know the query window's row set in advance.  The selection relation of
    the scope still applies, so an exact or focused scope counts only its
    own SPUs.
    """

    query = selected_spu_query(
        selection=scope.effective_selection,
        shop_pk=scope.shop_pk,
        catalog_search=None,
        active_only=False,
    )
    return [
        int(cat["spu_pk"])
        for cat in sess.execute(query.statement, query.params).mappings().all()
    ]


def daily_window(
    sess: Session, scope: ProfitScope
) -> tuple[tzinfo, datetime | None, datetime | None]:
    """The reporting timezone and the UTC window bounds of one scope."""

    reporting_tz = scope_reporting_timezone(sess, scope)
    ws_dt, we_dt = _window_dates(
        scope.start_date, scope.end_date, reporting_tz
    )
    return reporting_tz, ws_dt, we_dt


def daily_common_params(
    *,
    ws_dt: datetime | None,
    we_dt: datetime | None,
    reporting_tz: tzinfo,
    selected_pks: Sequence[int] | None = None,
) -> dict[str, Any]:
    """The shared bind parameters of the daily fact SQL of one window.

    ``selected_pks`` is left out (not bound as ``None``) for the scope-count
    queries, which bind ``pks`` instead.
    """

    st0, st1 = _CASE_COMPLETED_STATUSES
    params: dict[str, Any] = {
        "paid_statuses": list(PAID_SALES_ORDER_STATUSES),
        "st0": st0,
        "st1": st1,
        "ws": ws_dt,
        "we": we_dt,
        "reporting_timezone": getattr(reporting_tz, "key", "UTC"),
    }
    if selected_pks is not None:
        params["selected_pks"] = selected_pks
    return params


def daily_projection_params(
    *,
    selected_pks: Sequence[int],
    reporting_tz: tzinfo,
    ws_dt: datetime | None,
    we_dt: datetime | None,
    body_ws_dt: datetime | None,
    body_we_dt: datetime | None,
    calculated_at: datetime,
) -> dict[str, Any]:
    """Build the projection parameters the daily facts and counts share.

    The current window, the projection sample and the projection target are
    the ones the window path derives, so both paths classify the same orders.
    The body window bounds the orders the projection chain even looks at: the
    window path reads every order of the selected SPUs and marks the current
    ones, the daily path reads only the current ones.  Both select the same
    current-window orders.
    """

    st0, st1 = _CASE_COMPLETED_STATUSES
    projection_policy = ProjectionPolicy(lookback_days=30)
    projection_window = projection_policy.window(calculated_at, reporting_tz)
    sample_start, sample_end = _window_dates(
        projection_window.sample_start,
        projection_window.sample_end,
        reporting_tz,
    )
    _, as_of_end = _window_dates(
        projection_window.as_of, projection_window.as_of, reporting_tz
    )
    return {
        "selected_pks": selected_pks,
        "paid_statuses": list(PAID_SALES_ORDER_STATUSES),
        "st0": st0,
        "st1": st1,
        "ws": body_ws_dt,
        "we": body_we_dt,
        "reporting_timezone": getattr(reporting_tz, "key", "UTC"),
        "projection_sample_start": sample_start,
        "projection_sample_end": sample_end,
        "projection_as_of_end": as_of_end,
        "projection_target_start": ws_dt,
        "projection_target_end": we_dt,
        "current_start": ws_dt,
        "current_end": we_dt,
        "delivery_terminal_order_statuses": list(
            _DELIVERY_TERMINAL_ORDER_STATUSES
        ),
        "delivery_terminal_shipment_statuses": list(
            _DELIVERY_TERMINAL_SHIPMENT_STATUSES
        ),
        "delivered_action_code": _TRACK_ACTION_CODE_DELIVERED,
        "overseas_action_code": _TRACK_ACTION_CODE_OVERSEAS,
        "returned_to_seller_action_code": _TRACK_ACTION_CODE_RETURNED_TO_SELLER,
    }


@dataclass(frozen=True, slots=True)
class DailyReadBasis:
    """The shared read basis of one scope's catalog-driven daily products.

    One catalog read yields the selected SPU set, the seller set and the
    SPU→shop map; one calendar read yields the reporting window and the ad
    window.  Every field is the value the window path would derive, so the
    daily products of one scope can never drift from the window semantics.
    """

    reporting_tz: tzinfo
    ws_dt: datetime | None
    we_dt: datetime | None
    ad_start: date | None
    ad_end: date | None
    catalog: Sequence[Mapping[str, Any]]
    selected_pks: list[int]
    seller_ids: list[str]
    shop_by_spu: dict[int, int]

    def common_params(self) -> dict[str, Any]:
        """The shared bind parameters of this basis, selected_pks included."""
        return daily_common_params(
            ws_dt=self.ws_dt,
            we_dt=self.we_dt,
            reporting_tz=self.reporting_tz,
            selected_pks=self.selected_pks,
        )

    def projection_params(
        self,
        *,
        body_ws_dt: datetime | None,
        body_we_dt: datetime | None,
        calculated_at: datetime,
    ) -> dict[str, Any]:
        """The projection parameters of this basis for one body window."""
        return daily_projection_params(
            selected_pks=self.selected_pks,
            reporting_tz=self.reporting_tz,
            ws_dt=self.ws_dt,
            we_dt=self.we_dt,
            body_ws_dt=body_ws_dt,
            body_we_dt=body_we_dt,
            calculated_at=calculated_at,
        )


def build_daily_basis(
    sess: Session,
    scope: ProfitScope,
    *,
    wide: bool = False,
    catalog: Sequence[Mapping[str, Any]] | None = None,
) -> DailyReadBasis | None:
    """Read the catalog basis the daily products share; ``None`` when empty.

    ``wide=True`` swaps the listing catalog for the wide (大盘) catalog; a
    caller that already holds the catalog passes it in unchanged.
    """

    reporting_tz, ws_dt, we_dt = daily_window(sess, scope)
    if catalog is None:
        catalog = (
            wide_scope_catalog(sess, scope)
            if wide
            else daily_scope_catalog(sess, scope)
        )
    selected_pks = [int(cat["spu_pk"]) for cat in catalog]
    if not selected_pks:
        return None
    seller_ids = sorted(
        {str(cat["shop_id"]) for cat in catalog if cat.get("shop_id")}
    )
    shop_by_spu = {
        int(cat["spu_pk"]): int(cat["shop_pk"]) for cat in catalog
    }
    ad_start, ad_end = _ad_window_dates(scope.start_date, scope.end_date)
    return DailyReadBasis(
        reporting_tz=reporting_tz,
        ws_dt=ws_dt,
        we_dt=we_dt,
        ad_start=ad_start,
        ad_end=ad_end,
        catalog=catalog,
        selected_pks=selected_pks,
        seller_ids=seller_ids,
        shop_by_spu=shop_by_spu,
    )


def index_rows_by_spu_day(
    rows: Sequence[Mapping[str, Any]],
) -> dict[tuple[int, date], Mapping[str, Any]]:
    """Index daily fact rows on ``(spu_pk, report_day)``; the last row wins."""

    return {(int(row["spu_pk"]), row["report_day"]): row for row in rows}


def merged_dated_spu_day_keys(
    *indexes: Mapping[tuple[int, date], Any],
) -> list[tuple[int, date]]:
    """The sorted union of the dated ``(spu_pk, day)`` keys of the indexes.

    Undated facts (``report_day is None``) stay out: they belong to the
    unbounded window totals, not to any daily bucket.
    """

    keys: set[tuple[int, date]] = set()
    for index in indexes:
        keys |= index.keys()
    return sorted(key for key in keys if key[1] is not None)


def assemble_spu_daily_facts(
    *,
    shop_by_spu: Mapping[int, int],
    ads_by: Mapping[tuple[int, date], Mapping[str, Any]],
    sales_by: Mapping[tuple[int, date], Mapping[str, Any]],
    row_status_by: Mapping[tuple[int, date], Mapping[str, Any]],
    refunds_by: Mapping[tuple[int, date], Mapping[str, Any]],
    full_loss_by: Mapping[tuple[int, date], Mapping[str, Any]],
) -> tuple[SpuDailyFacts, ...]:
    """Assemble the native ``SpuDailyFacts`` rows of the aligned indexes.

    Every amount keeps its native currency and every count stays an
    integer: no CNY conversion and no formula output happens here.  Missing
    sources normalize to zero through ``_row_int`` / ``Decimal(... or 0)``;
    the ``has_*_facts`` flags record which sources carried the (spu, day).
    """

    rows: list[SpuDailyFacts] = []
    for spu_pk, day in merged_dated_spu_day_keys(
        ads_by, sales_by, row_status_by, refunds_by, full_loss_by
    ):
        ad = ads_by.get((spu_pk, day), {})
        sales = sales_by.get((spu_pk, day), {})
        row_status = row_status_by.get((spu_pk, day), {})
        refund = refunds_by.get((spu_pk, day), {})
        full_loss = full_loss_by.get((spu_pk, day), {})
        rows.append(
            SpuDailyFacts(
                shop_pk=shop_by_spu[spu_pk],
                spu_pk=spu_pk,
                report_day=day,
                spend_usd=Decimal(ad.get("spend_usd") or 0),
                ad_gmv_usd=Decimal(ad.get("ad_gmv_usd") or 0),
                ad_orders=_row_int(ad.get("ad_orders")),
                order_count=_row_int(sales.get("order_count")),
                settled_order_count=_row_int(sales.get("settled_order_count")),
                cancelled_orders=_row_int(
                    row_status.get("cancelled_order_count")
                ),
                domestic_cancelled_orders=_row_int(
                    row_status.get("domestic_cancelled_order_count")
                ),
                overseas_cancelled_orders=_row_int(
                    row_status.get("overseas_cancelled_order_count")
                ),
                units_sold=_row_int(sales.get("units_sold")),
                strict_full_loss_cancelled_qty=_row_int(
                    full_loss.get("full_loss_cancelled_qty")
                ),
                strict_full_loss_qty=_row_int(
                    full_loss.get("current_strict_full_loss_qty")
                ),
                strict_full_loss_order_count=_row_int(
                    full_loss.get("current_strict_full_loss_order_count")
                ),
                refund_order_count=_row_int(row_status.get("refund_order_count")),
                refund_only_qty=_row_int(refund.get("refund_only_qty")),
                refund_return_qty=_row_int(refund.get("refund_return_qty")),
                refund_cancelled_qty=_row_int(refund.get("refund_cancelled_qty")),
                refund_cancelled_missing_lines=_row_int(
                    refund.get("refund_cancelled_missing_lines")
                ),
                sales_vnd=Decimal(sales.get("sales_vnd") or 0),
                settled_net_vnd=Decimal(sales.get("settled_net_vnd") or 0),
                settled_sales_vnd=Decimal(sales.get("settled_sales_vnd") or 0),
                unsettled_sales_vnd=Decimal(
                    sales.get("unsettled_sales_vnd") or 0
                ),
                confirmed_unsettled_refund_vnd=Decimal(
                    sales.get("confirmed_unsettled_refund_vnd") or 0
                ),
                refund_only_vnd=Decimal(refund.get("refund_only_amount") or 0),
                refund_return_vnd=Decimal(
                    refund.get("refund_return_amount") or 0
                ),
                refund_cancelled_vnd=Decimal(
                    refund.get("refund_cancelled_amount") or 0
                ),
                cancelled_sales_vnd=Decimal(
                    row_status.get("cancelled_sales") or 0
                ),
                has_ad_facts=(spu_pk, day) in ads_by,
                has_sales_facts=(spu_pk, day) in sales_by,
                has_row_status_facts=(spu_pk, day) in row_status_by,
                has_refund_facts=(spu_pk, day) in refunds_by,
            )
        )
    return tuple(rows)
