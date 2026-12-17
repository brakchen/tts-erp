"""预计利润投影 SQL：order_facts→exposed_orders→completed_orders 的中间 CTE 链。"""


from __future__ import annotations


from sqlalchemy import text

from tts_erp_v2.analytics.finance.source import COMPONENT_SOURCE, TX_SOURCE


# 预计利润投影 ── 中间 CTE 链 order_facts → exposed_orders → completed_orders
# → classified_orders 每层只被引用一次，PostgreSQL 会内联它们，把 order_facts
# 里的相关 EXISTS 在每个引用点重新展开（生产只读实测：184 个 SubPlan 节点、
# 62 次 fulfillment.shipments 全表扫）。显式 MATERIALIZED 让整条链只算一次，
# 单条查询 16,485 ms → 199 ms，payload 逐字段一致。line_facts 保持不物化
# （多物化一层实测 216 ms，无收益）。依据见
# docs/testing/cockpit-projection-performance-2026-12-07.md。
_SQL_ROI_PROJECTION_BODY = f"""
    WITH selected_orders AS (
        SELECT DISTINCT order_pk
        FROM commerce.sales_order_lines
        WHERE spu_pk = ANY(CAST(:selected_pks AS bigint[]))
    ),
    settled_orders AS (
        SELECT st.order_pk,
               coalesce(sum(sc.amount) FILTER (
                   WHERE sc.component_code = 'CUSTOMER_REFUND'), 0)
                   AS customer_refund_vnd
        FROM selected_orders selected
        JOIN {TX_SOURCE} st ON st.order_pk = selected.order_pk
        JOIN {COMPONENT_SOURCE} sc ON sc.transaction_id = st.id
        GROUP BY st.order_pk
        HAVING count(*) FILTER (WHERE sc.component_code = 'SETTLEMENT') > 0
    ),
    order_gmv AS (
        SELECT sl.order_pk,
               coalesce(sum(sl.quantity * sl.unit_price), 0) AS order_gmv_vnd
        FROM selected_orders selected
        JOIN commerce.sales_order_lines sl ON sl.order_pk = selected.order_pk
        GROUP BY sl.order_pk
    ),
    completed_cases AS (
        SELECT cl.sales_order_line_id,
               count(*) AS completed_case_line_count,
               coalesce(sum(cl.quantity), 0) AS confirmed_qty,
               coalesce(sum(cl.refund_amount), 0) AS confirmed_refund_amount
        FROM after_sales.cases c
        JOIN after_sales.case_lines cl ON cl.case_id = c.id
        WHERE c.status IN (:st0, :st1)
          AND c.case_type IN ('REFUND_ONLY', 'RETURN_AND_REFUND')
        GROUP BY cl.sales_order_line_id
    ),
    completed_case_orders AS (
        SELECT c.order_pk,
               coalesce(sum(cl.refund_amount), 0) AS confirmed_refund_amount
        FROM selected_orders selected
        JOIN after_sales.cases c ON c.order_pk = selected.order_pk
        JOIN after_sales.case_lines cl ON cl.case_id = c.id
        WHERE c.status IN (:st0, :st1)
          AND c.case_type IN (
              'REFUND_ONLY', 'RETURN_AND_REFUND', 'CANCELLATION', 'CANCEL'
          )
        GROUP BY c.order_pk
    ),
    order_facts AS MATERIALIZED (
        SELECT so.id AS order_pk,
               so.status,
               coalesce(so.order_time, so.paid_at) AS order_at,
               (
                   so.status = ANY(CAST(:paid_statuses AS text[]))
                   OR (so.status = 'CANCELLED' AND so.paid_at IS NOT NULL)
               ) AS is_paid,
               settled.order_pk IS NOT NULL AS is_settled,
               coalesce(so.order_time, so.paid_at) >= CAST(:projection_sample_start AS timestamptz)
                   AND coalesce(so.order_time, so.paid_at) < CAST(:projection_sample_end AS timestamptz)
                   AS is_projection_sample,
               (
                   (CAST(:current_start AS timestamptz) IS NULL
                    OR coalesce(so.order_time, so.paid_at) >= CAST(:current_start AS timestamptz))
                   AND (CAST(:current_end AS timestamptz) IS NULL
                    OR coalesce(so.order_time, so.paid_at) < CAST(:current_end AS timestamptz))
               ) AS is_current_window,
               (
                   coalesce(so.order_time, so.paid_at) < CAST(:projection_as_of_end AS timestamptz)
                   AND (
                       CAST(:projection_target_start AS timestamptz) IS NULL
                       OR coalesce(so.order_time, so.paid_at) >= CAST(:projection_target_start AS timestamptz)
                   )
                   AND (
                       CAST(:projection_target_end AS timestamptz) IS NULL
                       OR coalesce(so.order_time, so.paid_at) < CAST(:projection_target_end AS timestamptz)
                   )
               ) AS is_projection_target,
               coalesce(settled.customer_refund_vnd, 0) AS customer_refund_vnd,
               og.order_gmv_vnd,
               greatest(
                   abs(coalesce(settled.customer_refund_vnd, 0)),
                   coalesce(case_orders.confirmed_refund_amount, 0)
               ) AS final_refund_vnd,
               (
                   so.status = ANY(CAST(:delivery_terminal_order_statuses AS text[]))
                   OR EXISTS (
                       SELECT 1
                       FROM fulfillment.shipments sh
                       WHERE sh.order_pk = so.id
                         AND (
                             sh.status = ANY(CAST(
                                 :delivery_terminal_shipment_statuses AS text[]
                             ))
                             OR sh.delivered_at IS NOT NULL
                             OR EXISTS (
                                 SELECT 1
                                 FROM fulfillment.tracking_events te
                                 WHERE te.shipment_id = sh.id
                                   AND te.action_code = :delivered_action_code
                             )
                         )
                   )
               ) AS is_delivery_terminal,
               (
                   EXISTS (
                       SELECT 1
                       FROM fulfillment.shipments sh
                       JOIN fulfillment.tracking_events te
                         ON te.shipment_id = sh.id
                       WHERE sh.order_pk = so.id
                         AND te.action_code = :returned_to_seller_action_code
                   )
               ) AS is_terminal_full_loss,
               EXISTS (
                   SELECT 1
                   FROM fulfillment.shipments sh
                   JOIN fulfillment.tracking_events te ON te.shipment_id = sh.id
                   WHERE sh.order_pk = so.id
                     AND te.action_code = :overseas_action_code
               ) AS is_overseas_arrived,
               EXISTS (
                   SELECT 1
                   FROM after_sales.cases rc
                   WHERE rc.order_pk = so.id
                     AND rc.status IN (:st0, :st1)
                     AND rc.case_type = 'RETURN_AND_REFUND'
               ) AS is_return_refund
        FROM selected_orders selected
        JOIN commerce.sales_orders so ON so.id = selected.order_pk
        JOIN order_gmv og ON og.order_pk = so.id
        LEFT JOIN settled_orders settled ON settled.order_pk = so.id
        LEFT JOIN completed_case_orders case_orders ON case_orders.order_pk = so.id
        WHERE (
              so.status = ANY(CAST(:paid_statuses AS text[]))
              OR so.status = 'CANCELLED'
          )
          AND (CAST(:ws AS timestamptz) IS NULL
               OR coalesce(so.order_time, so.paid_at) >= CAST(:ws AS timestamptz))
          AND (CAST(:we AS timestamptz) IS NULL
               OR coalesce(so.order_time, so.paid_at) < CAST(:we AS timestamptz))
    ),
    exposed_orders AS MATERIALIZED (
        SELECT order_facts.*,
               (is_delivery_terminal OR is_overseas_arrived)
                   AS is_overseas_exposed
        FROM order_facts
    ),
    completed_orders AS MATERIALIZED (
        SELECT exposed_orders.*,
               (
                   (is_paid AND (
                       is_settled
                       OR is_delivery_terminal
                       OR is_terminal_full_loss
                       OR status = 'CANCELLED'
                   ))
                   OR (status = 'CANCELLED'
                       AND is_terminal_full_loss
                       AND is_overseas_arrived)
               ) AS is_completed
        FROM exposed_orders
    ),
    classified_orders AS MATERIALIZED (
        SELECT completed_orders.*,
               (
                   is_completed
                   AND (
                       is_terminal_full_loss
                       OR (
                           is_overseas_exposed
                           AND order_gmv_vnd > 0
                           AND final_refund_vnd >= order_gmv_vnd
                       )
                   )
               ) AS is_completed_full_loss
        FROM completed_orders
    ),
    line_facts AS (
        SELECT sl.spu_pk,
               sl.order_pk,
               sl.quantity,
               sl.unit_price,
               sl.quantity * sl.unit_price AS line_sales_vnd,
               orders.status,
               orders.is_paid,
               orders.is_settled,
               orders.is_projection_sample,
               orders.is_current_window,
               orders.is_projection_target,
               orders.is_delivery_terminal,
               orders.is_terminal_full_loss,
               orders.is_completed,
               orders.is_completed_full_loss,
               orders.is_return_refund,
               orders.order_at,
               least(sl.quantity, coalesce(cc.confirmed_qty, 0)) AS confirmed_qty,
               CASE
                   WHEN orders.is_completed_full_loss THEN sl.quantity
                   ELSE 0
               END AS confirmed_full_loss_qty,
               CASE
                   WHEN orders.customer_refund_vnd <> 0
                   THEN abs(orders.customer_refund_vnd)
                        * (sl.quantity * sl.unit_price)
                        / nullif(orders.order_gmv_vnd, 0)
                   ELSE coalesce(cc.confirmed_refund_amount, 0)
               END AS basis_refund_amount,
               coalesce(cc.confirmed_refund_amount, 0) AS confirmed_refund_amount,
               CASE
                   WHEN orders.is_terminal_full_loss THEN sl.quantity
                   ELSE 0
               END AS terminal_full_loss_qty,
               greatest(
                   sl.quantity - least(sl.quantity, coalesce(cc.confirmed_qty, 0)),
                   0
               ) AS unresolved_qty,
               CASE
                   WHEN orders.is_completed_full_loss THEN 0
                   ELSE sl.quantity
               END AS unresolved_full_loss_qty
        FROM commerce.sales_order_lines sl
        JOIN classified_orders orders ON orders.order_pk = sl.order_pk
        LEFT JOIN completed_cases cc ON cc.sales_order_line_id = sl.id
        WHERE sl.spu_pk = ANY(CAST(:selected_pks AS bigint[]))
    )
    """


