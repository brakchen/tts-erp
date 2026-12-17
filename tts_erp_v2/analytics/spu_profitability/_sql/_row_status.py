"""行级取消/退货订单统计 SQL（窗口版与日版）。"""


from __future__ import annotations


from sqlalchemy import text



# 主表 SQL ── 行级取消/退货订单统计（v9：取消拆国内/海外两桶，
# 海外取消(CANCELLED∧38301)与全损重叠 → 取消率只计国内取消）
_SQL_ROI_ROW_STATUS = text(
    """
    SELECT sl.spu_pk,
           count(DISTINCT so.id) FILTER (
               WHERE so.status = 'CANCELLED')                              AS cancelled_order_count,
           count(DISTINCT so.id) FILTER (
               WHERE so.status = 'CANCELLED'
                 AND NOT EXISTS (SELECT 1 FROM fulfillment.shipments sh
                                 JOIN fulfillment.tracking_events te
                                   ON te.shipment_id = sh.id AND te.action_code = :ac
                                 WHERE sh.order_pk = so.id))                AS domestic_cancelled_order_count,
           count(DISTINCT so.id) FILTER (
               WHERE so.status = 'CANCELLED'
                 AND EXISTS (SELECT 1 FROM fulfillment.shipments sh
                             JOIN fulfillment.tracking_events te
                               ON te.shipment_id = sh.id AND te.action_code = :ac
                             WHERE sh.order_pk = so.id))                    AS overseas_cancelled_order_count,
           coalesce(sum(sl.quantity * sl.unit_price) FILTER (
               WHERE so.status = 'CANCELLED'), 0)                          AS cancelled_sales,
           count(DISTINCT so.id) FILTER (
               WHERE so.status = ANY(CAST(:paid_statuses AS text[]))
                 AND EXISTS (SELECT 1 FROM after_sales.cases c2
                             JOIN after_sales.case_lines cl2 ON cl2.case_id = c2.id
                             WHERE c2.order_pk = so.id
                               AND cl2.sales_order_line_id = sl.id
                               AND c2.status IN (:st0, :st1)
                               AND c2.case_type IN ('REFUND_ONLY', 'RETURN_AND_REFUND'))) AS refund_order_count
    FROM commerce.sales_order_lines sl
    JOIN commerce.sales_orders so ON so.id = sl.order_pk
    WHERE sl.spu_pk = ANY(CAST(:selected_pks AS bigint[]))
      AND (so.status = ANY(CAST(:paid_statuses AS text[]))
           OR so.status = 'CANCELLED')
      AND (CAST(:ws AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) >= CAST(:ws AS timestamptz))
      AND (CAST(:we AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) <  CAST(:we AS timestamptz))
    GROUP BY sl.spu_pk
    """
)


# 主表 SQL ── 行级取消/退货订单统计（日维度）
# 与 _SQL_ROI_ROW_STATUS 同一事实口径，只多切一个归属日：窗口过滤和归属日
# 都用同一个时间戳 coalesce(so.order_time, so.paid_at)，所以一单只落进一天，
# 按天求和不会把 distinct 订单重复计数。窗口版不带 :reporting_timezone，
# 日维度版需要它把 UTC 时间戳落到店铺本地日。
_SQL_ROI_ROW_STATUS_DAILY = text(
    """
    SELECT sl.spu_pk,
           (coalesce(so.order_time, so.paid_at)
               AT TIME ZONE :reporting_timezone)::date          AS report_day,
           count(DISTINCT so.id) FILTER (
               WHERE so.status = 'CANCELLED')                              AS cancelled_order_count,
           count(DISTINCT so.id) FILTER (
               WHERE so.status = 'CANCELLED'
                 AND NOT EXISTS (SELECT 1 FROM fulfillment.shipments sh
                                 JOIN fulfillment.tracking_events te
                                   ON te.shipment_id = sh.id AND te.action_code = :ac
                                 WHERE sh.order_pk = so.id))                AS domestic_cancelled_order_count,
           count(DISTINCT so.id) FILTER (
               WHERE so.status = 'CANCELLED'
                 AND EXISTS (SELECT 1 FROM fulfillment.shipments sh
                             JOIN fulfillment.tracking_events te
                               ON te.shipment_id = sh.id AND te.action_code = :ac
                             WHERE sh.order_pk = so.id))                    AS overseas_cancelled_order_count,
           coalesce(sum(sl.quantity * sl.unit_price) FILTER (
               WHERE so.status = 'CANCELLED'), 0)                          AS cancelled_sales,
           count(DISTINCT so.id) FILTER (
               WHERE so.status = ANY(CAST(:paid_statuses AS text[]))
                 AND EXISTS (SELECT 1 FROM after_sales.cases c2
                             JOIN after_sales.case_lines cl2 ON cl2.case_id = c2.id
                             WHERE c2.order_pk = so.id
                               AND cl2.sales_order_line_id = sl.id
                               AND c2.status IN (:st0, :st1)
                               AND c2.case_type IN ('REFUND_ONLY', 'RETURN_AND_REFUND'))) AS refund_order_count
    FROM commerce.sales_order_lines sl
    JOIN commerce.sales_orders so ON so.id = sl.order_pk
    WHERE sl.spu_pk = ANY(CAST(:selected_pks AS bigint[]))
      AND (so.status = ANY(CAST(:paid_statuses AS text[]))
           OR so.status = 'CANCELLED')
      AND (CAST(:ws AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) >= CAST(:ws AS timestamptz))
      AND (CAST(:we AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) <  CAST(:we AS timestamptz))
    GROUP BY sl.spu_pk, report_day
    """
)
