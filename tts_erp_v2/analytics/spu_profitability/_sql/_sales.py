"""销售域 SQL：已/未结算分层、line_net 分摊与 per-SPU 桶（窗口版与日版）。"""


from __future__ import annotations


from sqlalchemy import text

from tts_erp_v2.analytics.finance.source import COMPONENT_SOURCE, TX_SOURCE


# 主表 SQL ── 销售域（v7 CTE：已/未结算分层 + line_net 分摊 + per-SPU 桶）
# Bound orders before reading evidence; order_gmv still includes every line of
# each selected order, including other SPUs and unattributed lines.
# 销售事实（窗口/日共用主体）── WITH … lines CTE 到最终聚合列，窗口/日版只差
# 归属日 report_day 维度与 GROUP BY；差异片段组合在下方两个常量里。
_SQL_ROI_SALES_BODY = f"""
    WITH selected_orders AS (
        SELECT DISTINCT sl.order_pk
        FROM commerce.sales_order_lines sl
        JOIN commerce.sales_orders so ON so.id = sl.order_pk
        WHERE sl.spu_pk = ANY(CAST(:selected_pks AS bigint[]))
          AND so.status = ANY(CAST(:paid_statuses AS text[]))
          AND (CAST(:ws AS timestamptz) IS NULL
               OR coalesce(so.order_time, so.paid_at) >= CAST(:ws AS timestamptz))
          AND (CAST(:we AS timestamptz) IS NULL
               OR coalesce(so.order_time, so.paid_at) < CAST(:we AS timestamptz))
    ),
    order_settlement AS (
        SELECT st.order_pk, SUM(sc.amount) AS settlement_vnd
        FROM selected_orders selected
        JOIN {TX_SOURCE} st ON st.order_pk = selected.order_pk
        JOIN {COMPONENT_SOURCE} sc
          ON sc.transaction_id = st.id AND sc.component_code = 'SETTLEMENT'
        GROUP BY st.order_pk
    ),
    order_gmv AS (
        SELECT sl.order_pk, SUM(sl.quantity * sl.unit_price) AS order_gmv_vnd
        FROM selected_orders selected
        JOIN commerce.sales_order_lines sl ON sl.order_pk = selected.order_pk
        GROUP BY sl.order_pk
    ),
    confirmed_refunds AS (
        SELECT cl.sales_order_line_id,
               coalesce(sum(cl.refund_amount), 0) AS confirmed_refund_vnd
        FROM after_sales.cases c
        JOIN after_sales.case_lines cl ON cl.case_id = c.id
        JOIN commerce.sales_order_lines sl ON sl.id = cl.sales_order_line_id
        JOIN selected_orders selected ON selected.order_pk = sl.order_pk
        WHERE c.status IN (:st0, :st1)
          AND c.case_type IN ('REFUND_ONLY', 'RETURN_AND_REFUND')
          AND sl.spu_pk = ANY(CAST(:selected_pks AS bigint[]))
        GROUP BY cl.sales_order_line_id
    ),
    lines AS (
        SELECT sl.spu_pk,
               sl.order_pk,
               sl.quantity,
               sl.quantity * sl.unit_price AS line_gmv_vnd,
               og.order_gmv_vnd,
               os.settlement_vnd,
               coalesce(cr.confirmed_refund_vnd, 0) AS confirmed_refund_vnd"""


# 日版 lines 追加：归属日（与窗口过滤同一个时间戳，一单只落一天）。
_SQL_ROI_SALES_DAILY_DAY_COLUMN = """,
               (coalesce(so.order_time, so.paid_at)
                   AT TIME ZONE :reporting_timezone)::date AS report_day"""


_SQL_ROI_SALES_LINES_FROM = """
        FROM commerce.sales_order_lines sl"""


# 日版 lines 追加：取归属日需要订单时间，补回 sales_orders join。
_SQL_ROI_SALES_DAILY_SO_JOIN = """
        JOIN commerce.sales_orders so ON so.id = sl.order_pk"""


_SQL_ROI_SALES_LINES_TAIL = """
        JOIN order_gmv og ON og.order_pk = sl.order_pk
        LEFT JOIN order_settlement os ON os.order_pk = sl.order_pk
        LEFT JOIN confirmed_refunds cr ON cr.sales_order_line_id = sl.id
        WHERE sl.spu_pk = ANY(CAST(:selected_pks AS bigint[]))
    )
"""


_SQL_ROI_SALES_SELECT = """
    SELECT spu_pk,"""


_SQL_ROI_SALES_DAILY_SELECT_DAY = """
           report_day,"""


_SQL_ROI_SALES_AGGREGATES = """
           count(DISTINCT order_pk)                                       AS order_count,
           sum(quantity)                                                  AS units_sold,
           sum(line_gmv_vnd)                                              AS sales_vnd,
           sum(settlement_vnd * line_gmv_vnd / NULLIF(order_gmv_vnd, 0))
               FILTER (WHERE settlement_vnd IS NOT NULL)                 AS settled_net_vnd,
           sum(line_gmv_vnd)
               FILTER (WHERE settlement_vnd IS NOT NULL)                 AS settled_sales_vnd,
           sum(line_gmv_vnd)
               FILTER (WHERE settlement_vnd IS NULL)                     AS unsettled_sales_vnd,
           coalesce(sum(confirmed_refund_vnd)
               FILTER (WHERE settlement_vnd IS NULL), 0)                 AS confirmed_unsettled_refund_vnd,
           count(DISTINCT order_pk)
               FILTER (WHERE settlement_vnd IS NOT NULL)                 AS settled_order_count
    FROM lines
"""


_SQL_ROI_SALES = text(
    _SQL_ROI_SALES_BODY
    + _SQL_ROI_SALES_LINES_FROM
    + _SQL_ROI_SALES_LINES_TAIL
    + _SQL_ROI_SALES_SELECT
    + _SQL_ROI_SALES_AGGREGATES
    + "    GROUP BY spu_pk\n    "
)


# 预计事实：已完结样本包含已结算、已送达和结果已确定的国内取消订单。
# 全损分子包含已付款订单的 80101 终局物流全损、海外/送达后全额退款，
# 以及同时有 38301 与 80101 的货到付款取消单货本损失；
# 国内取消进入分母但不进入分子。该订单全损率应用于尚未送达的未结算风险池，
# 同时预测订单数、件数和费后收入折损。
_DAILY_SALES_LINES = (
    _SQL_ROI_SALES_BODY
    + _SQL_ROI_SALES_DAILY_DAY_COLUMN
    + _SQL_ROI_SALES_LINES_FROM
    + _SQL_ROI_SALES_DAILY_SO_JOIN
    + _SQL_ROI_SALES_LINES_TAIL
)


_SQL_ROI_SALES_DAILY = text(
    _DAILY_SALES_LINES
    + _SQL_ROI_SALES_SELECT
    + _SQL_ROI_SALES_DAILY_SELECT_DAY
    + _SQL_ROI_SALES_AGGREGATES
    + "    GROUP BY spu_pk, report_day\n    "
)