_SQL_CURRENT_FULL_LOSS_COLUMNS = """
           count(DISTINCT order_pk) FILTER (
               WHERE is_current_window AND is_completed_full_loss)
               AS current_strict_full_loss_order_count,
           coalesce(sum(confirmed_full_loss_qty) FILTER (
               WHERE is_current_window), 0)
               AS current_strict_full_loss_qty,
           coalesce(sum(confirmed_full_loss_qty) FILTER (
               WHERE is_current_window AND status = 'CANCELLED'), 0)
               AS current_strict_full_loss_cancelled_qty
"""


_SQL_CURRENT_FULL_LOSS = text(
    _SQL_ROI_PROJECTION_BODY + "SELECT spu_pk, "
    + _SQL_CURRENT_FULL_LOSS_COLUMNS + " FROM line_facts GROUP BY spu_pk"
)


_SQL_ROI_PROJECTION_TAIL = """
    SELECT spu_pk,
           count(DISTINCT order_pk) FILTER (
               WHERE is_paid AND is_settled AND is_projection_sample)
               AS projection_basis_order_count,
           coalesce(sum(quantity) FILTER (
               WHERE is_paid AND is_settled AND is_projection_sample), 0)
               AS projection_basis_qty,
           coalesce(sum(line_sales_vnd) FILTER (
               WHERE is_paid AND is_settled AND is_projection_sample), 0)
               AS projection_basis_sales_vnd,
           coalesce(sum(basis_refund_amount) FILTER (
               WHERE is_paid AND is_settled AND is_projection_sample), 0)
               AS projection_basis_refund_amount_vnd,
           count(DISTINCT order_pk) FILTER (
               WHERE is_projection_sample
                 AND ((is_paid AND is_delivery_terminal)
                      OR (is_completed_full_loss AND is_terminal_full_loss)))
               AS projection_terminal_basis_order_count,
           coalesce(sum(line_sales_vnd) FILTER (
               WHERE is_projection_sample
                 AND ((is_paid AND is_delivery_terminal)
                      OR (is_completed_full_loss AND is_terminal_full_loss))), 0)
               AS projection_terminal_basis_sales_vnd,
           coalesce(sum(line_sales_vnd) FILTER (
               WHERE is_projection_sample
                 AND is_completed_full_loss AND is_terminal_full_loss), 0)
               AS projection_terminal_full_loss_sales_vnd,
           count(DISTINCT order_pk) FILTER (
               WHERE is_projection_sample
                 AND is_completed_full_loss AND is_terminal_full_loss)
               AS projection_terminal_full_loss_order_count,
           coalesce(sum(terminal_full_loss_qty) FILTER (
               WHERE is_projection_sample
                 AND is_completed_full_loss AND is_terminal_full_loss), 0)
               AS projection_terminal_full_loss_qty,
           count(DISTINCT order_pk) FILTER (
               WHERE is_projection_sample AND is_completed)
               AS projection_completed_basis_order_count,
           count(DISTINCT order_pk) FILTER (
               WHERE is_projection_sample AND is_completed_full_loss)
               AS projection_completed_full_loss_order_count,
           count(DISTINCT order_pk) FILTER (
               WHERE is_projection_sample
                 AND is_paid AND is_delivery_terminal)
               AS projection_delivered_basis_order_count,
           count(DISTINCT order_pk) FILTER (
               WHERE is_projection_sample
                 AND is_paid AND is_delivery_terminal
                 AND (is_completed_full_loss OR is_return_refund))
               AS projection_delivered_full_loss_order_count,
""" + _SQL_CURRENT_FULL_LOSS_COLUMNS + """,
           count(DISTINCT order_pk) FILTER (
               WHERE is_projection_target
                 AND is_paid AND NOT is_settled AND status <> 'CANCELLED')
               AS unsettled_order_count,
           count(DISTINCT order_pk) FILTER (
               WHERE is_projection_target
                 AND is_paid
                 AND NOT is_settled
                 AND status <> 'CANCELLED'
                 AND NOT is_delivery_terminal
                 AND NOT is_terminal_full_loss)
               AS full_loss_exposure_unsettled_order_count,
           count(DISTINCT order_pk) FILTER (
               WHERE is_projection_target
                 AND is_paid AND NOT is_settled AND status <> 'CANCELLED'
                 AND unresolved_qty > 0)
               AS unresolved_unsettled_order_count,
           count(DISTINCT order_pk) FILTER (
               WHERE is_projection_target
                 AND is_paid
                 AND NOT is_settled
                 AND status <> 'CANCELLED'
                 AND NOT is_delivery_terminal
                 AND unresolved_full_loss_qty > 0)
               AS unresolved_full_loss_exposure_order_count,
           coalesce(sum(confirmed_refund_amount) FILTER (
               WHERE is_projection_target
                 AND is_paid AND NOT is_settled AND status <> 'CANCELLED'), 0)
               AS confirmed_unsettled_refund_amount_vnd,
           coalesce(sum(confirmed_refund_amount) FILTER (
               WHERE is_projection_target
                 AND is_paid
                 AND NOT is_settled
                 AND status <> 'CANCELLED'
                 AND NOT is_delivery_terminal
                 AND NOT is_terminal_full_loss), 0)
               AS confirmed_full_loss_exposure_refund_amount_vnd,
           count(DISTINCT order_pk) FILTER (
               WHERE is_projection_target
                 AND is_paid
                 AND NOT is_settled
                 AND status <> 'CANCELLED'
                 AND NOT is_terminal_full_loss
                 AND confirmed_full_loss_qty > 0)
               AS confirmed_unsettled_full_loss_order_count,
           count(DISTINCT order_pk) FILTER (
               WHERE is_projection_target
                 AND is_paid
                 AND NOT is_settled
                 AND status <> 'CANCELLED'
                 AND NOT is_delivery_terminal
                 AND confirmed_full_loss_qty > 0)
               AS confirmed_full_loss_exposure_order_count,
           coalesce(sum(confirmed_full_loss_qty) FILTER (
               WHERE is_projection_target
                 AND is_paid AND NOT is_settled AND status <> 'CANCELLED'), 0)
               AS confirmed_unsettled_full_loss_qty,
           coalesce(sum(confirmed_full_loss_qty) FILTER (
               WHERE is_projection_target
                 AND is_paid
                 AND NOT is_settled
                 AND status <> 'CANCELLED'
                 AND NOT is_delivery_terminal
                 AND NOT is_terminal_full_loss), 0)
               AS confirmed_full_loss_exposure_qty,
           coalesce(sum(unresolved_qty) FILTER (
               WHERE is_projection_target
                 AND is_paid AND NOT is_settled AND status <> 'CANCELLED'), 0)
               AS unresolved_unsettled_qty,
           coalesce(sum(unresolved_full_loss_qty) FILTER (
               WHERE is_projection_target
                 AND is_paid
                 AND NOT is_settled
                 AND status <> 'CANCELLED'
                 AND NOT is_delivery_terminal
                 AND NOT is_terminal_full_loss), 0)
               AS unresolved_full_loss_exposure_qty,
           coalesce(sum(line_sales_vnd) FILTER (
               WHERE is_projection_target
                 AND is_paid
                 AND NOT is_settled
                 AND status <> 'CANCELLED'
                 AND NOT is_delivery_terminal
                 AND NOT is_terminal_full_loss), 0)
               AS full_loss_exposure_unsettled_sales_vnd,
           coalesce(sum(unresolved_qty * unit_price) FILTER (
               WHERE is_projection_target
                 AND is_paid AND NOT is_settled AND status <> 'CANCELLED'), 0)
               AS unresolved_unsettled_sales_vnd
    FROM line_facts
    -- GROUPING SETS：同一份 line_facts 一次聚合出 per-SPU 行（spu_pk 非空）
    -- 和一行全范围行（spu_pk 为空）。scope 计数因此与 per-SPU 投影同源同快照，
    -- 不再需要第二条重算整条 CTE 链的独立语句。
    GROUP BY GROUPING SETS ((spu_pk), ())
    """


