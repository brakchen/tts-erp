"""Regression reference: projected-profit scope counts (window variant).

生产路径不再单独执行这条语句：scope 计数改由
``tts_erp_v2.analytics.spu_profitability._implementation._SQL_ROI_PROJECTION``
的全范围行给出（见 ``_projection_scope_counts``）。这里保留窗口版参照副本
（同一 CTE 链 + 同一组计数表达式，独立于合并语句的尾部聚合），供回归对比
与物化守卫测试使用。

迁入自 ``_implementation.py`` 原 ``_SQL_ROI_PROJECTION_SCOPE_COUNTS``（文本逐字一致）。
"""

from __future__ import annotations

from sqlalchemy import text

_SQL_ROI_PROJECTION_SCOPE_COUNTS = text(
    """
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
        JOIN finance.settlement_transactions st ON st.order_pk = selected.order_pk
        JOIN finance.settlement_components sc ON sc.transaction_id = st.id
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
               coalesce(sum(cl.quantity), 0) AS confirmed_qty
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
        SELECT sl.order_pk,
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
    SELECT count(DISTINCT order_pk) FILTER (
               WHERE is_paid AND is_settled AND is_projection_sample)
               AS projection_basis_order_count,
           count(DISTINCT order_pk) FILTER (
               WHERE is_projection_sample
                 AND ((is_paid AND is_delivery_terminal)
                      OR (is_completed_full_loss AND is_terminal_full_loss)))
               AS projection_terminal_basis_order_count,
           count(DISTINCT order_pk) FILTER (
               WHERE is_projection_sample
                 AND is_completed_full_loss AND is_terminal_full_loss)
               AS projection_terminal_full_loss_order_count,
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
           count(DISTINCT order_pk) FILTER (
               WHERE is_current_window AND is_completed_full_loss)
               AS current_strict_full_loss_order_count,
           coalesce(sum(confirmed_full_loss_qty) FILTER (
               WHERE is_current_window), 0)
               AS current_strict_full_loss_qty,
           coalesce(sum(confirmed_full_loss_qty) FILTER (
               WHERE is_current_window AND status = 'CANCELLED'), 0)
               AS current_strict_full_loss_cancelled_qty,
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
               AS unresolved_full_loss_exposure_order_count
    FROM line_facts
    """
)
