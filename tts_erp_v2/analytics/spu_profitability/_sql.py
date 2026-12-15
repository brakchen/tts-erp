"""SQL statements and resolved query variants for SPU profitability."""

from __future__ import annotations

from sqlalchemy import text

from tts_erp_v2.analytics._shop_sales_lines import with_resolved_shop_lines
from tts_erp_v2.analytics.finance.source import COMPONENT_SOURCE, RATE_TABLE, TX_SOURCE
from tts_erp_v2.plugin.ads.campaign_status import spu_ad_delivery_view

# ═════════════════════════════════════════════════════════════════════
# §3.2 SQL 常量集
# ═════════════════════════════════════════════════════════════════════

# 主表 SQL ── 广告域（v8.1：随日期切片 + 单源 ad_daily）
# 2026-09-15 之前从 plugin.ad_daily ∪ ad_today 全窗口累计（v7），ROI 分母恒定。
# v8.1 修 v8 选错源问题：v8 误读 ad_today（已被遗弃的临时表，仅 09-13+ 2 天），
# 切到 ad_daily 才是当前生产主源（覆盖 07-10 ~ 09-13，45 天 × 17k+ 行）。
#   - 只读 plugin.ad_daily；ad_today 已于 2026-12-12 chore/retire-ad-today
#     退役 DROP，不再存在。
#   - 按 day BETWEEN :ws AND :we 裁剪（与销售/退款同语义）；:ws/:we 任一为 NULL
#     时该侧条件短路（沿用 spu_roi 既有可空窗口约定）。
# 已知数据窗口缺口：merge job 2026-09-13 禁用后 ad_daily 未增——09-14+ 选
# 日期范围 ad 消耗仍为 0。需重启用 merge job 或迁移 Chrome 扩展写入
# 路径以填实 09-14+（不在本 lane；v8 §10 follow-up 提级为 P0）。
_SQL_ROI_AD = text(
    """
    SELECT spu_pk,
           count(DISTINCT campaign_id)::int          AS ad_count,
           coalesce(sum(mixed_real_cost), 0)         AS spend,
           coalesce(sum(onsite_roi2_shopping_value), 0) AS gmv_ad,
           coalesce(sum(onsite_roi2_shopping_sku), 0)::bigint AS ad_orders,
           min(day)                                  AS ad_first_day,
           max(day)                                  AS ad_last_day
    FROM (
        SELECT d.campaign_id, d.product_id, d.day,
               d.mixed_real_cost, d.onsite_roi2_shopping_sku,
               d.onsite_roi2_shopping_value,
               cp.id AS spu_pk
        FROM plugin.ad_daily d
        LEFT JOIN commerce.shops ca ON ca.platform = 'tiktok' AND ca.shop_id = d.seller_id
        LEFT JOIN commerce.products_spu cp ON cp.shop_pk = ca.id AND cp.spu_id = d.product_id
        WHERE d.endpoint = '/oec_ads/shopping/v1/oec/stat/post_product_list'
          AND d.seller_id = ANY(CAST(:selected_seller_ids AS text[]))
          AND cp.id = ANY(CAST(:selected_pks AS bigint[]))
          AND (CAST(:ad_start AS date) IS NULL
               OR d.day >= CAST(:ad_start AS date))
          AND (CAST(:ad_end AS date) IS NULL
               OR d.day < CAST(:ad_end AS date))
    ) combined
    WHERE spu_pk IS NOT NULL
    GROUP BY spu_pk
    """
)

_SQL_ROI_AD_DAILY = text(
    """
    SELECT cp.id AS spu_pk,
           d.day AS report_day,
           coalesce(sum(d.mixed_real_cost), 0)           AS spend_usd,
           coalesce(sum(d.onsite_roi2_shopping_value), 0) AS ad_gmv_usd,
           coalesce(sum(d.onsite_roi2_shopping_sku), 0)::bigint AS ad_orders
    FROM plugin.ad_daily d
    LEFT JOIN commerce.shops ca ON ca.platform = 'tiktok' AND ca.shop_id = d.seller_id
    LEFT JOIN commerce.products_spu cp ON cp.shop_pk = ca.id AND cp.spu_id = d.product_id
    WHERE d.endpoint = '/oec_ads/shopping/v1/oec/stat/post_product_list'
      AND d.seller_id = ANY(CAST(:selected_seller_ids AS text[]))
      AND cp.id = ANY(CAST(:selected_pks AS bigint[]))
      AND (CAST(:ad_start AS date) IS NULL
           OR d.day >= CAST(:ad_start AS date))
      AND (CAST(:ad_end AS date) IS NULL
           OR d.day < CAST(:ad_end AS date))
    GROUP BY cp.id, d.day
    """
)

# 当前广告投放状态(v11 新增):与日期窗口无关的"当前态"。链接复用
# _SQL_ROI_AD 同一链路(ad_daily product 维度 → shops/products_spu),
# 按归属键优先取最近的明确商品状态。旧版小时快照缺失状态时保留此前的投放证据。
# 状态取 plugin.ad_campaigns 最新观察(LEFT JOIN 保留"有链接但从未观察"),
# 原始码解释统一走 plugin.ads.campaign_status 的 campaign_status_view /
# spu_ad_delivery_view,不在 SQL 内复制状态逻辑。
_SQL_ROI_AD_STATUS = text(
    """
    SELECT d.spu_pk,
           d.campaign_id,
           d.product_status, d.source_kind,
           ac.raw_primary_status,
           ac.raw_status,
           ac.raw_opt_status,
           ac.observed_at,
           ac.received_at
    FROM (
        SELECT DISTINCT ON (cp.id, d.advertiser_id, d.campaign_id)
               cp.id AS spu_pk, d.seller_id, d.advertiser_id, d.campaign_id,
               d.metrics_extra ->> 'product_status' AS product_status, d.source_kind
        FROM commerce.products_spu cp
        JOIN commerce.shops ca ON ca.platform = 'tiktok' AND ca.id = cp.shop_pk
        JOIN plugin.ad_daily d
          ON d.seller_id = ca.shop_id AND d.product_id = cp.spu_id
        WHERE d.endpoint = '/oec_ads/shopping/v1/oec/stat/post_product_list'
          AND d.seller_id = ANY(CAST(:selected_seller_ids AS text[]))
          AND cp.id = ANY(CAST(:selected_pks AS bigint[]))
        ORDER BY cp.id, d.advertiser_id, d.campaign_id,
                 COALESCE((d.metrics_extra ->> 'product_status') IN ('available', 'excluded'), FALSE) DESC,
                 d.day DESC, d.updated_at DESC, d.id DESC
    ) d
    LEFT JOIN plugin.ad_campaigns ac
      ON ac.seller_id = d.seller_id
     AND ac.advertiser_id = d.advertiser_id
     AND ac.campaign_id = d.campaign_id
    """
)

# 无广告链接的 SPU 的兜底视图(无投放记录);有链接但未观察由
# spu_ad_delivery_view 产出 unobserved。
_AD_DELIVERY_NONE = spu_ad_delivery_view(())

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
           count(DISTINCT so.id) FILTER (
               WHERE c.case_type = 'RETURN_AND_REFUND' AND c.order_pk = so.id
           )::int AS return_refund_order_count"""
    + _SQL_ROI_REFUND_SCOPE_FROM
    + "    "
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