# scope 计数的窗口版回归参照 SQL（生产不再执行）已迁到
# tests/support/spu_projection_scope_counts.py 的
# _SQL_ROI_PROJECTION_SCOPE_COUNTS；文本逐字一致，供回归对比与物化守卫使用。

# 投影 scope 统计（日维度）
# 与 _SQL_ROI_PROJECTION_SCOPE_COUNTS 同源同口径，只把归属日与店铺切出来：
# 归属日取 line_facts.order_at（= coalesce(so.order_time, so.paid_at)，与
# is_current_window 的窗口过滤同一个时间戳），店铺取该 SPU 所属店铺。一单
# 只落进一天，按天求和等于窗口口径的全局 distinct 计数。
_SQL_ROI_PROJECTION_SCOPE_COUNTS_DAILY = text(
    _SQL_ROI_PROJECTION_BODY
    + """
    SELECT spu.shop_pk,
           (line_facts.order_at AT TIME ZONE :reporting_timezone)::date AS report_day,
           count(DISTINCT line_facts.order_pk) FILTER (
               WHERE line_facts.is_current_window
                 AND line_facts.is_completed_full_loss)
               AS current_strict_full_loss_order_count
    FROM line_facts
    JOIN commerce.products_spu spu ON spu.id = line_facts.spu_pk
    GROUP BY spu.shop_pk, report_day
    """
)


