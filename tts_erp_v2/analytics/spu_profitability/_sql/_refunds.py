"""退款拆分 SQL：窗口跟随原订单的 per-SPU 退款（窗口版与日版）。"""


from __future__ import annotations


from sqlalchemy import text



# 主表 SQL ── 退款拆分（窗口跟随原订单，退款发生时间只作明细展示）
# 窗口/日共用：SELECT 列与 FROM/WHERE 各一份，日版只在头部多切归属日
# report_day 并在尾部 GROUP BY 加 report_day。
_SQL_ROI_REFUNDS_SELECT = """
    SELECT sl.spu_pk,"""


# 日版 SELECT 追加：归属日列。
_SQL_ROI_REFUNDS_DAILY_SELECT_DAY = """
           (coalesce(so.order_time, so.paid_at)
               AT TIME ZONE :reporting_timezone)::date          AS report_day,"""


_SQL_ROI_REFUNDS_COLUMNS = """
           coalesce(sum(cl.quantity)       FILTER (
               WHERE so.status = ANY(CAST(:paid_statuses AS text[]))
                 AND c.case_type = 'REFUND_ONLY'), 0)      AS refund_only_qty,
           coalesce(sum(cl.refund_amount)  FILTER (
               WHERE so.status = ANY(CAST(:paid_statuses AS text[]))
                 AND c.case_type = 'REFUND_ONLY'), 0)      AS refund_only_amount,
           coalesce(sum(cl.quantity)       FILTER (
               WHERE so.status = ANY(CAST(:paid_statuses AS text[]))
                 AND c.case_type = 'RETURN_AND_REFUND'), 0) AS refund_return_qty,
           coalesce(sum(cl.refund_amount)  FILTER (
               WHERE so.status = ANY(CAST(:paid_statuses AS text[]))
                 AND c.case_type = 'RETURN_AND_REFUND'), 0) AS refund_return_amount,
           coalesce(sum(cl.quantity)       FILTER (
               WHERE so.status = 'CANCELLED'
                 AND c.case_type IN ('CANCELLATION', 'CANCEL')), 0) AS refund_cancelled_qty,
           coalesce(sum(cl.refund_amount)  FILTER (
               WHERE so.status = 'CANCELLED'
                 AND c.case_type IN ('CANCELLATION', 'CANCEL')
                 AND cl.refund_amount IS NOT NULL), 0)      AS refund_cancelled_amount,
           count(*)                         FILTER (
               WHERE so.status = 'CANCELLED'
                 AND c.case_type IN ('CANCELLATION', 'CANCEL')
                 AND cl.refund_amount IS NULL)::int         AS refund_cancelled_missing_lines"""


_SQL_ROI_REFUNDS_FROM = """
    FROM after_sales.cases c
    JOIN after_sales.case_lines cl ON cl.case_id = c.id
    JOIN commerce.sales_order_lines sl ON sl.id = cl.sales_order_line_id
    JOIN commerce.sales_orders so ON so.id = c.order_pk
    WHERE c.status IN (:st0, :st1)
      AND sl.spu_pk = ANY(CAST(:selected_pks AS bigint[]))
      AND (CAST(:ws AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) >= CAST(:ws AS timestamptz))
      AND (CAST(:we AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) <  CAST(:we AS timestamptz))"""


_SQL_ROI_REFUNDS = text(
    _SQL_ROI_REFUNDS_SELECT
    + _SQL_ROI_REFUNDS_COLUMNS
    + _SQL_ROI_REFUNDS_FROM
    + "\n    GROUP BY sl.spu_pk\n    "
)


# 主表 SQL ── 退款拆分（日维度；窗口跟随原订单）
# 与 _SQL_ROI_REFUNDS 同一事实口径，只多切一个归属日：归属日与窗口过滤用
# 同一个时间戳 coalesce(so.order_time, so.paid_at)，一单只落进一天。
_SQL_ROI_REFUNDS_DAILY = text(
    _SQL_ROI_REFUNDS_SELECT
    + _SQL_ROI_REFUNDS_DAILY_SELECT_DAY
    + _SQL_ROI_REFUNDS_COLUMNS
    + _SQL_ROI_REFUNDS_FROM
    + "\n    GROUP BY sl.spu_pk, report_day\n    "
)
