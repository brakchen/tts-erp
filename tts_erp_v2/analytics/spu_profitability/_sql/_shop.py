"""店铺级 SQL：店铺费率快照、数据覆盖窗口、未归属支出、店铺日营收/全损与已解析店铺事实组合。"""


from __future__ import annotations

from sqlalchemy import text

from tts_erp_v2.analytics._shop_sales_lines import with_resolved_shop_lines
from tts_erp_v2.analytics.finance.source import RATE_TABLE

from ._profit_projection import (
    _DAILY_LOSS_SELECT,
    _SQL_ROI_PROJECTION,
    _SQL_ROI_PROJECTION_BODY,
)
from ._refunds import _SQL_ROI_REFUNDS
from ._row_status import _SQL_ROI_ROW_STATUS
from ._sales import _DAILY_SALES_LINES, _SQL_ROI_SALES, _SQL_ROI_SALES_AGGREGATES

_SQL_ROI_WINDOW = text(
    "SELECT min(day) AS first_day, max(day) AS last_day "
    "FROM plugin.ad_daily "
    "WHERE endpoint = '/oec_ads/shopping/v1/oec/stat/post_product_list' "
)


# 店铺级平台抽成费率日快照（analytics.shop_fee_rate 任务产出）。
# 取每店最新一行；读取侧按 MAX_ESTIMATE_AGE_DAYS 判过期后回退基线。
_SQL_SHOP_FEE_RATES = text(
    f"""
    SELECT DISTINCT ON (shop_pk)
           shop_pk, fee_rate, calculated_on, calculated_at, lookback_days,
           kept_order_count, kept_line_gmv, window_line_gmv,
           kept_share, total_fee, currency
    FROM {RATE_TABLE}
    WHERE calculation_version = :calculation_version
    ORDER BY shop_pk, calculated_at DESC
    """
)


# 表存在性探测。用 ``to_regclass``（不存在返回 NULL，永不报错）而不是 try/except：
# ``consistent_read_snapshot`` 开的是真事务（非 savepoint），语句报错会毒化整个
# 事务（后续查询全部 "current transaction is aborted"）—— 那样「回退基线」
# 反而会把整页打挂。
_SQL_SHOP_FEE_TABLE_EXISTS = text(
    f"SELECT to_regclass('{RATE_TABLE}') IS NOT NULL"
)


# 覆盖窗口（最早/最晚经营日）。两个分支用 UNION ALL：外层只取 min(d)/max(d)，
# 两者都对重复值不敏感，去重只会多付一次排序/哈希，min/max 结果完全一致。
_SQL_ROI_DATA_WINDOW = text(
    """
    WITH croppable AS (
        SELECT (coalesce(so.order_time, so.paid_at)
                AT TIME ZONE :reporting_timezone)::date AS d
        FROM commerce.sales_orders so
        WHERE so.status = ANY(CAST(:paid_statuses AS text[]))
          AND (CAST(:shop_pk AS bigint) IS NULL
               OR so.shop_pk = CAST(:shop_pk AS bigint))
        UNION ALL
        SELECT (coalesce(so.order_time, so.paid_at)
                AT TIME ZONE :reporting_timezone)::date AS d
        FROM after_sales.cases c
        JOIN commerce.sales_orders so ON so.id = c.order_pk
        WHERE c.status IN (:st0, :st1)
          AND (CAST(:shop_pk AS bigint) IS NULL
               OR c.shop_pk = CAST(:shop_pk AS bigint))
    )
    SELECT min(d) AS first_day, max(d) AS last_day FROM croppable
    """
)


_SQL_ROI_UNATTRIBUTED = text(
    """
    SELECT count(*)::int AS n
    FROM (
        SELECT cl.id
        FROM after_sales.cases c
        JOIN after_sales.case_lines cl ON cl.case_id = c.id
        LEFT JOIN commerce.sales_order_lines sl ON sl.id = cl.sales_order_line_id
        WHERE c.status IN (:st0, :st1)
          AND (cl.sales_order_line_id IS NULL OR sl.spu_pk IS NULL)
          AND (CAST(:shop_pk AS bigint) IS NULL
               OR c.shop_pk = CAST(:shop_pk AS bigint))
        UNION ALL
        SELECT cl.id
        FROM after_sales.cases c
        JOIN after_sales.case_lines cl ON cl.case_id = c.id
        JOIN commerce.sales_order_lines sl ON sl.id = cl.sales_order_line_id
        JOIN commerce.sales_orders so ON so.id = c.order_pk
        WHERE c.status IN (:st0, :st1)
          AND sl.spu_pk IS NOT NULL
          AND so.status <> ALL (CAST(:paid_statuses AS text[]))
          AND so.status <> 'CANCELLED'
          AND (CAST(:shop_pk AS bigint) IS NULL
               OR c.shop_pk = CAST(:shop_pk AS bigint))
    ) u
    """
)


# A receipt replaces the whole order, including every product on that order.
_SQL_SHOP_DAILY_REVENUE = with_resolved_shop_lines(text(
    _DAILY_SALES_LINES
    + " SELECT order_pk, report_day,"
    + _SQL_ROI_SALES_AGGREGATES
    + " GROUP BY order_pk, report_day"
))


# Only the cockpit needs per-order keys to avoid charging confirmed losses twice.
_SQL_SHOP_DAILY_FULL_LOSS = with_resolved_shop_lines(text(
    _SQL_ROI_PROJECTION_BODY + _DAILY_LOSS_SELECT.format(order_ids="""
        array_agg(DISTINCT order_pk) FILTER (
            WHERE is_current_window AND status = 'CANCELLED'
              AND is_completed_full_loss) AS cancelled_loss_orders,
    """)
))


_RESOLVED_SHOP_FACTS = {
    "sales": with_resolved_shop_lines(_SQL_ROI_SALES),
    "row_status": with_resolved_shop_lines(_SQL_ROI_ROW_STATUS),
    "refunds": with_resolved_shop_lines(_SQL_ROI_REFUNDS),
    "projection": with_resolved_shop_lines(_SQL_ROI_PROJECTION),
}
