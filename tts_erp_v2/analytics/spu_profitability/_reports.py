"""One model valuation per report. Only immutable read results cross requests."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from threading import BoundedSemaphore, Event, Lock
from time import monotonic

from fastapi import HTTPException
from sqlalchemy import text

from tts_erp_v2.db.constants import DELISTED_PRODUCT_STATUSES
from tts_erp_v2.plugin.ads.campaign_status import ad_delivery_filter_matches

from ._calendar import REPORTING_TIMEZONE
from ._price_stats import is_price_sort_field, price_sort_value
from ._types import ProfitabilityOverview, SortDirection
from ._window_query import ranking_key


@dataclass
class Report:
    ready: Event = field(default_factory=Event)
    done: Event = field(default_factory=Event)
    current: ProfitabilityOverview | None = None
    final: ProfitabilityOverview | None = None
    profit: Decimal | None = None
    active: frozenset = frozenset()
    shops: tuple = ()
    started: bool = False
    expires: float = field(default_factory=lambda: monotonic() + 60)

    def publish(self, result, profit, active):
        self.active = frozenset(active)
        self.profit = profit
        self.current = result
        self.ready.set()


_lock = Lock()
_waiters = BoundedSemaphore(8)
_reports: dict[tuple, Report] = {}


def _page(report, result, scope, view, listed, delisted, delivery):
    ids = set(scope.spu_ids or ())
    population = [
        row
        for row in result.items
        if (row.spu_id in ids if ids else row.spu_pk in report.active)
        and (not listed or (row.status or "").upper() == "ACTIVATE")
        and (not delisted or (row.status or "").upper() in DELISTED_PRODUCT_STATUSES)
    ]
    # Delivery filters only affect matching details, including explicit idle IDs.
    rows = [
        row for row in population
        if (
            delivery == "all"
            or ad_delivery_filter_matches(row.ad_delivery["code"], delivery)
        )
    ]
    name = view.sort.value
    asc = view.direction is SortDirection.ASC

    def rank(row):
        value = (
            price_sort_value(result.price_stats, name, row.spu_pk)
            if is_price_sort_field(name)
            else result.preview_profit[row.spu_pk]
            if name == "current_net_profit" and result.preview_profit is not None
            else result.forecast_by_spu[row.spu_pk].current_net_profit
            if name == "current_net_profit"
            else getattr(row, name)
        )
        return ranking_key(value, row.spend, row.spu_pk, asc)

    rows.sort(key=rank)
    items = tuple(rows[view.offset : view.offset + view.limit])
    if result.forecast_total is None and name == "net_profit":
        items = ()
    info = result.report_info
    if info and ids:
        info = replace(info, base_count=len(report.active | {r.spu_pk for r in population}))
    return replace(result, items=items, total=len(rows), report_info=info)


def read_report(
    session,
    *,
    principal,
    batch,
    stage,
    scope,
    view,
    listed,
    delisted,
    delivery,
    lookback,
    report_v2,
):
    from . import _read_overview_in_snapshot, consistent_read_snapshot, history_end
    from ._model_profit import _SHOPS

    key = (
        principal,
        report_v2,
        batch,
        scope.shop_pk,
        scope.start_date,
        scope.end_date,
        datetime.now(REPORTING_TIMEZONE).date(),
        lookback,
    report_v2,
    )
    # The forecast HTTP request owns the session. A preview never starts a
    # second calculation, including when routed to another process.
    with _lock:
        for old, value in list(_reports.items()):
            if value.expires <= monotonic() and (
                value.done.is_set() or not value.started
            ):
                del _reports[old]
        if key not in _reports and len(_reports) >= 16:
            victim = next(
                (k for k, v in _reports.items() if v.done.is_set() or not v.started),
                None,
            )
            if victim is None:
                raise HTTPException(503, "Too many active reports")
            del _reports[victim]
        report = _reports.setdefault(key, Report())
        owner = stage != "current" and not report.started
        if owner:
            report.started = True
    if owner:
        try:
            with consistent_read_snapshot(session) as now:
                # The fact pipeline binds arrays ranging from one to thousands
                # of products. Re-plan for the actual cardinality; a generic
                # prepared plan regressed repeated full-shop reads by seconds.
                # SET LOCAL expires with this read-only transaction.
                session.execute(text("SET LOCAL plan_cache_mode = force_custom_plan"))
                report.shops = tuple(
                    session.execute(_SHOPS, {"shop_pk": scope.shop_pk})
                )
                end = history_end(now, scope.start_date, scope.end_date, legacy=False)
                report.final = _read_overview_in_snapshot(
                    session,
                    calculated_at=now,
                    scope=replace(
                        scope,
                        spu_ids=None,
                        selection=None,
                        include_without_activity=False,
                        end_date=end,
                    ),
                    view=view,
                    projection_lookback_days=lookback,
                    tiktok_only=True,
                    model_profit=True,
                    report_v2=report_v2,
                    publish_current=report.publish,
                )
        finally:
            with _lock:
                if report.final is None:
                    _reports.pop(key, None)
                report.expires = monotonic() + 60
                report.ready.set()
                report.done.set()
            report.current = None
    else:
        event = report.ready if stage == "current" else report.done
        if not event.is_set():
            if not _waiters.acquire(blocking=False):
                raise HTTPException(503, "Report busy")
            try:
                # A view change replaces the original forecast subscription.
                # Keep that subscriber alive for the full browser request budget.
                if not event.wait(15 if stage == "current" else 30):
                    raise HTTPException(503, "Report not ready")
            finally:
                _waiters.release()
        if report.shops != tuple(session.execute(_SHOPS, {"shop_pk": scope.shop_pk})):
            raise HTTPException(409, "Report scope changed")
    result = report.current if stage == "current" else None
    result = result or report.final
    if result is None:
        raise HTTPException(503, "Report unavailable")
    return _page(report, result, scope, view, listed, delisted, delivery), report.profit
