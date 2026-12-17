"""原始事实行查询：订单/广告/店铺 SQL 与行读取、报表时区解析。"""


from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability import (
    REPORTING_TIMEZONE,
    ReportingTimezoneUnavailable,
    reporting_timezone,
)
from tts_erp_v2.db.constants import PAID_SALES_ORDER_STATUSES

# Same product-level endpoint the profitability engine reads; campaign change
# logs must not be summed into spend or it double-counts.
_AD_DAILY_ENDPOINT = "/oec_ads/shopping/v1/oec/stat/post_product_list"


_ORDERS_SQL = """
WITH paid_orders AS (
    SELECT so.id AS order_pk,
           so.shop_pk,
           (coalesce(so.order_time, so.paid_at) AT TIME ZONE :tz)::date AS report_day
    FROM commerce.sales_orders so
    JOIN commerce.shops s ON s.id = so.shop_pk
    WHERE so.status = ANY(CAST(:paid_statuses AS text[]))
      {window_filter}
      AND {authorized}
      {shop_filter}
),
order_gmv AS (
    SELECT sl.order_pk, sum(sl.quantity * sl.unit_price) AS gmv_vnd
    FROM commerce.sales_order_lines sl
    JOIN paid_orders paid ON paid.order_pk = sl.order_pk
    GROUP BY sl.order_pk
)
SELECT paid.shop_pk,
       paid.report_day,
       count(DISTINCT paid.order_pk) AS order_count,
       coalesce(sum(order_gmv.gmv_vnd), 0) AS gmv_vnd
FROM paid_orders paid
LEFT JOIN order_gmv ON order_gmv.order_pk = paid.order_pk
GROUP BY paid.shop_pk, paid.report_day
ORDER BY paid.report_day, paid.shop_pk
"""


_AD_SQL = """
SELECT s.id AS shop_pk,
       d.day AS report_day,
       coalesce(sum(d.mixed_real_cost), 0) AS spend_usd
FROM plugin.ad_daily d
JOIN commerce.shops s
  ON s.platform = 'tiktok' AND s.shop_id = d.seller_id
WHERE d.endpoint = :endpoint
  {window_filter}
  AND {authorized}
  {shop_filter}
GROUP BY s.id, d.day
ORDER BY d.day, s.id
"""


_SHOPS_SQL = """
SELECT s.id AS shop_pk,
       s.platform,
       s.shop_id,
       s.account_name,
       s.shop_alias,
       s.region
FROM commerce.shops s
WHERE {authorized}
  {shop_filter}
ORDER BY s.id
"""


def _reporting_zone(session: Session, *, shop_pk: int | None) -> tuple[tzinfo, str]:
    if shop_pk is None:
        return REPORTING_TIMEZONE, REPORTING_TIMEZONE.key
    try:
        zone = reporting_timezone(session, shop_pk=shop_pk)
    except ReportingTimezoneUnavailable as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return zone, zone.key if isinstance(zone, ZoneInfo) else str(zone)


def _shop_rows(
    session: Session, *, shop_pk: int | None, authorized: str
) -> list[dict[str, Any]]:
    shop_filter = "AND s.id = :shop_pk" if shop_pk is not None else ""
    rows = session.execute(
        text(_SHOPS_SQL.format(authorized=authorized, shop_filter=shop_filter)),
        {"shop_pk": shop_pk} if shop_pk is not None else {},
    ).mappings()
    return [dict(row) for row in rows]


def _order_rows(
    session: Session,
    *,
    zone: tzinfo,
    zone_name: str,
    start: date | None,
    end: date | None,
    shop_pk: int | None,
    authorized: str,
    shop_filter: str,
) -> list[dict[str, Any]]:
    conditions: list[str] = []
    params: dict[str, Any] = {
        "tz": zone_name,
        "paid_statuses": sorted(PAID_SALES_ORDER_STATUSES),
    }
    if start is not None:
        conditions.append(
            "AND coalesce(so.order_time, so.paid_at) >= CAST(:ws AS timestamptz)"
        )
        params["ws"] = datetime.combine(
            start, datetime.min.time(), tzinfo=zone
        ).astimezone(UTC)
    if end is not None:
        conditions.append(
            "AND coalesce(so.order_time, so.paid_at) < CAST(:we AS timestamptz)"
        )
        params["we"] = datetime.combine(
            end + timedelta(days=1), datetime.min.time(), tzinfo=zone
        ).astimezone(UTC)
    if shop_pk is not None:
        params["shop_pk"] = shop_pk
    rows = session.execute(
        text(
            _ORDERS_SQL.format(
                authorized=authorized,
                shop_filter=shop_filter,
                window_filter="\n      ".join(conditions),
            )
        ),
        params,
    ).mappings()
    return [dict(row) for row in rows]


def _ad_rows(
    session: Session,
    *,
    start: date | None,
    end: date | None,
    shop_pk: int | None,
    authorized: str,
    shop_filter: str,
) -> list[dict[str, Any]]:
    conditions: list[str] = []
    params: dict[str, Any] = {"endpoint": _AD_DAILY_ENDPOINT}
    if start is not None:
        conditions.append("AND d.day >= CAST(:ad_start AS date)")
        params["ad_start"] = start
    if end is not None:
        conditions.append("AND d.day < CAST(:ad_end AS date)")
        params["ad_end"] = end + timedelta(days=1)
    if shop_pk is not None:
        params["shop_pk"] = shop_pk
    rows = session.execute(
        text(
            _AD_SQL.format(
                authorized=authorized,
                shop_filter=shop_filter,
                window_filter="\n  ".join(conditions),
            )
        ),
        params,
    ).mappings()
    return [dict(row) for row in rows]