_SQL_ROI_PROJECTION = text(_SQL_ROI_PROJECTION_BODY + _SQL_ROI_PROJECTION_TAIL)


_DAILY_LOSS_SELECT = """
    SELECT spu_pk,
           (order_at AT TIME ZONE :reporting_timezone)::date AS report_day,
           {order_ids}
           coalesce(sum(confirmed_full_loss_qty) FILTER (
               WHERE is_current_window AND status = 'CANCELLED'), 0)
               AS full_loss_cancelled_qty,
           count(*) FILTER (
               WHERE is_current_window AND status = 'CANCELLED'
                 AND is_completed_full_loss AND quantity IS NULL)
               AS full_loss_cancelled_missing_qty,
           count(DISTINCT order_pk) FILTER (
               WHERE is_current_window AND is_completed_full_loss)
               AS current_strict_full_loss_order_count,
           coalesce(sum(confirmed_full_loss_qty) FILTER (
               WHERE is_current_window), 0)
               AS current_strict_full_loss_qty,
           -- 与窗口 _SQL_ROI_PROJECTION_SCOPE_COUNTS.current_strict_full_loss_qty
           -- 定义完全相同（同一 _SQL_ROI_PROJECTION_BODY / line_facts）。
           coalesce(sum(confirmed_full_loss_qty) FILTER (
               WHERE is_current_window), 0)
               AS strict_full_loss_qty
    FROM line_facts
    GROUP BY spu_pk, report_day
    """


_SQL_ROI_PROJECTION_DAILY = text(
    _SQL_ROI_PROJECTION_BODY + _DAILY_LOSS_SELECT.format(order_ids="")
)
