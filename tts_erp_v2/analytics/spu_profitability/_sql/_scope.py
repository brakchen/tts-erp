"""跨 SPU 范围计数的 SQL：退款订单数与订单范围 distinct 统计。"""


from __future__ import annotations


from sqlalchemy import text



# 主表 SQL ── 跨 SPU 范围退款订单数（全局 distinct refunded orders）
# 窗口/日共用 FROM/WHERE；日版头部多切店铺与归属日 report_day，尾部补
# GROUP BY（窗口版是全局聚合，无 GROUP BY）。
_SQL_ROI_REFUND_SCOPE_FROM = """
    FROM commerce.sales_order_lines sl
    JOIN commerce.sales_orders so ON so.id = sl.order_pk
    JOIN after_sales.case_lines cl ON cl.sales_order_line_id = sl.id
    JOIN after_sales.cases c ON c.id = cl.case_id
    WHERE sl.spu_pk = ANY(CAST(:pks AS bigint[]))
      AND so.status = ANY(CAST(:paid_statuses AS text[]))
      AND c.status IN (:st0, :st1)
      AND c.case_type IN ('REFUND_ONLY', 'RETURN_AND_REFUND')
      /* 退款跟随原订单归属：跨日售后仍回到订单时间窗口。 */
      AND (CAST(:ws AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) >= CAST(:ws AS timestamptz))
      AND (CAST(:we AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) <  CAST(:we AS timestamptz))
"""


_SQL_ROI_REFUND_SCOPE = text(
    """
    SELECT count(DISTINCT so.id)::int AS refund_order_count,
           count(DISTINCT so.id) FILTER (WHERE c.case_type = 'RETURN_AND_REFUND')::int
               AS return_refund_order_count"""
    + _SQL_ROI_REFUND_SCOPE_FROM
    + " AND c.order_pk = so.id"
)


# 主表 SQL ── 跨 SPU 范围退款订单数（日维度；全局 distinct refunded orders）
# 与 _SQL_ROI_REFUND_SCOPE 同一事实口径，只多切一个归属日：归属日与窗口过滤
# 用同一个时间戳 coalesce(so.order_time, so.paid_at)，一单只落进一天，按天
# 求和等于窗口口径的全局 distinct。
_SQL_ROI_REFUND_SCOPE_DAILY = text(
    """
    SELECT so.shop_pk,
           (coalesce(so.order_time, so.paid_at)
               AT TIME ZONE :reporting_timezone)::date          AS report_day,
           count(DISTINCT so.id)::int AS refund_order_count"""
    + _SQL_ROI_REFUND_SCOPE_FROM
    + "    GROUP BY so.shop_pk, report_day\n    "
)


# 主表 SQL ── 跨 SPU 范围 distinct（order_count/cancelled/total/GMV）
# 窗口/日共用聚合列与 FROM/WHERE；日版头部多切店铺与归属日 report_day，
# 尾部补 GROUP BY（窗口版是全局聚合，无 GROUP BY），且末列别名 gmv_vnd。
_SQL_ROI_ORDER_SCOPE_SELECT = """
    SELECT
"""


# 日版 SELECT 追加：店铺与归属日列。
_SQL_ROI_ORDER_SCOPE_DAILY_SELECT_DAY = """      so.shop_pk,
      (coalesce(so.order_time, so.paid_at)
          AT TIME ZONE :reporting_timezone)::date                AS report_day,
"""


_SQL_ROI_ORDER_SCOPE_COLUMNS = """      count(DISTINCT so.id) FILTER (
          WHERE so.status = ANY(CAST(:paid_statuses AS text[])))        AS order_count,
      count(DISTINCT so.id) FILTER (
          WHERE so.status = 'CANCELLED')                                AS cancelled_order_count,
      count(DISTINCT so.id) FILTER (
          WHERE so.status = 'CANCELLED'
            AND NOT EXISTS (SELECT 1 FROM fulfillment.shipments sh
                            JOIN fulfillment.tracking_events te
                              ON te.shipment_id = sh.id AND te.action_code = :ac
                            WHERE sh.order_pk = so.id))                  AS domestic_cancelled_order_count,
      count(DISTINCT so.id) FILTER (
          WHERE so.status = 'CANCELLED'
            AND EXISTS (SELECT 1 FROM fulfillment.shipments sh
                        JOIN fulfillment.tracking_events te
                          ON te.shipment_id = sh.id AND te.action_code = :ac
                        WHERE sh.order_pk = so.id))                      AS overseas_cancelled_order_count,
      coalesce(sum(sl.quantity * sl.unit_price) FILTER (
          WHERE so.status = ANY(CAST(:paid_statuses AS text[]))
             OR so.status = 'CANCELLED'), 0)                            AS """


_SQL_ROI_ORDER_SCOPE_FROM = """
    FROM commerce.sales_order_lines sl
    JOIN commerce.sales_orders so ON so.id = sl.order_pk
    WHERE sl.spu_pk = ANY(CAST(:pks AS bigint[]))
      AND (so.status = ANY(CAST(:paid_statuses AS text[]))
           OR so.status = 'CANCELLED')
      AND (CAST(:ws AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) >= CAST(:ws AS timestamptz))
      AND (CAST(:we AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) <  CAST(:we AS timestamptz))
"""


_SQL_ROI_ORDER_SCOPE = text(
    _SQL_ROI_ORDER_SCOPE_SELECT
    + _SQL_ROI_ORDER_SCOPE_COLUMNS
    + "gmv"
    + _SQL_ROI_ORDER_SCOPE_FROM
    + "    "
)


# 主表 SQL ── 跨 SPU 范围 distinct（日维度；order_count/cancelled/total/GMV）
# 与 _SQL_ROI_ORDER_SCOPE 同一事实口径，只多切归属日与店铺：归属日与窗口
# 过滤用同一个时间戳 coalesce(so.order_time, so.paid_at)，一单只落进一天，
# 按天求和等于窗口口径的全局 distinct。
_SQL_ROI_ORDER_SCOPE_DAILY = text(
    _SQL_ROI_ORDER_SCOPE_SELECT
    + _SQL_ROI_ORDER_SCOPE_DAILY_SELECT_DAY
    + _SQL_ROI_ORDER_SCOPE_COLUMNS
    + "gmv_vnd"
    + _SQL_ROI_ORDER_SCOPE_FROM
    + "    GROUP BY so.shop_pk, report_day\n    "
)
