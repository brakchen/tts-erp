"""Private PostgreSQL implementation for the v10 SPU profitability module.

This file owns fact queries, cost resolution, normalization, global order-level
deduplication, and evidence reads.  The pure business formula lives in
``_formula_v10.py``; request-level snapshot ownership lives in ``_snapshot.py``.
HTTP routes and wire formatting are intentionally absent.

The stable ``/v2/analytics/spu-roi`` name remains only in the adapter because it
is an existing client contract.  The canonical business rubric is
``docs/business/spu-profitability.md`` v10.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, cast

from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.analytics._shop_sales_lines import with_resolved_shop_lines
from tts_erp_v2.analytics.spu_profitability import _query_reader
from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE
from tts_erp_v2.analytics.spu_profitability._formula_v10 import (
    FormulaInput,
    FormulaOutput,
    ProjectionInput,
    calculate,
    calculate_order_metrics,
    calculate_projection,
    daily_roi_ratios,
    scope_overall_ratios,
)
from tts_erp_v2.analytics.spu_profitability._price_stats import (
    PriceStatsBasis,
    PriceStatsOverview,
    PriceStatsRequest,
    build_price_stats,
    is_price_sort_field,
    price_sort_value,
    price_stats_capability_query,
    price_stats_query,
    split_price_rows,
)
from tts_erp_v2.analytics.spu_profitability._projection import (
    ProjectionPolicy,
    projection_warning_codes,
)
from tts_erp_v2.analytics.spu_profitability._query_reader import ReadQuery
from tts_erp_v2.analytics.spu_profitability._selection import (
    selected_spu_query,
    wide_spu_query,
)
from tts_erp_v2.analytics.spu_profitability._types import (
    DailyNetProfit,
    DailyProfitAndRoi,
    DailyRoi,
    DailyRoiComponents,
    FormulaConstants,
    FormulaStatus,
    FxBasis,
    FxRateUnavailable,
    ProfitabilityBasis,
    ProfitabilityOverview,
    ProfitabilityTotals,
    ProfitScope,
    ProjectionBasis,
    ProjectionStatus,
    ShopDailyScopeCounts,
    ShopFeeRateEntry,
    ShopFeeRateEstimate,
    SpuDailyFacts,
    SpuFormulaConstants,
    SpuProfitability,
    SpuSelection,
)
from tts_erp_v2.commerce.shop_access import (
    authorized_shop_clause,
    require_authorized_shop,
)
from tts_erp_v2.db.constants import (
    PAID_SALES_ORDER_STATUSES,
    SHOP_FEE_RATE_CALCULATION_VERSION,
)
from tts_erp_v2.fx.rates import load_rate_map
from tts_erp_v2.plugin.ads.campaign_status import (
    campaign_status_view,
    spu_ad_delivery_view,
)
from tts_erp_v2.reporting.purchase_cost import (
    DEFAULT_PURCHASE_UNIT_COST_CNY,
    PurchasePrice,
    effective_purchase_prices_query,
    load_effective_purchase_prices,
    purchase_prices_from_rows,
)

log = logging.getLogger(__name__)

# ═════════════════════════════════════════════════════════════════════
# §3.1 模块抽取：常量（口径见 dashboard §4 + D9/D10 实测重定）
# ═════════════════════════════════════════════════════════════════════

# K1 默认 = 40 CNY/件（D1 拍板：原 K1=30 作废；≈ $5.95/件 @0.148823）
K1_DEFAULT_CNY = DEFAULT_PURCHASE_UNIT_COST_CNY
# 平台佣金基线 r̂（dashboard D10 2026-09-06 实测重定）
# 2026-09-29 起为兜底值：reporting.shop_fee_rate_estimates 有当前口径实测行的
# 店铺使用近 180 天费率；analytics.shop_fee_rate 每 24h 重算。无新鲜实测样本
# 的店铺回退此基线。
FEE_RATE_BASELINE = Decimal("0.308")

_RATE_Q8 = Decimal("0.00000001")

# 售后/case 完结状态白名单（与旧实现一致）
_CASE_COMPLETED_STATUSES = (
    "CANCELLATION_REQUEST_COMPLETE",
    "RETURN_OR_REFUND_REQUEST_COMPLETE",
)

_TRACK_ACTION_CODE_OVERSEAS = 38301  # "Arrived in destination country/region"
_TRACK_ACTION_CODE_RETURNED_TO_SELLER = 80101
_TRACK_ACTION_CODE_DELIVERED = 50101  # "Your package was delivered!"
_DELIVERY_TERMINAL_ORDER_STATUSES = ("DELIVERED", "COMPLETED")
_DELIVERY_TERMINAL_SHIPMENT_STATUSES = ("DELIVERED",)

# 明细 orders 上限（D6 拍板；原行内钻取面板已删除，仅 explain_spu 使用）
_ORDERS_MAX = 500




# ═════════════════════════════════════════════════════════════════════
# §3.2 SQL 常量集
# ═════════════════════════════════════════════════════════════════════

# 主表 SQL ── 广告域（v8.1：随日期切片 + 单源 ad_daily）
# 2026-09-15 之前从 plugin.ad_daily ∪ ad_today 全窗口累计（v7），ROI 分母恒定。
# v8.1 修 v8 选错源问题：v8 误读 ad_today（已被遗弃的临时表，仅 09-13+ 2 天），
# 切到 ad_daily 才是当前生产主源（覆盖 07-10 ~ 09-13，45 天 × 17k+ 行）。
#   - 只读 plugin.ad_daily；ad_today 调为未来 merge job 重新启用后的回填目标，
#     不进 SQL 取数路径。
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
# _SQL_ROI_AD 同一链路(ad_daily product 维度 → shops/products_spu),每个完整
# 归属键取最新日报的 product_status,避免历史链接把已移除商品重新判为在投。
# 状态取 plugin.ad_campaigns 最新观察(LEFT JOIN 保留"有链接但从未观察"),
# 原始码解释统一走 plugin.ads.campaign_status 的 campaign_status_view /
# spu_ad_delivery_view,不在 SQL 内复制状态逻辑。
_SQL_ROI_AD_STATUS = text(
    """
    SELECT d.spu_pk,
           d.campaign_id,
           d.product_status,
           ac.raw_primary_status,
           ac.raw_status,
           ac.raw_opt_status,
           ac.observed_at,
           ac.received_at
    FROM (
        SELECT DISTINCT ON (cp.id, d.advertiser_id, d.campaign_id)
               cp.id AS spu_pk, d.seller_id, d.advertiser_id, d.campaign_id,
               d.metrics_extra ->> 'product_status' AS product_status
        FROM commerce.products_spu cp
        JOIN commerce.shops ca ON ca.platform = 'tiktok' AND ca.id = cp.shop_pk
        JOIN plugin.ad_daily d
          ON d.seller_id = ca.shop_id AND d.product_id = cp.spu_id
        WHERE d.endpoint = '/oec_ads/shopping/v1/oec/stat/post_product_list'
          AND d.seller_id = ANY(CAST(:selected_seller_ids AS text[]))
          AND cp.id = ANY(CAST(:selected_pks AS bigint[]))
        ORDER BY cp.id, d.advertiser_id, d.campaign_id,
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
_SQL_ROI_SALES = text(
    """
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
        JOIN finance.settlement_transactions st ON st.order_pk = selected.order_pk
        JOIN finance.settlement_components sc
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
                coalesce(cr.confirmed_refund_vnd, 0) AS confirmed_refund_vnd
        FROM commerce.sales_order_lines sl
        JOIN order_gmv og ON og.order_pk = sl.order_pk
        LEFT JOIN order_settlement os ON os.order_pk = sl.order_pk
        LEFT JOIN confirmed_refunds cr ON cr.sales_order_line_id = sl.id
        WHERE sl.spu_pk = ANY(CAST(:selected_pks AS bigint[]))
    )
    SELECT spu_pk,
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
    GROUP BY spu_pk
    """
)

# 预计事实：已完结样本包含已结算、已送达和结果已确定的国内取消订单。
# 全损分子包含已付款订单的 80101 终局物流全损、海外/送达后全额退款，
# 以及同时有 38301 与 80101 的货到付款取消单货本损失；
# 国内取消进入分母但不进入分子。该订单全损率应用于尚未送达的未结算风险池，
# 同时预测订单数、件数和费后收入折损。
_SQL_ROI_SALES_DAILY = text(
    """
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
        JOIN finance.settlement_transactions st ON st.order_pk = selected.order_pk
        JOIN finance.settlement_components sc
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
               coalesce(cr.confirmed_refund_vnd, 0) AS confirmed_refund_vnd,
               (coalesce(so.order_time, so.paid_at)
                   AT TIME ZONE :reporting_timezone)::date AS report_day
        FROM commerce.sales_order_lines sl
        JOIN commerce.sales_orders so ON so.id = sl.order_pk
        JOIN order_gmv og ON og.order_pk = sl.order_pk
        LEFT JOIN order_settlement os ON os.order_pk = sl.order_pk
        LEFT JOIN confirmed_refunds cr ON cr.sales_order_line_id = sl.id
        WHERE sl.spu_pk = ANY(CAST(:selected_pks AS bigint[]))
    )
    SELECT spu_pk,
           report_day,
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
    GROUP BY spu_pk, report_day
    """
)

# 预计利润投影 ── 中间 CTE 链 order_facts → exposed_orders → completed_orders
# → classified_orders 每层只被引用一次，PostgreSQL 会内联它们，把 order_facts
# 里的相关 EXISTS 在每个引用点重新展开（生产只读实测：184 个 SubPlan 节点、
# 62 次 fulfillment.shipments 全表扫）。显式 MATERIALIZED 让整条链只算一次，
# 单条查询 16,485 ms → 199 ms，payload 逐字段一致。line_facts 保持不物化
# （多物化一层实测 216 ms，无收益）。依据见
# docs/testing/cockpit-projection-performance-2026-12-07.md。
_SQL_ROI_PROJECTION_BODY = """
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

# scope 计数的口径参考副本（同一 CTE 链 + 同一组计数表达式，独立于合并语句的
# 尾部聚合）。生产路径不再单独发送这条语句：scope 计数改由 _SQL_ROI_PROJECTION
# 的全范围行给出，见 _projection_scope_counts。保留它是为了给回归对比和物化
# 守卫一个独立参照。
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
_SQL_ROI_PROJECTION_DAILY = text(
    _SQL_ROI_PROJECTION_BODY
    + """
    SELECT spu_pk,
           (order_at AT TIME ZONE :reporting_timezone)::date AS report_day,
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
_SQL_ROI_REFUNDS = text(
    """
    SELECT sl.spu_pk,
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
                 AND cl.refund_amount IS NULL)::int         AS refund_cancelled_missing_lines
    FROM after_sales.cases c
    JOIN after_sales.case_lines cl ON cl.case_id = c.id
    JOIN commerce.sales_order_lines sl ON sl.id = cl.sales_order_line_id
    JOIN commerce.sales_orders so ON so.id = c.order_pk
    WHERE c.status IN (:st0, :st1)
      AND sl.spu_pk = ANY(CAST(:selected_pks AS bigint[]))
      AND (CAST(:ws AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) >= CAST(:ws AS timestamptz))
      AND (CAST(:we AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) <  CAST(:we AS timestamptz))
    GROUP BY sl.spu_pk
    """
)

# 主表 SQL ── 退款拆分（日维度；窗口跟随原订单）
# 与 _SQL_ROI_REFUNDS 同一事实口径，只多切一个归属日：归属日与窗口过滤用
# 同一个时间戳 coalesce(so.order_time, so.paid_at)，一单只落进一天。
_SQL_ROI_REFUNDS_DAILY = text(
    """
    SELECT sl.spu_pk,
           (coalesce(so.order_time, so.paid_at)
               AT TIME ZONE :reporting_timezone)::date          AS report_day,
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
                 AND cl.refund_amount IS NULL)::int         AS refund_cancelled_missing_lines
    FROM after_sales.cases c
    JOIN after_sales.case_lines cl ON cl.case_id = c.id
    JOIN commerce.sales_order_lines sl ON sl.id = cl.sales_order_line_id
    JOIN commerce.sales_orders so ON so.id = c.order_pk
    WHERE c.status IN (:st0, :st1)
      AND sl.spu_pk = ANY(CAST(:selected_pks AS bigint[]))
      AND (CAST(:ws AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) >= CAST(:ws AS timestamptz))
      AND (CAST(:we AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) <  CAST(:we AS timestamptz))
    GROUP BY sl.spu_pk, report_day
    """
)

# 主表 SQL ── 跨 SPU 范围退款订单数（全局 distinct refunded orders）
_SQL_ROI_REFUND_SCOPE = text(
    """
    SELECT count(DISTINCT so.id)::int AS refund_order_count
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
           count(DISTINCT so.id)::int AS refund_order_count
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
    GROUP BY so.shop_pk, report_day
    """
)

# 主表 SQL ── 跨 SPU 范围 distinct（order_count/cancelled/total/GMV）
_SQL_ROI_ORDER_SCOPE = text(
    """
    SELECT
      count(DISTINCT so.id) FILTER (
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
             OR so.status = 'CANCELLED'), 0)                            AS gmv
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
)

# 主表 SQL ── 跨 SPU 范围 distinct（日维度；order_count/cancelled/total/GMV）
# 与 _SQL_ROI_ORDER_SCOPE 同一事实口径，只多切归属日与店铺：归属日与窗口
# 过滤用同一个时间戳 coalesce(so.order_time, so.paid_at)，一单只落进一天，
# 按天求和等于窗口口径的全局 distinct。
_SQL_ROI_ORDER_SCOPE_DAILY = text(
    """
    SELECT
      so.shop_pk,
      (coalesce(so.order_time, so.paid_at)
          AT TIME ZONE :reporting_timezone)::date                AS report_day,
      count(DISTINCT so.id) FILTER (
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
             OR so.status = 'CANCELLED'), 0)                            AS gmv_vnd
    FROM commerce.sales_order_lines sl
    JOIN commerce.sales_orders so ON so.id = sl.order_pk
    WHERE sl.spu_pk = ANY(CAST(:pks AS bigint[]))
      AND (so.status = ANY(CAST(:paid_statuses AS text[]))
           OR so.status = 'CANCELLED')
      AND (CAST(:ws AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) >= CAST(:ws AS timestamptz))
      AND (CAST(:we AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) <  CAST(:we AS timestamptz))
    GROUP BY so.shop_pk, report_day
    """
)

_SQL_ROI_WINDOW = text(
    "SELECT min(day) AS first_day, max(day) AS last_day "
    "FROM plugin.ad_daily "
    "WHERE endpoint = '/oec_ads/shopping/v1/oec/stat/post_product_list' "
)

# 店铺级平台抽成费率日快照（analytics.shop_fee_rate 任务产出）。
# 取每店最新一行；读取侧按 MAX_ESTIMATE_AGE_DAYS 判过期后回退基线。
_SQL_SHOP_FEE_RATES = text(
    """
    SELECT DISTINCT ON (shop_pk)
           shop_pk, fee_rate, calculated_on, calculated_at, lookback_days,
           kept_order_count, kept_line_gmv, window_line_gmv,
           kept_share, total_fee, currency
    FROM reporting.shop_fee_rate_estimates
    WHERE calculation_version = :calculation_version
    ORDER BY shop_pk, calculated_at DESC
    """
)

# 表存在性探测。用 ``to_regclass``（不存在返回 NULL，永不报错）而不是 try/except：
# ``consistent_read_snapshot`` 开的是真事务（非 savepoint），语句报错会毒化整个
# 事务（后续查询全部 "current transaction is aborted"）—— 那样「回退基线」
# 反而会把整页打挂。
_SQL_SHOP_FEE_TABLE_EXISTS = text(
    "SELECT to_regclass('reporting.shop_fee_rate_estimates') IS NOT NULL"
)

#: 店铺费率快照的最大有效期（天）。超过即视为过期并回退全局基线 —— job 长
#: 期未跑时不应继续用陈旧费率估算未结算净额。
MAX_ESTIMATE_AGE_DAYS = 7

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

# ═════════════════════════════════════════════════════════════════════
# 明细 SQL（§6.3；原行内钻取面板已删除，仅 explain_spu 使用）
# ═════════════════════════════════════════════════════════════════════

# /orders — 单 SPU 窗口内订单 + 物流 + tracking
_SQL_DETAIL_ORDERS = text(
    """
    SELECT so.id AS order_pk,
           so.order_id,
           so.status,
           coalesce(so.paid_at, so.order_time) AS paid_at,
           so.paid_at AS actual_paid_at,
           sl.quantity AS qty,
           (sl.quantity * sl.unit_price) AS line_gmv_vnd,
           EXISTS (SELECT 1 FROM fulfillment.shipments sh
                   JOIN fulfillment.tracking_events te
                     ON te.shipment_id = sh.id AND te.action_code = :ac
                   WHERE sh.order_pk = so.id) AS arrived_overseas,
           (SELECT SUM(sc.amount) FROM finance.settlement_transactions st
            JOIN finance.settlement_components sc
              ON sc.transaction_id = st.id AND sc.component_code = 'SETTLEMENT'
            WHERE st.order_pk = so.id) AS settlement_vnd,
           sh.id AS shipment_pk,
           sh.status AS shipment_status,
           sh.delivered_at AS shipment_delivered_at,
           EXISTS (SELECT 1 FROM finance.settlement_transactions st
                   WHERE st.order_pk = so.id) AS is_settled,
           EXISTS (SELECT 1 FROM fulfillment.shipments sh2
                   JOIN fulfillment.tracking_events te
                     ON te.shipment_id = sh2.id
                   WHERE sh2.order_pk = so.id
                     AND te.action_code = :returned_to_seller_action_code)
               AS is_terminal_full_loss,
           EXISTS (SELECT 1 FROM fulfillment.shipments sh2
                   WHERE sh2.order_pk = so.id
                     AND (
                         sh2.status = ANY(CAST(
                             :delivery_terminal_shipment_statuses AS text[]
                         ))
                         OR sh2.delivered_at IS NOT NULL
                         OR EXISTS (
                             SELECT 1 FROM fulfillment.tracking_events te
                             WHERE te.shipment_id = sh2.id
                               AND te.action_code = :delivered_action_code
                         )
                     )) AS has_delivery_terminal_shipment,
           sh.tracking_number AS shipment_tracking_number
    FROM commerce.sales_order_lines sl
    JOIN commerce.sales_orders so ON so.id = sl.order_pk
    LEFT JOIN fulfillment.shipments sh ON sh.order_pk = so.id
    WHERE sl.spu_pk = :spu_pk
      AND (CAST(:ws AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) >= CAST(:ws AS timestamptz))
      AND (CAST(:we AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) <  CAST(:we AS timestamptz))
    ORDER BY coalesce(so.order_time, so.paid_at) DESC NULLS LAST, so.id DESC
    LIMIT :lim
    """
)

_SQL_DETAIL_STRICT_REFUNDS = text(
    """
    SELECT c.order_pk, coalesce(sum(cl.refund_amount), 0) AS refund_amount
    FROM after_sales.cases c
    JOIN after_sales.case_lines cl ON cl.case_id = c.id
    WHERE c.order_pk = ANY(CAST(:order_pks AS bigint[]))
      AND c.status IN (:st0, :st1)
      AND c.case_type IN (
          'REFUND_ONLY', 'RETURN_AND_REFUND', 'CANCELLATION', 'CANCEL'
      )
    GROUP BY c.order_pk
    """
)

_SQL_DETAIL_SETTLED_REFUNDS = text(
    """
    SELECT st.order_pk,
           coalesce(sum(sc.amount) FILTER (
               WHERE sc.component_code = 'CUSTOMER_REFUND'), 0) AS refund_amount
    FROM finance.settlement_transactions st
    JOIN finance.settlement_components sc ON sc.transaction_id = st.id
    WHERE st.order_pk = ANY(CAST(:order_pks AS bigint[]))
    GROUP BY st.order_pk
    """
)

_SQL_DETAIL_TRACKING = text(
    """
    SELECT te.shipment_id, te.action_code,
           te.event_at,
           te.description
    FROM fulfillment.tracking_events te
    WHERE te.shipment_id = ANY(CAST(:shipment_pks AS bigint[]))
    ORDER BY te.shipment_id, te.event_at ASC NULLS LAST, te.id ASC
    """
)

# /settlements — 已结算订单的组件拆分
_SQL_DETAIL_SETTLEMENTS = text(
    """
    SELECT so.id AS order_pk,
           so.order_id,
           so.status AS order_status,
           st.id AS txn_pk,
           st.transaction_time AS statement_time
    FROM commerce.sales_orders so
    JOIN finance.settlement_transactions st ON st.order_pk = so.id
    WHERE so.id IN (
        SELECT order_pk FROM commerce.sales_order_lines
        WHERE spu_pk = :spu_pk
    )
      AND (CAST(:ws AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) >= CAST(:ws AS timestamptz))
      AND (CAST(:we AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) < CAST(:we AS timestamptz))
    ORDER BY st.transaction_time DESC NULLS LAST, st.id DESC
    """
)

# Shared by orders and settlements; the denominator includes unmapped/other SPUs.
_SQL_DETAIL_ORDER_GMV = text(
    """
    SELECT sl.order_pk,
           COALESCE(SUM(sl.quantity * sl.unit_price), 0) AS order_gmv_vnd,
           COALESCE(SUM(sl.quantity * sl.unit_price)
               FILTER (WHERE sl.spu_pk = CAST(:spu_pk AS bigint)), 0) AS spu_gmv_vnd
    FROM commerce.sales_order_lines sl
    WHERE sl.order_pk = ANY(CAST(:order_pks AS bigint[]))
    GROUP BY sl.order_pk
    """
)

_SQL_DETAIL_SETTLE_COMPONENTS = text(
    """
    SELECT sc.transaction_id, sc.component_code, sc.amount, sc.currency
    FROM finance.settlement_components sc
    WHERE sc.transaction_id = ANY(CAST(:txn_pks AS bigint[]))
    ORDER BY sc.transaction_id, sc.component_code
    """
)

# /cases — 售后 case（带 order_id 关联）
_SQL_DETAIL_CASES = text(
    """
    SELECT c.id AS case_pk,
           c.external_case_id AS case_id,
           c.order_pk,
           so.order_id,
           c.case_type,
           c.status,
           cl.quantity,
           cl.refund_amount,
           c.reason_code,
           c.reason_text,
           c.updated_at_source,
           sl.spu_pk
    FROM after_sales.cases c
    LEFT JOIN after_sales.case_lines cl ON cl.case_id = c.id
    LEFT JOIN commerce.sales_order_lines sl ON sl.id = cl.sales_order_line_id
    LEFT JOIN commerce.sales_orders so ON so.id = c.order_pk
    WHERE sl.spu_pk = :spu_pk
      AND (CAST(:ws AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) >= CAST(:ws AS timestamptz))
      AND (CAST(:we AS timestamptz) IS NULL
           OR coalesce(so.order_time, so.paid_at) <  CAST(:we AS timestamptz))
    ORDER BY c.updated_at_source DESC NULLS LAST, c.id DESC
    """
)

# /ads — scoped campaign × SPU; costs remain daily facts, state is current.
# 主表 _SQL_ROI_AD 同语义；每日事实按本地日期边界裁剪。
_SQL_DETAIL_ADS = text(
    """
    WITH costs AS (
        SELECT d.seller_id, d.advertiser_id, d.campaign_id,
               sum(d.mixed_real_cost) AS spend,
               sum(d.onsite_roi2_shopping_sku)::bigint AS ad_orders,
               min(d.day) AS first_day,
               max(d.day) AS last_day
        FROM plugin.ad_daily d
        JOIN commerce.shops s ON s.platform = 'tiktok' AND s.shop_id = d.seller_id
        JOIN commerce.products_spu cp ON cp.shop_pk = s.id AND cp.spu_id = d.product_id
        WHERE cp.id = :spu_pk
          AND d.endpoint = '/oec_ads/shopping/v1/oec/stat/post_product_list'
          AND (CAST(:ad_start AS date) IS NULL
               OR d.day >= CAST(:ad_start AS date))
          AND (CAST(:ad_end AS date) IS NULL
               OR d.day < CAST(:ad_end AS date))
        GROUP BY d.seller_id, d.advertiser_id, d.campaign_id
    )
    SELECT costs.*, to_jsonb(campaign) AS campaign_snapshot
    FROM costs
    LEFT JOIN plugin.ad_campaigns campaign
      ON campaign.seller_id = costs.seller_id
      AND campaign.advertiser_id = costs.advertiser_id
      AND campaign.campaign_id = costs.campaign_id
    ORDER BY costs.last_day DESC NULLS LAST, costs.campaign_id, costs.advertiser_id
    """
)


# ═════════════════════════════════════════════════════════════════════
# 工具函数
# ═════════════════════════════════════════════════════════════════════


def _resolve_fx_basis(sess: Session) -> FxBasis:
    """Load the mandatory database FX snapshot used by one calculation."""
    rm = load_rate_map(sess, base_code="USD")
    if rm is None or not {"VND", "CNY"} <= set(rm.rates):
        raise FxRateUnavailable(
            "USD exchange-rate snapshot must contain both VND and CNY"
        )
    cny_rate = rm.rates["CNY"]
    vnd_rate = rm.rates["VND"]
    if (
        not cny_rate.is_finite()
        or not vnd_rate.is_finite()
        or cny_rate <= 0
        or vnd_rate <= 0
    ):
        raise FxRateUnavailable(
            "USD exchange-rate snapshot must contain finite positive rates"
        )
    cny_usd = (Decimal(1) / cny_rate).quantize(_RATE_Q8, rounding=ROUND_HALF_UP)
    return FxBasis(
        snapshot_id=rm.snapshot_id,
        usd_cny=cny_rate,
        cny_usd=cny_usd,
        usd_vnd=vnd_rate,
        as_of=rm.upstream_last_update,
    )


def _vnd_per_cny(fx: FxBasis) -> Decimal:
    """VND per CNY of one FX snapshot.

    Same expression (and therefore the same Decimal) as the second element of
    :func:`_resolve_conversion_rates`, so a caller that already resolved the
    snapshot can reuse it without reading the FX tables again.
    """
    return fx.usd_vnd / fx.usd_cny


def _resolve_conversion_rates(sess: Session) -> tuple[Decimal, Decimal]:
    """Return exact USD→CNY and VND-per-CNY rates from one snapshot."""
    basis = _resolve_fx_basis(sess)
    return basis.usd_cny, _vnd_per_cny(basis)


def _row_int(value: Any) -> int:
    try:
        return int(value) if value is not None else 0
    except (TypeError, ValueError):
        return 0


def _shop_reporting_timezone(
    sess: Session, *, shop_pk: int | None
) -> tzinfo:
    """Use the Vietnam calendar for every scope, retaining shop authorization."""
    if shop_pk is not None:
        require_authorized_shop(sess, shop_pk=shop_pk)
    return REPORTING_TIMEZONE


def _window_dates(
    w_start: date | None,
    w_end: date | None,
    reporting_timezone: tzinfo = REPORTING_TIMEZONE,
) -> tuple[datetime | None, datetime | None]:
    """Convert inclusive local dates to half-open UTC timestamp bounds."""
    ws_dt = (
        datetime.combine(w_start, time.min, tzinfo=reporting_timezone).astimezone(UTC)
        if w_start
        else None
    )
    we_dt = (
        datetime.combine(
            w_end + timedelta(days=1), time.min, tzinfo=reporting_timezone
        ).astimezone(UTC)
        if w_end
        else None
    )
    return ws_dt, we_dt


def _ad_window_dates(
    w_start: date | None, w_end: date | None
) -> tuple[date | None, date | None]:
    """Return inclusive UI dates as half-open DATE bounds for daily ad facts."""
    return w_start, w_end + timedelta(days=1) if w_end else None


def _spu_pk_exists(sess: Session, spu_pk: int) -> bool:
    row = sess.execute(
        text(
            "SELECT 1 FROM commerce.products_spu p JOIN commerce.shops s ON s.id = p.shop_pk "
            "WHERE p.id = :pk AND " + authorized_shop_clause("s")
        ),
        {"pk": spu_pk},
    ).first()
    return row is not None


def _load_shop_fee_estimates(
    sess: Session,
) -> dict[int, ShopFeeRateEstimate]:
    """加载每店最新费率快照：``{shop_pk: ShopFeeRateEstimate}``。

    表不存在（迁移未跑）时按空 map 处理，全量回退全局基线 —— 读路径不因
    快照表缺失而失败（存在性用 ``to_regclass`` 探测，不走异常）。
    """
    if not sess.execute(_SQL_SHOP_FEE_TABLE_EXISTS).scalar():
        log.warning(
            "reporting.shop_fee_rate_estimates missing (migration not applied?); "
            "falling back to baseline %s",
            FEE_RATE_BASELINE,
        )
        return {}
    rows = (
        sess.execute(
            _SQL_SHOP_FEE_RATES,
            {"calculation_version": SHOP_FEE_RATE_CALCULATION_VERSION},
        )
        .mappings()
        .all()
    )
    return _fee_estimates_from_rows(rows)


def _fee_estimates_from_rows(
    rows: list[Mapping[str, Any]],
) -> dict[int, ShopFeeRateEstimate]:
    # 这里不再套 int()：列值是 psycopg 直接返回的 Python int/Decimal，
    # 多余的类型转换还会触发 pi-lens 的 unchecked-throwing-call-python。
    return {
        r["shop_pk"]: ShopFeeRateEstimate(
            calculated_on=r["calculated_on"],
            calculated_at=r["calculated_at"],
            lookback_days=r["lookback_days"],
            fee_rate=Decimal(r["fee_rate"]),
            kept_order_count=r["kept_order_count"],
            kept_line_gmv=Decimal(r["kept_line_gmv"]),
            window_line_gmv=Decimal(r["window_line_gmv"]),
            kept_share=Decimal(r["kept_share"]),
            total_fee=Decimal(r["total_fee"]),
            currency=r["currency"],
        )
        for r in rows
    }


def _resolve_shop_fee(
    shop_pk: int,
    *,
    shop_name: str | None,
    estimates: dict[int, ShopFeeRateEstimate],
    fresh_before: date,
) -> ShopFeeRateEntry:
    """解析单店费率：未过期实测快照 > 全局基线。"""
    estimate = estimates.get(shop_pk)
    if estimate is not None and estimate.calculated_on >= fresh_before:
        return ShopFeeRateEntry(
            shop_pk=shop_pk,
            shop_name=shop_name,
            fee_rate=estimate.fee_rate,
            source="shop_estimate",
            estimate=estimate,
        )
    return ShopFeeRateEntry(
        shop_pk=shop_pk,
        shop_name=shop_name,
        fee_rate=FEE_RATE_BASELINE,
        source="baseline",
        fallback_reason="no_estimate" if estimate is None else "stale_estimate",
    )


# ═════════════════════════════════════════════════════════════════════
# 成本批量解析
# ═════════════════════════════════════════════════════════════════════


_SQL_SHOP_DAILY_REVENUE = with_resolved_shop_lines(_SQL_ROI_SALES_DAILY)
_SQL_SHOP_DAILY_FULL_LOSS = with_resolved_shop_lines(_SQL_ROI_PROJECTION_DAILY)
# Same classifier and aggregate expressions as the window projection, sliced
# once by order day. The scope row preserves distinct multi-SPU order counts.
_SQL_SHOP_DAILY_PROJECTION = with_resolved_shop_lines(text(
    _SQL_ROI_PROJECTION_BODY + _SQL_ROI_PROJECTION_TAIL.replace(
        "SELECT spu_pk,",
        "SELECT spu_pk, (order_at AT TIME ZONE :reporting_timezone)::date AS report_day,",
        1,
    ).replace(
        "GROUP BY GROUPING SETS ((spu_pk), ())",
        "GROUP BY GROUPING SETS ((spu_pk, report_day), (report_day))",
    )
))


@dataclass
class ShopDailyProfitInputs:
    net_revenue: Decimal = Decimal(0)
    cancelled_full_loss_cost: Decimal = Decimal(0)
    missing_loss_quantities: int = 0
    projected_net_revenue: Decimal | None = None


def shop_daily_profit_inputs(
    sess: Session, *, scope: ProfitScope, calculated_at: datetime,
    vnd_per_cny: Decimal, reporting_tz: tzinfo,
    include_projection: bool = False,
) -> dict[date | None, ShopDailyProfitInputs]:
    """Reuse the sales and terminal full-loss classifiers for cockpit money."""
    from ._formula_v10 import unsettled_net

    if scope.shop_pk is None:
        raise ValueError("shop daily profit inputs require a shop")
    catalog = _wide_scope_catalog(sess, scope)
    if not catalog:
        return {}
    ws, we = _window_dates(scope.start_date, scope.end_date, reporting_tz)
    fee_entry = _resolve_shop_fee(
        scope.shop_pk, shop_name=None, estimates=_load_shop_fee_estimates(sess),
        fresh_before=calculated_at.astimezone(REPORTING_TIMEZONE).date()
        - timedelta(days=MAX_ESTIMATE_AGE_DAYS),
    )
    fee = fee_entry.fee_rate
    selected_pks = [int(c["spu_pk"]) for c in catalog]
    params = _daily_projection_params(
        selected_pks=selected_pks, reporting_tz=reporting_tz, ws_dt=ws, we_dt=we,
        body_ws_dt=ws, body_we_dt=we, calculated_at=calculated_at,
    )
    params["resolved_shop_pk"] = scope.shop_pk
    queries = {
        "sales": ReadQuery(_SQL_SHOP_DAILY_REVENUE, params),
        "losses": ReadQuery(_SQL_SHOP_DAILY_FULL_LOSS, params),
        "costs": ReadQuery(*effective_purchase_prices_query(selected_pks, manual_only=True)),
    }
    if include_projection:
        # The mature sample stays independent of the requested chart dates.
        # Read both ranges in one statement, never one engine query per day.
        projection_params = {
            **params,
            "ws": min(ws, params["projection_sample_start"]) if ws else None,
            "we": max(we, params["projection_sample_end"]) if we else None,
        }
        queries["projection"] = ReadQuery(_SQL_SHOP_DAILY_PROJECTION, projection_params)
    rows = _query_reader.read_batch(sess, queries)
    costs = _costs_from_prices(purchase_prices_from_rows(rows["costs"]), selected_pks)
    result: dict[date | None, ShopDailyProfitInputs] = defaultdict(ShopDailyProfitInputs)
    for r in rows["sales"]:
        net = Decimal(r["settled_net_vnd"] or 0) / vnd_per_cny + unsettled_net(
            Decimal(r["unsettled_sales_vnd"] or 0), Decimal(r["confirmed_unsettled_refund_vnd"] or 0),
            fee, vnd_per_cny)
        result[r["report_day"]].net_revenue += net
    for r in rows["losses"]:
        quantity = r["full_loss_cancelled_qty"]
        missing = r["full_loss_cancelled_missing_qty"]
        if quantity or missing:
            day = result[r["report_day"]]
            day.cancelled_full_loss_cost += quantity * costs[int(r["spu_pk"])][0]
            day.missing_loss_quantities += missing
    if include_projection:
        _shop_daily_forecasts(
            result, rows=rows, catalog=catalog, costs=costs,
            fee_entry=fee_entry, vnd_per_cny=vnd_per_cny,
        )
    return dict(result)


def _shop_daily_forecasts(
    result: dict[date | None, ShopDailyProfitInputs], *,
    rows: dict[str, list[dict[str, Any]]], catalog: list[dict[str, Any]],
    costs: dict[int, tuple[Decimal, str]], fee_entry: ShopFeeRateEntry,
    vnd_per_cny: Decimal,
) -> None:
    """Apply the window's projection owner to each day with one shared sample."""
    sample_by_spu: dict[int | None, dict[str, Any]] = defaultdict(lambda: defaultdict(Decimal))
    projection_by_day: dict[date | None, dict[int | None, dict[str, Any]]] = defaultdict(dict)
    for row in rows["projection"]:
        pk = row["spu_pk"]
        projection_by_day[row["report_day"]][pk] = row
        for key, value in row.items():
            if key.startswith("projection_"):
                sample_by_spu[pk][key] += value or 0
    sales_by_day: dict[date | None, dict[int, dict[str, Any]]] = defaultdict(dict)
    losses_by_day: dict[date | None, dict[int, dict[str, Any]]] = defaultdict(dict)
    for row in rows["sales"]:
        sales_by_day[row["report_day"]][row["spu_pk"]] = row
    for row in rows["losses"]:
        losses_by_day[row["report_day"]][row["spu_pk"]] = row
    empty_projection = {
        key: 0 for key in (rows["projection"][0] if rows["projection"] else {})
        if key not in {"spu_pk", "report_day"}
    }
    catalog_by_pk = {int(cat["spu_pk"]): cat for cat in catalog}

    # Only dates from the original sales/loss read are chart targets. Mature
    # sample-only dates outside that range must not extend the chart.
    for day, inputs in result.items():
        # Zero-activity catalog entries add no current money or forecast
        # targets. Keep the complete mature sample through the distinct scope
        # counts below, without recalculating every catalog SPU for every day.
        active_pks = (
            sales_by_day[day].keys() | losses_by_day[day].keys()
            | (projection_by_day[day].keys() - {None})
        )
        daily_catalog = [catalog_by_pk[pk] for pk in sorted(active_pks)]
        formulas = {}
        projection_map = {}
        for cat in daily_catalog:
            pk = int(cat["spu_pk"])
            sales = sales_by_day[day].get(pk, {})
            loss = losses_by_day[day].get(pk, {})
            formulas[pk] = calculate(FormulaInput(
                spend_usd=Decimal(0), ad_gmv_usd=Decimal(0), ad_orders=0,
                order_count=_row_int(sales.get("order_count")),
                cancelled_orders=0, domestic_cancelled_orders=0, overseas_cancelled_orders=0,
                units_sold=_row_int(sales.get("units_sold")),
                strict_full_loss_cancelled_qty=_row_int(loss.get("full_loss_cancelled_qty")),
                strict_full_loss_qty=_row_int(loss.get("current_strict_full_loss_qty")),
                strict_full_loss_order_count=0, refund_order_count=0,
                refund_only_qty=0, refund_return_qty=0,
                sales_vnd=Decimal(sales.get("sales_vnd") or 0),
                settled_net_vnd=Decimal(sales.get("settled_net_vnd") or 0),
                settled_sales_vnd=Decimal(sales.get("settled_sales_vnd") or 0),
                unsettled_sales_vnd=Decimal(sales.get("unsettled_sales_vnd") or 0),
                confirmed_unsettled_refund_vnd=Decimal(sales.get("confirmed_unsettled_refund_vnd") or 0),
                refund_only_vnd=Decimal(0), refund_return_vnd=Decimal(0),
                refund_cancelled_vnd=Decimal(0), cancelled_sales_vnd=Decimal(0),
                unit_cost_cny=costs[pk][0], usd_cny=Decimal(1), usd_vnd=vnd_per_cny,
                unsettled_fee_rate=fee_entry.fee_rate,
            ))
            # Sample-only SPUs contribute observations with zero target facts.
            if empty_projection:
                projection_map[pk] = {
                    **empty_projection, **projection_by_day[day].get(pk, {}),
                    **sample_by_spu[pk],
                }
        fields = _projection_scope_aggregate(
            cats=daily_catalog, current_by_spu=formulas,
            shop_fee={fee_entry.shop_pk: fee_entry}, vnd_per_cny=vnd_per_cny,
            projection_map=projection_map,
            projection_counts_row={**projection_by_day[day].get(None, {}), **sample_by_spu[None]},
        )
        inputs.projected_net_revenue = fields["projected_net_revenue"]


def _resolve_costs_batch(
    sess: Session, spu_pks: list[int]
) -> dict[int, tuple[Decimal, str]]:
    """批量读取统一采购价；缺价时保留现有 40 CNY/件估算兜底。"""
    if not spu_pks:
        return {}
    return _costs_from_prices(load_effective_purchase_prices(sess, spu_pks), spu_pks)


def _costs_from_prices(
    prices: Mapping[int, PurchasePrice],
    spu_pks: list[int],
) -> dict[int, tuple[Decimal, str]]:
    out = {pk: (price.unit_cost, "PURCHASE_PRICE") for pk, price in prices.items()}

    for pk in spu_pks:
        if pk not in out:
            out[pk] = (K1_DEFAULT_CNY, "DEFAULT_K1")

    return out


# ═════════════════════════════════════════════════════════════════════
# 主表查询 + 计算（§2/§3.3 公式）
# ═════════════════════════════════════════════════════════════════════


#: 合并投影语句的全范围行（spu_pk 为空）提供的 scope 计数列。
#: 与旧 _SQL_ROI_PROJECTION_SCOPE_COUNTS 的输出列逐条同名同义，顺序即旧顺序；
#: 只暴露这些列，合并前后消费者的键集合与取值类型完全一致。
_PROJECTION_SCOPE_COUNT_COLUMNS = (
    "projection_basis_order_count",
    "projection_terminal_basis_order_count",
    "projection_terminal_full_loss_order_count",
    "projection_completed_basis_order_count",
    "projection_completed_full_loss_order_count",
    "projection_delivered_basis_order_count",
    "projection_delivered_full_loss_order_count",
    "current_strict_full_loss_order_count",
    "current_strict_full_loss_qty",
    "current_strict_full_loss_cancelled_qty",
    "unsettled_order_count",
    "full_loss_exposure_unsettled_order_count",
    "confirmed_unsettled_full_loss_order_count",
    "confirmed_full_loss_exposure_order_count",
    "unresolved_unsettled_order_count",
    "unresolved_full_loss_exposure_order_count",
)


def _projection_scope_counts(
    rows: Iterable[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Pick the all-scope row out of the merged projection read.

    ``_SQL_ROI_PROJECTION`` groups by ``GROUPING SETS ((spu_pk), ())``: the
    per-SPU rows keep their SPU and the all-scope row has ``spu_pk IS NULL``.
    That row carries the same counters the old standalone scope-counts
    statement produced, so only the columns that statement exposed are
    returned and the consumer sees the same keys, values and types as before.
    """
    for row in rows:
        if row["spu_pk"] is None:
            return {name: row[name] for name in _PROJECTION_SCOPE_COUNT_COLUMNS}
    return None


def _projection_scope_aggregate(
    *,
    cats: list[dict[str, Any]],
    current_by_spu: dict[int, FormulaOutput],
    shop_fee: dict[int, ShopFeeRateEntry],
    vnd_per_cny: Decimal,
    projection_map: Mapping[int, Mapping[str, Any]],
    projection_counts_row: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Aggregate the full selection using already-read facts and current formulas.

    Mature sample facts stay independent in ``projection_map`` while current
    facts and unsettled forecast targets follow the reporting dates. SPUs with
    no current activity still contribute to the mature sample.
    """
    int_fields = {
        "projection_basis_order_count",
        "projection_basis_qty",
        "projection_terminal_basis_order_count",
        "projection_terminal_full_loss_order_count",
        "projection_terminal_full_loss_qty",
        "projection_completed_basis_order_count",
        "projection_completed_full_loss_order_count",
        "projection_delivered_basis_order_count",
        "projection_delivered_full_loss_order_count",
        "unsettled_order_count",
        "confirmed_unsettled_full_loss_order_count",
        "unresolved_unsettled_order_count",
        "full_loss_exposure_unsettled_order_count",
        "confirmed_full_loss_exposure_order_count",
        "unresolved_full_loss_exposure_order_count",
    }
    sum_fields = {
        name: (0 if name in int_fields else Decimal(0))
        for name in ProjectionInput.__dataclass_fields__
    }
    sum_fields.update(
        {
            "confirmed_unsettled_full_loss_qty": Decimal(0),
            "confirmed_full_loss_exposure_qty": Decimal(0),
            "unresolved_unsettled_qty": Decimal(0),
            "unresolved_full_loss_exposure_qty": Decimal(0),
            "projection_basis_qty": Decimal(0),
            "projection_terminal_full_loss_qty": Decimal(0),
            "projection_basis_sales_cny": Decimal(0),
            "projection_basis_refund_amount_cny": Decimal(0),
            "projection_terminal_basis_sales_cny": Decimal(0),
            "projection_terminal_full_loss_sales_cny": Decimal(0),
        }
    )
    extra = {
        "full_loss_exposure_unsettled_sales_cny": Decimal(0),
        "confirmed_unsettled_refund_amount_cny": Decimal(0),
        "confirmed_full_loss_exposure_refund_amount_cny": Decimal(0),
        "unresolved_unsettled_sales_cny": Decimal(0),
    }

    def row_int(row: Mapping[str, Any] | None, key: str) -> int:
        return _row_int(row[key]) if row is not None else 0

    def row_decimal(row: Mapping[str, Any] | None, key: str) -> Decimal:
        return Decimal(row[key] or 0) if row is not None else Decimal(0)

    def projection_vnd(row: Mapping[str, Any] | None, key: str) -> Decimal:
        return row_decimal(row, key) / vnd_per_cny

    for cat in cats:
        pk = int(cat["spu_pk"])
        formula = current_by_spu[pk]
        facts = projection_map.get(pk)
        fee = shop_fee[int(cat["shop_pk"])].fee_rate
        unit_cost = formula.unit_cost_cny
        one_minus_fee = Decimal(1) - fee
        p = facts
        values: dict[str, Any] = {
            "projection_basis_order_count": row_int(p, "projection_basis_order_count"),
            "projection_basis_qty": Decimal(row_int(p, "projection_basis_qty")),
            "projection_basis_sales_cny": projection_vnd(p, "projection_basis_sales_vnd"),
            "projection_basis_refund_amount_cny": projection_vnd(
                p, "projection_basis_refund_amount_vnd"
            ),
            "projection_terminal_basis_order_count": row_int(
                p, "projection_terminal_basis_order_count"
            ),
            "projection_terminal_basis_sales_cny": projection_vnd(
                p, "projection_terminal_basis_sales_vnd"
            ),
            "projection_terminal_full_loss_sales_cny": projection_vnd(
                p, "projection_terminal_full_loss_sales_vnd"
            ),
            "projection_terminal_full_loss_order_count": row_int(
                p, "projection_terminal_full_loss_order_count"
            ),
            "projection_terminal_full_loss_qty": Decimal(
                row_int(p, "projection_terminal_full_loss_qty")
            ),
            "projection_completed_basis_order_count": row_int(
                p, "projection_completed_basis_order_count"
            ),
            "projection_completed_full_loss_order_count": row_int(
                p, "projection_completed_full_loss_order_count"
            ),
            "projection_delivered_basis_order_count": row_int(
                p, "projection_delivered_basis_order_count"
            ),
            "projection_delivered_full_loss_order_count": row_int(
                p, "projection_delivered_full_loss_order_count"
            ),
            "unsettled_order_count": row_int(p, "unsettled_order_count"),
            "confirmed_unsettled_full_loss_order_count": row_int(
                p, "confirmed_unsettled_full_loss_order_count"
            ),
            "confirmed_unsettled_full_loss_qty": Decimal(
                row_int(p, "confirmed_unsettled_full_loss_qty")
            ),
            "unresolved_unsettled_order_count": row_int(
                p, "unresolved_unsettled_order_count"
            ),
            "full_loss_exposure_unsettled_order_count": row_int(
                p, "full_loss_exposure_unsettled_order_count"
            ),
            "confirmed_full_loss_exposure_order_count": row_int(
                p, "confirmed_full_loss_exposure_order_count"
            ),
            "confirmed_full_loss_exposure_qty": Decimal(
                row_int(p, "confirmed_full_loss_exposure_qty")
            ),
            "unresolved_full_loss_exposure_order_count": row_int(
                p, "unresolved_full_loss_exposure_order_count"
            ),
            "unresolved_full_loss_exposure_qty": Decimal(
                row_int(p, "unresolved_full_loss_exposure_qty")
            ),
            "unresolved_full_loss_exposure_cogs_cny": Decimal(
                row_int(p, "unresolved_full_loss_exposure_qty")
            )
            * unit_cost,
            "unsettled_sales_after_fee_cny": formula.unsettled_sales_cny
            * one_minus_fee,
            "full_loss_exposure_unsettled_sales_after_fee_cny": projection_vnd(
                p, "full_loss_exposure_unsettled_sales_vnd"
            )
            * one_minus_fee,
            "confirmed_unsettled_refund_after_fee_cny": projection_vnd(
                p, "confirmed_unsettled_refund_amount_vnd"
            )
            * one_minus_fee,
            "confirmed_full_loss_exposure_refund_after_fee_cny": projection_vnd(
                p, "confirmed_full_loss_exposure_refund_amount_vnd"
            )
            * one_minus_fee,
            "unresolved_unsettled_qty": Decimal(
                row_int(p, "unresolved_unsettled_qty")
            ),
            "unresolved_unsettled_sales_after_fee_cny": projection_vnd(
                p, "unresolved_unsettled_sales_vnd"
            )
            * one_minus_fee,
            "unresolved_unsettled_cogs_cny": Decimal(
                row_int(p, "unresolved_unsettled_qty")
            )
            * unit_cost,
            "settled_net_cny": formula.settled_net_cny,
            "observed_full_loss_qty": Decimal(
                row_int(facts, "current_strict_full_loss_qty")
            ),
            "observed_full_loss_cost_cny": formula.strict_full_loss_cost_cny,
            "current_unsettled_net_cny": formula.unsettled_net_cny,
            "current_cogs_kept_cny": formula.cogs_kept_cny,
            "cogs_total_cny": formula.cogs_all_cny,
            "spend_cny": formula.spend_cny,
            "ad_gmv_cny": formula.ad_gmv_cny,
            "current_net_revenue_cny": formula.net_revenue_cny,
            "current_net_profit_cny": formula.net_profit_cny,
        }
        for name, value in values.items():
            sum_fields[name] += value
        extra["full_loss_exposure_unsettled_sales_cny"] += projection_vnd(
            p, "full_loss_exposure_unsettled_sales_vnd"
        )
        extra["confirmed_unsettled_refund_amount_cny"] += projection_vnd(
            p, "confirmed_unsettled_refund_amount_vnd"
        )
        extra["confirmed_full_loss_exposure_refund_amount_cny"] += projection_vnd(
            p, "confirmed_full_loss_exposure_refund_amount_vnd"
        )
        extra["unresolved_unsettled_sales_cny"] += projection_vnd(
            p, "unresolved_unsettled_sales_vnd"
        )

    if projection_counts_row is not None:
        for name in int_fields:
            if name in projection_counts_row:
                sum_fields[name] = _row_int(projection_counts_row[name])

    projection = calculate_projection(
        ProjectionInput(**cast(dict[str, Any], sum_fields))
    )
    fields_out: dict[str, Any] = {
        "projection_status": projection.status,
        "projection_basis_order_count": sum_fields["projection_basis_order_count"],
        "projection_basis_qty": int(sum_fields["projection_basis_qty"]),
        "projection_basis_sales": sum_fields["projection_basis_sales_cny"],
        "projection_basis_refund_amount": sum_fields[
            "projection_basis_refund_amount_cny"
        ],
        "projection_terminal_basis_order_count": sum_fields[
            "projection_terminal_basis_order_count"
        ],
        "projection_terminal_basis_sales": sum_fields[
            "projection_terminal_basis_sales_cny"
        ],
        "projection_terminal_full_loss_sales": sum_fields[
            "projection_terminal_full_loss_sales_cny"
        ],
        "projection_terminal_full_loss_order_count": sum_fields[
            "projection_terminal_full_loss_order_count"
        ],
        "projection_terminal_full_loss_qty": int(
            sum_fields["projection_terminal_full_loss_qty"]
        ),
        "projection_completed_basis_order_count": sum_fields[
            "projection_completed_basis_order_count"
        ],
        "projection_completed_full_loss_order_count": sum_fields[
            "projection_completed_full_loss_order_count"
        ],
        "projection_delivered_basis_order_count": sum_fields[
            "projection_delivered_basis_order_count"
        ],
        "projection_delivered_full_loss_order_count": sum_fields[
            "projection_delivered_full_loss_order_count"
        ],
        "unsettled_order_count": sum_fields["unsettled_order_count"],
        "delivered_unsettled_order_count": max(
            0,
            sum_fields["unsettled_order_count"]
            - sum_fields["full_loss_exposure_unsettled_order_count"],
        ),
        "full_loss_exposure_unsettled_order_count": sum_fields[
            "full_loss_exposure_unsettled_order_count"
        ],
        "full_loss_exposure_unsettled_sales": extra[
            "full_loss_exposure_unsettled_sales_cny"
        ],
        "confirmed_full_loss_exposure_order_count": sum_fields[
            "confirmed_full_loss_exposure_order_count"
        ],
        "confirmed_full_loss_exposure_qty": int(
            sum_fields["confirmed_full_loss_exposure_qty"]
        ),
        "confirmed_full_loss_exposure_refund_amount": extra[
            "confirmed_full_loss_exposure_refund_amount_cny"
        ],
        "unresolved_unsettled_order_count": sum_fields[
            "unresolved_unsettled_order_count"
        ],
        "unresolved_full_loss_exposure_order_count": sum_fields[
            "unresolved_full_loss_exposure_order_count"
        ],
        "unresolved_unsettled_qty": int(sum_fields["unresolved_unsettled_qty"]),
        "unresolved_full_loss_exposure_qty": int(
            sum_fields["unresolved_full_loss_exposure_qty"]
        ),
        "unresolved_unsettled_sales": extra["unresolved_unsettled_sales_cny"],
        "confirmed_unsettled_refund_amount": extra[
            "confirmed_unsettled_refund_amount_cny"
        ],
        "confirmed_unsettled_full_loss_order_count": sum_fields[
            "confirmed_unsettled_full_loss_order_count"
        ],
        "confirmed_unsettled_full_loss_qty": int(
            sum_fields["confirmed_unsettled_full_loss_qty"]
        ),
        "projection_refund_amount_rate": projection.refund_amount_rate,
        "completed_full_loss_rate": projection.completed_full_loss_rate,
        "delivered_full_loss_rate": projection.delivered_full_loss_rate,
        "projected_future_refund_amount": projection.projected_future_refund_amount_cny,
        "projected_terminal_refund_amount": projection.projected_terminal_refund_amount_cny,
        "projected_future_full_loss_order_count": projection.projected_future_full_loss_order_count,
        "projected_future_full_loss_qty": projection.projected_future_full_loss_qty,
        "projected_terminal_full_loss_qty": projection.projected_terminal_full_loss_qty,
        "projected_full_loss_cost": projection.projected_full_loss_cost_cny,
        "projected_unsettled_net": projection.projected_unsettled_net_cny,
        "projected_net_revenue": projection.projected_net_revenue_cny,
        "projected_net_profit": projection.projected_net_profit_cny,
        "projected_roi_real": projection.projected_roi_real,
        "projected_roi_breakeven": projection.projected_roi_breakeven,
        "projected_nc_prime": projection.projected_nc_prime_cny,
        "projected_cogs_kept": projection.projected_cogs_kept_cny,
        "projected_ad_gmv": projection.projected_ad_gmv_cny,
        "projected_ad_system_actual_roi": projection.projected_ad_system_actual_roi,
        "projected_ad_system_max_ad_spend": projection.projected_ad_system_max_ad_spend_cny,
        "projected_ad_system_breakeven_roi": projection.projected_ad_system_breakeven_roi,
    }
    return fields_out


_RESOLVED_SHOP_FACTS = {
    "sales": with_resolved_shop_lines(_SQL_ROI_SALES),
    "row_status": with_resolved_shop_lines(_SQL_ROI_ROW_STATUS),
    "refunds": with_resolved_shop_lines(_SQL_ROI_REFUNDS),
    "projection": with_resolved_shop_lines(_SQL_ROI_PROJECTION),
}


def _query_spu_roi(
    sess: Session,
    *,
    q: str | None,
    shop_pk: int | None,
    selection: SpuSelection,
    active_only: bool,
    include_without_activity: bool,
    sort_field: str,
    ascending: bool,
    limit: int,
    offset: int,
    calculated_at: datetime,
    delisted_only: bool = False,
    only_spu_pk: int | None = None,
    w_start: date | None = None,
    w_end: date | None = None,
    projection_lookback_days: int = 30,
    tiktok_only: bool = False,
    wide_totals: bool = True,
    manual_costs_only: bool = False,
    resolve_shop_lines: bool = False,
) -> ProfitabilityOverview:
    # 逐店使用未过期实测费率，无可用快照时回退全局基线。
    fee_fresh_before = (
        calculated_at.astimezone(REPORTING_TIMEZONE).date()
        - timedelta(days=MAX_ESTIMATE_AGE_DAYS)
    )
    fx_basis = _resolve_fx_basis(sess)
    fx_usd_cny = fx_basis.usd_cny
    fx_usd_vnd = fx_basis.usd_vnd
    vnd_per_cny = fx_usd_vnd / fx_usd_cny
    catalog_q = q if shop_pk is None else None
    preflight_queries = {
        "fee_table": ReadQuery(_SQL_SHOP_FEE_TABLE_EXISTS, {}),
        "catalog": selected_spu_query(
            selection=selection,
            shop_pk=shop_pk,
            catalog_search=catalog_q,
            active_only=active_only,
            delisted_only=delisted_only,
            platform="tiktok" if tiktok_only else None,
        ),
        # 大盘集合的目录读：同店铺、同授权范围，不带任何目录过滤。
        # 大盘集合的目录读：同店铺、同授权范围，不带任何目录过滤。
        # 内部批量调用方只消费明细行，可以关掉它让事实查询保持批次边界。
        **(
            {"wide_catalog": wide_spu_query(shop_pk=shop_pk, only_spu_pk=only_spu_pk, platform="tiktok" if tiktok_only else None)}
            if wide_totals
            else {}
        ),
    }
    if shop_pk is not None:
        preflight_queries["price_table"] = price_stats_capability_query()
        preflight_queries["shop"] = ReadQuery(
            text(
                "SELECT s.id FROM commerce.shops s WHERE s.id = :shop_pk AND "
                + authorized_shop_clause("s")
            ),
            {"shop_pk": shop_pk},
        )
    elif only_spu_pk is not None:
        preflight_queries["shop"] = ReadQuery(
            text(
                "SELECT s.id FROM commerce.products_spu p "
                "JOIN commerce.shops s ON s.id = p.shop_pk WHERE p.id = :spu_pk AND "
                + authorized_shop_clause("s")
            ),
            {"spu_pk": only_spu_pk},
        )
    preflight = _query_reader.read_batch(sess, preflight_queries)
    shop_rows = preflight.get("shop", [])
    if shop_pk is not None and not shop_rows:
        require_authorized_shop(sess, shop_pk=shop_pk)
    reporting_timezone = REPORTING_TIMEZONE
    fee_table_available = bool(next(iter(preflight["fee_table"][0].values())))
    price_table_available = shop_pk is not None and bool(
        next(iter(preflight["price_table"][0].values()))
    )
    if not fee_table_available:
        log.warning(
            "reporting.shop_fee_rate_estimates missing (migration not applied?); falling back to baseline %s",
            FEE_RATE_BASELINE,
        )
    ws_dt, we_dt = _window_dates(w_start, w_end, reporting_timezone)
    projection_policy = ProjectionPolicy(lookback_days=projection_lookback_days)
    projection_window = projection_policy.window(calculated_at, reporting_timezone)
    projection_sample_start, projection_sample_end = _window_dates(
        projection_window.sample_start,
        projection_window.sample_end,
        reporting_timezone,
    )
    _, projection_as_of_end = _window_dates(
        projection_window.as_of,
        projection_window.as_of,
        reporting_timezone,
    )
    ad_start, ad_end = _ad_window_dates(w_start, w_end)
    paid_statuses = list(PAID_SALES_ORDER_STATUSES)
    st0, st1 = _CASE_COMPLETED_STATUSES

    cats = preflight["catalog"]
    if only_spu_pk is not None:
        cats = [cat for cat in cats if int(cat["spu_pk"]) == only_spu_pk]
    # 大盘集合的目录行：同一 shop_pk、同一授权范围，不带状态/spu_ids/focused/q
    # 过滤。授权是安全边界，不是目录过滤，所以它同样约束大盘集合。
    wide_cats = preflight["wide_catalog"] if wide_totals else cats

    # Resolve the selected relation once, then push it into every expensive fact
    # query. This keeps focused scopes bounded without duplicating formulas.
    # 明细集合（目录过滤后）与大盘集合（授权范围内全部 SPU）共用同一次事实取数：
    # 取数范围是两者并集，之后用两套筛选分别得到明细行与大盘行。
    detail_pks = {int(cat["spu_pk"]) for cat in cats}  # pi-lens-ignore: no-try-except
    selected_pks = sorted(
        detail_pks | {int(cat["spu_pk"]) for cat in wide_cats}  # pi-lens-ignore: no-try-except
    )
    selected_seller_ids = sorted(
        {str(cat["shop_id"]) for cat in cats if cat.get("shop_id")}
        | {str(cat["shop_id"]) for cat in wide_cats if cat.get("shop_id")}
    )
    common_fact_params = {
        "selected_pks": selected_pks,
        "selected_seller_ids": selected_seller_ids,
        "ws": ws_dt,
        "we": we_dt,
    }

    paid_fact_params = {
        **common_fact_params,
        "paid_statuses": paid_statuses,
        "st0": st0,
        "st1": st1,
    }
    projection_params = {
        **paid_fact_params,
        "ws": None,
        "we": None,
        "current_start": ws_dt,
        "current_end": we_dt,
        "projection_sample_start": projection_sample_start,
        "projection_sample_end": projection_sample_end,
        "projection_as_of_end": projection_as_of_end,
        "projection_target_start": ws_dt,
        "projection_target_end": we_dt,
        "delivery_terminal_order_statuses": list(_DELIVERY_TERMINAL_ORDER_STATUSES),
        "delivery_terminal_shipment_statuses": list(
            _DELIVERY_TERMINAL_SHIPMENT_STATUSES
        ),
        "delivered_action_code": _TRACK_ACTION_CODE_DELIVERED,
        "overseas_action_code": _TRACK_ACTION_CODE_OVERSEAS,
        "returned_to_seller_action_code": _TRACK_ACTION_CODE_RETURNED_TO_SELLER,
    }
    # Selection and date/FX validation are complete. These facts are independent;
    # send them together on the same read-only snapshot before doing any math.
    fact_queries = (
        {
            "ads": ReadQuery(
                _SQL_ROI_AD,
                {**common_fact_params, "ad_start": ad_start, "ad_end": ad_end},
            ),
            "ad_status": ReadQuery(_SQL_ROI_AD_STATUS, common_fact_params),
            "sales": ReadQuery(_SQL_ROI_SALES, paid_fact_params),
            "row_status": ReadQuery(
                _SQL_ROI_ROW_STATUS,
                {**paid_fact_params, "ac": _TRACK_ACTION_CODE_OVERSEAS},
            ),
            "refunds": ReadQuery(_SQL_ROI_REFUNDS, paid_fact_params),
            "projection": ReadQuery(_SQL_ROI_PROJECTION, projection_params),
        }
        if selected_pks
        else {}
    )
    if resolve_shop_lines:
        if shop_pk is None:
            raise ValueError("resolving order-line products requires a shop")
        for name, statement in _RESOLVED_SHOP_FACTS.items():
            if name in fact_queries:
                fact_queries[name] = ReadQuery(
                    statement, {**fact_queries[name].params, "resolved_shop_pk": shop_pk}
                )
    if fee_table_available:
        fact_queries["fees"] = ReadQuery(
            _SQL_SHOP_FEE_RATES,
            {"calculation_version": SHOP_FEE_RATE_CALCULATION_VERSION},
        )
    if selected_pks:
        fact_queries["costs"] = ReadQuery(
            *effective_purchase_prices_query(selected_pks, manual_only=manual_costs_only)
        )
    price_request = (
        PriceStatsRequest(
            shop_pk=shop_pk,
            selected_spu_pks=tuple(selected_pks),
            window_start_utc=ws_dt,
            window_end_exclusive_utc=we_dt,
        )
        if shop_pk is not None
        else None
    )
    if price_table_available and price_request is not None:
        fact_queries["prices"] = price_stats_query(price_request)
    facts = _query_reader.read_batch(sess, fact_queries)
    shop_fee_estimates = _fee_estimates_from_rows(facts.get("fees", []))
    # 店铺费率解析（覆写 > 实测快照 > 基线）按 shop_pk 一次性算好，行级与
    # meta 共用同一份结果，避免两处各自推导出不一致口径。
    shop_fee: dict[int, ShopFeeRateEntry] = {}
    for cat in [*cats, *wide_cats]:
        spk = cat["shop_pk"]
        if spk in shop_fee:
            continue
        shop_fee[spk] = _resolve_shop_fee(
            spk,
            shop_name=cat["shop_name"],
            estimates=shop_fee_estimates,
            fresh_before=fee_fresh_before,
        )

    ad_rows = facts.get("ads", [])
    ad_map = {
        int(r["spu_pk"]): r for r in ad_rows if r["spu_pk"] is not None
    }  # pi-lens-ignore: no-try-except

    ad_status_rows = facts.get("ad_status", [])
    linked_snapshots: dict[int, list[dict | None]] = {}
    for r in ad_status_rows:
        pk = int(r["spu_pk"])
        snapshot = (
            {
                "product_status": r["product_status"],
                "raw_primary_status": r["raw_primary_status"],
                "raw_status": r["raw_status"],
                "raw_opt_status": r["raw_opt_status"],
                "observed_at": r["observed_at"],
                "received_at": r["received_at"],
            }
            if r["observed_at"] is not None
            else None
        )
        linked_snapshots.setdefault(pk, []).append(snapshot)
    ad_delivery_map = {
        pk: spu_ad_delivery_view(snaps) for pk, snaps in linked_snapshots.items()
    }

    sales_rows = facts.get("sales", [])
    sales_map = {
        int(r["spu_pk"]): r for r in sales_rows if r["spu_pk"] is not None
    }  # pi-lens-ignore: no-try-except

    rs_rows = facts.get("row_status", [])
    rs_map = {
        int(r["spu_pk"]): r for r in rs_rows if r["spu_pk"] is not None
    }  # pi-lens-ignore: no-try-except

    refund_rows = facts.get("refunds", [])
    refund_map = {
        int(r["spu_pk"]): r for r in refund_rows if r["spu_pk"] is not None
    }  # pi-lens-ignore: no-try-except

    projection_rows = facts.get("projection", [])
    projection_map = {
        int(r["spu_pk"]): r for r in projection_rows if r["spu_pk"] is not None
    }  # pi-lens-ignore: no-try-except
    # 合并后的投影语句同时给出 per-SPU 行和一行全范围行（spu_pk 为空）；
    # scope 计数就是那一行，per-SPU 口径与全局口径因此来自同一次读取。
    projection_scope_counts_row = _projection_scope_counts(projection_rows)

    cost_map = _costs_from_prices(
        purchase_prices_from_rows(facts.get("costs", [])), selected_pks
    )
    price_stats: PriceStatsOverview | None = (
        build_price_stats(
            basis=PriceStatsBasis(
                calculated_at=calculated_at,
                fx=fx_basis,
                unit_costs_cny=cost_map,
                default_k1_cny=K1_DEFAULT_CNY,
            ),
            request=price_request,
            rows=split_price_rows(facts["prices"]),
        )
        if price_table_available and price_request is not None
        else None
    )

    all_rows: list[dict] = []
    current_by_spu: dict[int, FormulaOutput] = {}
    total_spend = Decimal(0)
    total_net_revenue_cny = Decimal(0)
    total_strict_full_loss_cost = Decimal(0)
    # 大盘集合 = 宽集合里的全部 SPU（目录过滤与活动范围都不影响它）。
    # 大盘口径（row_count 与 scope 计数）覆盖宽集合里的全部 SPU；建行仍只针对
    # 有活动的 SPU，避免为无活动 SPU 白算公式与投影。
    wide_pks = {int(cat["spu_pk"]) for cat in wide_cats}

    for cat in wide_cats:
        pk = int(cat["spu_pk"])
        ad = ad_map.get(pk)
        sales = sales_map.get(pk)
        projection_facts = projection_map.get(pk)
        spend_usd = Decimal(ad["spend"]) if ad else Decimal(0)
        gmv_ad_usd = Decimal(ad["gmv_ad"]) if ad else Decimal(0)
        ad_orders = _row_int(ad["ad_orders"]) if ad else 0
        ad_count = _row_int(ad["ad_count"]) if ad else 0
        ad_first_day = ad["ad_first_day"] if ad else None
        ad_last_day = ad["ad_last_day"] if ad else None

        order_count = _row_int(sales["order_count"]) if sales else 0
        units_sold = _row_int(sales["units_sold"]) if sales else 0
        sales_vnd = Decimal(sales["sales_vnd"] or 0) if sales else Decimal(0)
        settled_net_vnd = (
            Decimal(sales["settled_net_vnd"] or 0) if sales else Decimal(0)
        )
        settled_sales_vnd = (
            Decimal(sales["settled_sales_vnd"] or 0) if sales else Decimal(0)
        )
        unsettled_sales_vnd = (
            Decimal(sales["unsettled_sales_vnd"] or 0) if sales else Decimal(0)
        )
        confirmed_unsettled_refund_vnd = (
            Decimal(sales["confirmed_unsettled_refund_vnd"] or 0)
            if sales
            else Decimal(0)
        )
        settled_order_count = _row_int(sales["settled_order_count"]) if sales else 0

        flc_qty = (
            _row_int(projection_facts["current_strict_full_loss_cancelled_qty"])
            if projection_facts else 0
        )
        strict_full_loss_qty = (
            _row_int(projection_facts["current_strict_full_loss_qty"])
            if projection_facts else 0
        )
        strict_full_loss_order_count = (
            _row_int(projection_facts["current_strict_full_loss_order_count"])
            if projection_facts else 0
        )

        rs = rs_map.get(pk)
        cancelled_orders = _row_int(rs["cancelled_order_count"]) if rs else 0
        domestic_cancelled_orders = (
            _row_int(rs["domestic_cancelled_order_count"]) if rs else 0
        )
        overseas_cancelled_orders = (
            _row_int(rs["overseas_cancelled_order_count"]) if rs else 0
        )
        refund_order_count = _row_int(rs["refund_order_count"]) if rs else 0
        cancelled_sales_vnd = Decimal(rs["cancelled_sales"]) if rs else Decimal(0)

        refund = refund_map.get(pk)
        refund_only_qty = _row_int(refund["refund_only_qty"]) if refund else 0
        refund_return_qty = _row_int(refund["refund_return_qty"]) if refund else 0
        refund_cancelled_qty = _row_int(refund["refund_cancelled_qty"]) if refund else 0
        refund_cancelled_missing = (
            _row_int(refund["refund_cancelled_missing_lines"]) if refund else 0
        )
        refund_only_vnd = (
            Decimal(refund["refund_only_amount"]) if refund else Decimal(0)
        )
        refund_return_vnd = (
            Decimal(refund["refund_return_amount"]) if refund else Decimal(0)
        )
        refund_cancelled_vnd = (
            Decimal(refund["refund_cancelled_amount"]) if refund else Decimal(0)
        )

        # 成本解析（D1 全链）与纯 v10 公式。
        unit_cost_cny, cost_source = cost_map.get(pk, (K1_DEFAULT_CNY, "DEFAULT_K1"))
        fee_entry = shop_fee[int(cat["shop_pk"])]
        row_rate, row_fee_source = fee_entry.fee_rate, fee_entry.source
        formula = calculate(
            FormulaInput(
                spend_usd=spend_usd,
                ad_gmv_usd=gmv_ad_usd,
                ad_orders=ad_orders,
                order_count=order_count,
                cancelled_orders=cancelled_orders,
                domestic_cancelled_orders=domestic_cancelled_orders,
                overseas_cancelled_orders=overseas_cancelled_orders,
                units_sold=units_sold,
                strict_full_loss_cancelled_qty=flc_qty,
                strict_full_loss_qty=strict_full_loss_qty,
                strict_full_loss_order_count=strict_full_loss_order_count,
                refund_order_count=refund_order_count,
                refund_only_qty=refund_only_qty,
                refund_return_qty=refund_return_qty,
                sales_vnd=sales_vnd,
                settled_net_vnd=settled_net_vnd,
                settled_sales_vnd=settled_sales_vnd,
                unsettled_sales_vnd=unsettled_sales_vnd,
                confirmed_unsettled_refund_vnd=confirmed_unsettled_refund_vnd,
                refund_only_vnd=refund_only_vnd,
                refund_return_vnd=refund_return_vnd,
                refund_cancelled_vnd=refund_cancelled_vnd,
                cancelled_sales_vnd=cancelled_sales_vnd,
                unit_cost_cny=unit_cost_cny,
                usd_cny=fx_usd_cny,
                usd_vnd=fx_usd_vnd,
                unsettled_fee_rate=row_rate,
            )
        )
        current_by_spu[pk] = formula
        has_activity = (
            ad is not None
            or sales is not None
            or refund_map.get(pk) is not None
            or rs is not None
            or strict_full_loss_order_count != 0
        )
        # 明细集合保留“无活动也进目录行”的旧开关；无活动的 SPU 不建行。
        if not has_activity and not (
            include_without_activity and pk in detail_pks
        ):
            continue

        projection_basis_order_count = (
            _row_int(projection_facts["projection_basis_order_count"])
            if projection_facts
            else 0
        )
        projection_basis_qty = (
            _row_int(projection_facts["projection_basis_qty"])
            if projection_facts
            else 0
        )
        projection_basis_sales_cny = (
            Decimal(projection_facts["projection_basis_sales_vnd"] or 0)
            / vnd_per_cny
            if projection_facts
            else Decimal(0)
        )
        projection_basis_refund_amount_cny = (
            Decimal(projection_facts["projection_basis_refund_amount_vnd"] or 0)
            / vnd_per_cny
            if projection_facts
            else Decimal(0)
        )
        projection_terminal_basis_order_count = (
            _row_int(projection_facts["projection_terminal_basis_order_count"])
            if projection_facts
            else 0
        )
        projection_terminal_basis_sales_cny = (
            Decimal(projection_facts["projection_terminal_basis_sales_vnd"] or 0)
            / vnd_per_cny
            if projection_facts
            else Decimal(0)
        )
        projection_terminal_full_loss_sales_cny = (
            Decimal(
                projection_facts["projection_terminal_full_loss_sales_vnd"] or 0
            )
            / vnd_per_cny
            if projection_facts
            else Decimal(0)
        )
        projection_terminal_full_loss_order_count = (
            _row_int(
                projection_facts["projection_terminal_full_loss_order_count"]
            )
            if projection_facts
            else 0
        )
        projection_terminal_full_loss_qty = (
            _row_int(projection_facts["projection_terminal_full_loss_qty"])
            if projection_facts
            else 0
        )
        projection_completed_basis_order_count = (
            _row_int(projection_facts["projection_completed_basis_order_count"])
            if projection_facts
            else 0
        )
        projection_completed_full_loss_order_count = (
            _row_int(
                projection_facts["projection_completed_full_loss_order_count"]
            )
            if projection_facts
            else 0
        )
        projection_delivered_basis_order_count = (
            _row_int(projection_facts["projection_delivered_basis_order_count"])
            if projection_facts
            else 0
        )
        projection_delivered_full_loss_order_count = (
            _row_int(
                projection_facts["projection_delivered_full_loss_order_count"]
            )
            if projection_facts
            else 0
        )
        unsettled_order_count = (
            _row_int(projection_facts["unsettled_order_count"])
            if projection_facts
            else 0
        )
        full_loss_exposure_unsettled_order_count = (
            _row_int(
                projection_facts["full_loss_exposure_unsettled_order_count"]
            )
            if projection_facts
            else 0
        )
        unresolved_unsettled_order_count = (
            _row_int(projection_facts["unresolved_unsettled_order_count"])
            if projection_facts
            else 0
        )
        unresolved_full_loss_exposure_order_count = (
            _row_int(
                projection_facts["unresolved_full_loss_exposure_order_count"]
            )
            if projection_facts
            else 0
        )
        confirmed_unsettled_refund_amount_cny = (
            Decimal(projection_facts["confirmed_unsettled_refund_amount_vnd"] or 0)
            / vnd_per_cny
            if projection_facts
            else Decimal(0)
        )
        confirmed_full_loss_exposure_refund_amount_cny = (
            Decimal(
                projection_facts[
                    "confirmed_full_loss_exposure_refund_amount_vnd"
                ]
                or 0
            )
            / vnd_per_cny
            if projection_facts
            else Decimal(0)
        )
        confirmed_unsettled_full_loss_order_count = (
            _row_int(
                projection_facts["confirmed_unsettled_full_loss_order_count"]
            )
            if projection_facts
            else 0
        )
        confirmed_full_loss_exposure_order_count = (
            _row_int(
                projection_facts["confirmed_full_loss_exposure_order_count"]
            )
            if projection_facts
            else 0
        )
        confirmed_unsettled_full_loss_qty = (
            _row_int(projection_facts["confirmed_unsettled_full_loss_qty"])
            if projection_facts
            else 0
        )
        confirmed_full_loss_exposure_qty = (
            _row_int(projection_facts["confirmed_full_loss_exposure_qty"])
            if projection_facts
            else 0
        )
        unresolved_unsettled_qty = (
            _row_int(projection_facts["unresolved_unsettled_qty"])
            if projection_facts
            else 0
        )
        unresolved_full_loss_exposure_qty = (
            _row_int(projection_facts["unresolved_full_loss_exposure_qty"])
            if projection_facts
            else 0
        )
        full_loss_exposure_unsettled_sales_cny = (
            Decimal(
                projection_facts["full_loss_exposure_unsettled_sales_vnd"] or 0
            )
            / vnd_per_cny
            if projection_facts
            else Decimal(0)
        )
        unresolved_unsettled_sales_cny = (
            Decimal(projection_facts["unresolved_unsettled_sales_vnd"] or 0)
            / vnd_per_cny
            if projection_facts
            else Decimal(0)
        )
        spend_cny = formula.spend_cny
        gmv_ad_cny = formula.ad_gmv_cny
        unit_cost_cny = formula.unit_cost_cny
        sales_cny = formula.sales_cny
        effective_sales_cny = formula.effective_sales_cny
        settled_net_cny = formula.settled_net_cny
        settled_sales_cny = formula.settled_sales_cny
        unsettled_sales_cny = formula.unsettled_sales_cny
        refund_only_cny = formula.refund_only_cny
        refund_return_cny = formula.refund_return_cny
        refund_net_cny = formula.refund_net_cny
        refund_cancelled_cny = formula.refund_cancelled_cny
        net_revenue_cny = formula.net_revenue_cny
        platform_fee_cny = formula.platform_fee_cny
        strict_full_loss_cost_cny = formula.strict_full_loss_cost_cny
        net_profit_cny = formula.net_profit_cny
        roi_real = formula.roi_real
        roi_breakeven = formula.roi_breakeven
        ad_system_actual_roi = formula.ad_system_actual_roi
        ad_system_breakeven_roi = formula.ad_system_breakeven_roi
        ad_system_max_ad_spend = formula.ad_system_max_ad_spend_cny
        ad_system_remaining_ad_spend_capacity = (
            formula.ad_system_remaining_ad_spend_capacity_cny
        )
        cpa_cny = formula.cpa_cny
        roi_l0 = formula.roi_l0
        refund_rate = formula.refund_rate
        refund_amount_rate = formula.refund_amount_rate
        gmv_sales_cny = formula.gmv_sales_cny
        strict_full_loss_rate = formula.strict_full_loss_rate
        strict_full_loss_qty_rate = formula.strict_full_loss_qty_rate
        cancel_rate = formula.cancel_rate
        refund_rate_qty = formula.refund_rate_qty

        one_minus_fee = Decimal(1) - row_rate
        projection = calculate_projection(
            ProjectionInput(
                projection_basis_order_count=projection_basis_order_count,
                projection_basis_qty=Decimal(projection_basis_qty),
                projection_basis_sales_cny=projection_basis_sales_cny,
                projection_basis_refund_amount_cny=(
                    projection_basis_refund_amount_cny
                ),
                projection_terminal_basis_order_count=(
                    projection_terminal_basis_order_count
                ),
                projection_terminal_basis_sales_cny=(
                    projection_terminal_basis_sales_cny
                ),
                projection_terminal_full_loss_sales_cny=(
                    projection_terminal_full_loss_sales_cny
                ),
                projection_terminal_full_loss_order_count=(
                    projection_terminal_full_loss_order_count
                ),
                projection_terminal_full_loss_qty=Decimal(
                    projection_terminal_full_loss_qty
                ),
                projection_completed_basis_order_count=(
                    projection_completed_basis_order_count
                ),
                projection_completed_full_loss_order_count=(
                    projection_completed_full_loss_order_count
                ),
                projection_delivered_basis_order_count=(
                    projection_delivered_basis_order_count
                ),
                projection_delivered_full_loss_order_count=(
                    projection_delivered_full_loss_order_count
                ),
                unsettled_order_count=unsettled_order_count,
                confirmed_unsettled_full_loss_order_count=(
                    confirmed_unsettled_full_loss_order_count
                ),
                confirmed_unsettled_full_loss_qty=Decimal(
                    confirmed_unsettled_full_loss_qty
                ),
                unresolved_unsettled_order_count=(
                    unresolved_unsettled_order_count
                ),
                full_loss_exposure_unsettled_order_count=(
                    full_loss_exposure_unsettled_order_count
                ),
                confirmed_full_loss_exposure_order_count=(
                    confirmed_full_loss_exposure_order_count
                ),
                confirmed_full_loss_exposure_qty=Decimal(
                    confirmed_full_loss_exposure_qty
                ),
                unresolved_full_loss_exposure_order_count=(
                    unresolved_full_loss_exposure_order_count
                ),
                unresolved_full_loss_exposure_qty=Decimal(
                    unresolved_full_loss_exposure_qty
                ),
                unresolved_full_loss_exposure_cogs_cny=(
                    Decimal(unresolved_full_loss_exposure_qty) * unit_cost_cny
                ),
                unsettled_sales_after_fee_cny=(
                    unsettled_sales_cny * one_minus_fee
                ),
                full_loss_exposure_unsettled_sales_after_fee_cny=(
                    full_loss_exposure_unsettled_sales_cny * one_minus_fee
                ),
                confirmed_unsettled_refund_after_fee_cny=(
                    confirmed_unsettled_refund_amount_cny * one_minus_fee
                ),
                confirmed_full_loss_exposure_refund_after_fee_cny=(
                    confirmed_full_loss_exposure_refund_amount_cny
                    * one_minus_fee
                ),
                unresolved_unsettled_qty=Decimal(unresolved_unsettled_qty),
                unresolved_unsettled_sales_after_fee_cny=(
                    unresolved_unsettled_sales_cny * one_minus_fee
                ),
                unresolved_unsettled_cogs_cny=(
                    Decimal(unresolved_unsettled_qty) * unit_cost_cny
                ),
                settled_net_cny=settled_net_cny,
                observed_full_loss_qty=Decimal(strict_full_loss_qty),
                observed_full_loss_cost_cny=strict_full_loss_cost_cny,
                current_unsettled_net_cny=formula.unsettled_net_cny,
                current_cogs_kept_cny=formula.cogs_kept_cny,
                cogs_total_cny=formula.cogs_all_cny,
                spend_cny=spend_cny,
                ad_gmv_cny=gmv_ad_cny,
                current_net_revenue_cny=net_revenue_cny,
                current_net_profit_cny=net_profit_cny,
            )
        )

        all_rows.append(
            {
                "spu_pk": pk,
                "spu_id": cat["spu_id"],
                "title": cat["title"],
                "status": cat["status"],
                "main_image_url": cat["main_image_url"],
                "shop_id": cat["shop_id"],
                "shop_name": cat["shop_name"],
                "ad_count": ad_count,
                "ad_orders": ad_orders,
                "spend": spend_cny,
                "gmv_ad": gmv_ad_cny,
                "roi_l0": roi_l0,
                "ad_first_day": ad_first_day,
                "ad_last_day": ad_last_day,
                "ad_delivery": ad_delivery_map.get(pk) or _AD_DELIVERY_NONE,
                "order_count": order_count,
                "cancelled_order_count": cancelled_orders,
                "total_orders": formula.total_orders,
                "effective_order_count": formula.effective_order_count,
                "effective_order_rate": formula.effective_order_rate,
                "refund_order_count": formula.refund_order_count,
                "strict_full_loss_order_count": formula.strict_full_loss_order_count,
                "domestic_cancelled_order_count": domestic_cancelled_orders,
                "overseas_cancelled_order_count": overseas_cancelled_orders,
                "units_sold": units_sold,
                "sales": sales_cny,
                "effective_sales": effective_sales_cny,
                "gmv_sales": gmv_sales_cny,
                "cancel_rate": cancel_rate,
                "refund_rate_qty": refund_rate_qty,
                "refund_only_qty": refund_only_qty,
                "refund_only_amount": refund_only_cny,
                "refund_return_qty": refund_return_qty,
                "refund_return_amount": refund_return_cny,
                "refund_net_qty": refund_only_qty + refund_return_qty,
                "refund_net_amount": refund_net_cny,
                "refund_rate": refund_rate,
                "refund_amount_rate": refund_amount_rate,
                "refund_cancelled_qty": refund_cancelled_qty,
                "refund_cancelled_amount": refund_cancelled_cny,
                "refund_cancelled_missing_lines": refund_cancelled_missing,
                "strict_full_loss_cost": strict_full_loss_cost_cny,
                "net_profit": net_profit_cny,
                "platform_fee": platform_fee_cny,
                "roi_real": roi_real,
                "roi_breakeven": roi_breakeven,
                "cpa": cpa_cny,
                "unit_cost_used": unit_cost_cny,
                "cost_source": cost_source,
                # v7 新增字段（§4）
                "net_revenue": net_revenue_cny,
                "settled_net": settled_net_cny,
                "unsettled_net": formula.unsettled_net_cny,
                "settled_sales": settled_sales_cny,
                "unsettled_sales": unsettled_sales_cny,
                "cogs_sold": formula.cogs_sold_cny,
                "strict_full_loss_cancelled_cogs": formula.strict_full_loss_cancelled_cogs_cny,
                "cogs_total": formula.cogs_all_cny,
                "settled_order_count": settled_order_count,
                "strict_full_loss_qty": strict_full_loss_qty,
                "strict_full_loss_cancelled_qty": flc_qty,
                "strict_full_loss_rate": strict_full_loss_rate,
                "strict_full_loss_qty_rate": strict_full_loss_qty_rate,
                "ad_system_actual_roi": ad_system_actual_roi,
                "ad_system_breakeven_roi": ad_system_breakeven_roi,
                "ad_system_max_ad_spend": ad_system_max_ad_spend,
                "ad_system_remaining_ad_spend_capacity": (
                    ad_system_remaining_ad_spend_capacity
                ),
                "ad_system_breakeven_roi_status": (FormulaStatus.ESTIMATED_KNOWN_COSTS),
                "fee_rate_used": row_rate,
                "fee_source": row_fee_source,
                "projection_status": projection.status,
                "projection_basis_order_count": projection_basis_order_count,
                "projection_basis_qty": projection_basis_qty,
                "projection_basis_sales": projection_basis_sales_cny,
                "projection_basis_refund_amount": (
                    projection_basis_refund_amount_cny
                ),
                "projection_terminal_basis_order_count": (
                    projection_terminal_basis_order_count
                ),
                "projection_terminal_basis_sales": (
                    projection_terminal_basis_sales_cny
                ),
                "projection_terminal_full_loss_sales": (
                    projection_terminal_full_loss_sales_cny
                ),
                "projection_terminal_full_loss_order_count": (
                    projection_terminal_full_loss_order_count
                ),
                "projection_terminal_full_loss_qty": (
                    projection_terminal_full_loss_qty
                ),
                "projection_completed_basis_order_count": (
                    projection_completed_basis_order_count
                ),
                "projection_completed_full_loss_order_count": (
                    projection_completed_full_loss_order_count
                ),
                "projection_delivered_basis_order_count": (
                    projection_delivered_basis_order_count
                ),
                "projection_delivered_full_loss_order_count": (
                    projection_delivered_full_loss_order_count
                ),
                "projection_refund_amount_rate": projection.refund_amount_rate,
                "completed_full_loss_rate": projection.completed_full_loss_rate,
                "delivered_full_loss_rate": projection.delivered_full_loss_rate,
                "unsettled_order_count": unsettled_order_count,
                "delivered_unsettled_order_count": max(
                    0,
                    unsettled_order_count
                    - full_loss_exposure_unsettled_order_count,
                ),
                "full_loss_exposure_unsettled_order_count": (
                    full_loss_exposure_unsettled_order_count
                ),
                "confirmed_full_loss_exposure_order_count": (
                    confirmed_full_loss_exposure_order_count
                ),
                "confirmed_full_loss_exposure_qty": (
                    confirmed_full_loss_exposure_qty
                ),
                "unresolved_unsettled_order_count": (
                    unresolved_unsettled_order_count
                ),
                "unresolved_full_loss_exposure_order_count": (
                    unresolved_full_loss_exposure_order_count
                ),
                "unresolved_unsettled_qty": unresolved_unsettled_qty,
                "unresolved_full_loss_exposure_qty": (
                    unresolved_full_loss_exposure_qty
                ),
                "unresolved_unsettled_sales": unresolved_unsettled_sales_cny,
                "full_loss_exposure_unsettled_sales": (
                    full_loss_exposure_unsettled_sales_cny
                ),
                "confirmed_unsettled_refund_amount": (
                    confirmed_unsettled_refund_amount_cny
                ),
                "confirmed_full_loss_exposure_refund_amount": (
                    confirmed_full_loss_exposure_refund_amount_cny
                ),
                "confirmed_unsettled_full_loss_order_count": (
                    confirmed_unsettled_full_loss_order_count
                ),
                "confirmed_unsettled_full_loss_qty": (
                    confirmed_unsettled_full_loss_qty
                ),
                "projected_future_refund_amount": (
                    projection.projected_future_refund_amount_cny
                ),
                "projected_terminal_refund_amount": (
                    projection.projected_terminal_refund_amount_cny
                ),
                "projected_future_full_loss_order_count": (
                    projection.projected_future_full_loss_order_count
                ),
                "projected_future_full_loss_qty": (
                    projection.projected_future_full_loss_qty
                ),
                "projected_terminal_full_loss_qty": (
                    projection.projected_terminal_full_loss_qty
                ),
                "projected_full_loss_cost": (
                    projection.projected_full_loss_cost_cny
                ),
                "projected_unsettled_net": projection.projected_unsettled_net_cny,
                "projected_net_revenue": projection.projected_net_revenue_cny,
                "projected_net_profit": projection.projected_net_profit_cny,
                "projected_roi_real": projection.projected_roi_real,
                "projected_roi_breakeven": (
                    projection.projected_roi_breakeven
                ),
                "projected_nc_prime": projection.projected_nc_prime_cny,
                "projected_cogs_kept": projection.projected_cogs_kept_cny,
                "projected_ad_gmv": projection.projected_ad_gmv_cny,
                "projected_ad_system_actual_roi": (
                    projection.projected_ad_system_actual_roi
                ),
                "projected_ad_system_max_ad_spend": (
                    projection.projected_ad_system_max_ad_spend_cny
                ),
                "projected_ad_system_breakeven_roi": (
                    projection.projected_ad_system_breakeven_roi
                ),
            }
        )
        if has_activity:
            total_spend += spend_cny
            total_net_revenue_cny += net_revenue_cny
            total_strict_full_loss_cost += strict_full_loss_cost_cny

    # 明细行 = 目录过滤后的集合（无活动的行仍受旧开关约束）；大盘行 = 宽集合
    # 里的全部 SPU。目录过滤与活动范围都只改明细，不改大盘 totals。
    detail_rows = [row for row in all_rows if int(row["spu_pk"]) in detail_pks]
    wide_rows = [row for row in all_rows if int(row["spu_pk"]) in wide_pks]
    # 搜索只改变明细行，不改变大盘 totals。
    listing_rows = detail_rows
    if q and shop_pk is not None:
        needle = q.casefold()
        listing_rows = [
            row
            for row in detail_rows
            if needle in str(row["spu_id"] or "").casefold()
            or needle in str(row["title"] or "").casefold()
        ]

    # 排序（None 沉底；spend 后以 spu_pk ASC 最终决胜，分页稳定）。
    def _key(r: dict) -> tuple[bool, Decimal, Decimal, int]:
        if is_price_sort_field(sort_field):
            v = price_sort_value(price_stats, sort_field, int(r["spu_pk"]))
        else:
            v = r[sort_field]
        if v is None:
            return (True, Decimal(0), Decimal(0), int(r["spu_pk"]))
        primary = v if ascending else -v
        tie = -r["spend"] if ascending else r["spend"]
        return (False, primary, tie, int(r["spu_pk"]))

    listing_rows.sort(key=_key)

    # totals（§3.3：跨分页/当前筛选；行级 CNY 服务端加总）
    # 大盘口径按大盘集合（wide_rows）加总，与明细行数无关。
    money_total: dict[str, Decimal] = {
        "spend": sum((r["spend"] for r in wide_rows), Decimal(0)),
        "sales": sum((r["sales"] for r in wide_rows), Decimal(0)),
        "effective_sales": sum((r["effective_sales"] for r in wide_rows), Decimal(0)),
        "refund_net_amount": sum(
            (r["refund_net_amount"] for r in wide_rows), Decimal(0)
        ),
        "strict_full_loss_cost": sum((r["strict_full_loss_cost"] for r in wide_rows), Decimal(0)),
        "net_profit": sum((r["net_profit"] for r in wide_rows), Decimal(0)),
        "gmv_ad": sum((r["gmv_ad"] for r in wide_rows), Decimal(0)),
        "net_revenue": sum((r["net_revenue"] for r in wide_rows), Decimal(0)),
        "cogs_total": sum((r["cogs_total"] for r in wide_rows), Decimal(0)),
    }
    spu_pks_in_scope = sorted(wide_pks)
    scope_queries = {
        "window": ReadQuery(_SQL_ROI_WINDOW, {}),
        "data_window": ReadQuery(
            _SQL_ROI_DATA_WINDOW,
            {
                "paid_statuses": paid_statuses,
                "st0": st0,
                "st1": st1,
                "shop_pk": shop_pk,
                "reporting_timezone": getattr(reporting_timezone, "key", "UTC"),
            },
        ),
        "unattributed": ReadQuery(
            _SQL_ROI_UNATTRIBUTED,
            {
                "st0": st0,
                "st1": st1,
                "paid_statuses": paid_statuses,
                "shop_pk": shop_pk,
            },
        ),
    }
    if spu_pks_in_scope:
        scope_params = {
            "paid_statuses": paid_statuses,
            "pks": spu_pks_in_scope,
            "st0": st0,
            "st1": st1,
            "ac": _TRACK_ACTION_CODE_OVERSEAS,
            "ws": ws_dt,
            "we": we_dt,
        }
        scope_queries["orders"] = ReadQuery(_SQL_ROI_ORDER_SCOPE, scope_params)
        scope_queries["refunds"] = ReadQuery(_SQL_ROI_REFUND_SCOPE, scope_params)
    # scope 计数不再单独发一条投影语句：它已经由事实批次里的合并投影语句
    # 一次算出（见 _projection_scope_counts）。
    scope_facts = _query_reader.read_batch(sess, scope_queries)
    scope_row = next(iter(scope_facts.get("orders", [])), None)
    eff_orders = _row_int(scope_row["order_count"]) if scope_row else 0
    cancelled_orders_total = (
        _row_int(scope_row["cancelled_order_count"]) if scope_row else 0
    )
    # 取消拆分：全局 distinct（不再 per-SPU 求和，避免跨 SPU 订单重复计数）
    total_domestic_cancelled = (
        _row_int(scope_row["domestic_cancelled_order_count"]) if scope_row else 0
    )
    total_overseas_cancelled = (
        _row_int(scope_row["overseas_cancelled_order_count"]) if scope_row else 0
    )
    gmv_total = Decimal(scope_row["gmv"]) / vnd_per_cny if scope_row else Decimal(0)

    # 全局退款订单数（distinct orders with refund cases；窗口跟随原订单）
    refund_scope_row = next(iter(scope_facts.get("refunds", [])), None)
    refund_order_count_total = (
        _row_int(refund_scope_row["refund_order_count"]) if refund_scope_row else 0
    )

    # 从行级数据聚合：全损件数、COGS_kept（件数口径，用于 strict_full_loss_cost/roi）
    total_full_loss_qty = sum((r["strict_full_loss_qty"] for r in wide_rows), 0)
    total_full_loss_cancelled_qty = sum(
        (r["strict_full_loss_cancelled_qty"] for r in wide_rows), 0
    )
    total_cogs_kept = sum(
        (current_by_spu[r["spu_pk"]].cogs_kept_cny for r in wide_rows), Decimal(0)
    )

    projection_totals_source = _projection_scope_aggregate(
        cats=wide_cats,
        current_by_spu=current_by_spu,
        shop_fee=shop_fee,
        vnd_per_cny=vnd_per_cny,
        projection_map=projection_map,
        projection_counts_row=projection_scope_counts_row,
    )

    # 行级和大盘共用同一个 v10 订单漏斗公式；大盘只替换为全局去重事实。
    dashboard_orders = calculate_order_metrics(
        order_count=eff_orders,
        cancelled_orders=cancelled_orders_total,
        domestic_cancelled_orders=total_domestic_cancelled,
        strict_full_loss_order_count=(
            _row_int(projection_scope_counts_row["current_strict_full_loss_order_count"])
            if projection_scope_counts_row else 0
        ),
        refund_order_count=refund_order_count_total,
    )

    # 有效销售额可按 SPU 行加总；订单数量必须使用上面的全局去重事实。
    effective_sales_total = money_total["effective_sales"]

    # 大盘口径的比率：唯一 owner 是公共纯函数 scope_overall_ratios。窗口 totals
    # 与预聚合读侧走同一套输入与同一套无解条件，两条路径不会漂移。
    overall_ratios = scope_overall_ratios(
        net_revenue_cny=total_net_revenue_cny,
        strict_full_loss_cost_cny=total_strict_full_loss_cost,
        spend_cny=total_spend,
        cogs_kept_cny=total_cogs_kept,
        cogs_total_cny=money_total["cogs_total"],
        gmv_ad_cny=money_total["gmv_ad"],
    )
    overall_roi = overall_ratios.roi_real
    overall_breakeven = overall_ratios.roi_breakeven
    ad_system_actual_roi = overall_ratios.ad_system_actual_roi
    ad_system_breakeven_roi = overall_ratios.ad_system_breakeven_roi
    ad_system_max_ad_spend = overall_ratios.ad_system_max_ad_spend_cny
    ad_system_remaining_ad_spend_capacity = (
        overall_ratios.ad_system_remaining_ad_spend_capacity_cny
    )

    totals = ProfitabilityTotals(
        # row_count 是大盘集合的 SPU 数；它与明细行数（total）允许不相等。
        row_count=len(wide_pks),
        order_count=eff_orders,
        cancelled_order_count=cancelled_orders_total,
        total_orders=dashboard_orders.total_orders,
        spend=money_total["spend"],
        sales=money_total["sales"],
        gmv=gmv_total,
        refund_net_amount=money_total["refund_net_amount"],
        strict_full_loss_cost=money_total["strict_full_loss_cost"],
        cogs_total=money_total["cogs_total"],
        net_revenue=money_total["net_revenue"],
        net_profit=money_total["net_profit"],
        roi_real=overall_roi,
        refund_order_count=refund_order_count_total,
        strict_full_loss_qty=total_full_loss_qty,
        strict_full_loss_cancelled_qty=total_full_loss_cancelled_qty,
        domestic_cancelled_order_count=total_domestic_cancelled,
        overseas_cancelled_order_count=total_overseas_cancelled,
        roi_breakeven=overall_breakeven,
        effective_sales=effective_sales_total,
        effective_order_count=dashboard_orders.effective_order_count,
        effective_order_rate=dashboard_orders.effective_order_rate,
        strict_full_loss_order_count=dashboard_orders.strict_full_loss_order_count,
        refund_rate=dashboard_orders.refund_rate,
        strict_full_loss_rate=dashboard_orders.strict_full_loss_rate,
        cancel_rate=dashboard_orders.cancel_rate,
        ad_system_actual_roi=ad_system_actual_roi,
        ad_system_breakeven_roi=ad_system_breakeven_roi,
        ad_system_max_ad_spend=ad_system_max_ad_spend,
        ad_system_remaining_ad_spend_capacity=(ad_system_remaining_ad_spend_capacity),
        ad_system_breakeven_roi_status=(FormulaStatus.ESTIMATED_KNOWN_COSTS),
        **projection_totals_source,
    )

    # meta（§4 v7）
    window_row = next(iter(scope_facts["window"]), None)
    data_window_row = next(iter(scope_facts["data_window"]), None)
    unattributed = next(iter(scope_facts["unattributed"]), None)

    warnings: list[str] = []
    if any(row["cost_source"] == "DEFAULT_K1" for row in detail_rows):
        warnings.append("default_unit_cost_used")
    if any(row["settled_order_count"] < row["order_count"] for row in detail_rows):
        warnings.append("unsettled_orders_estimated")
    if any(
        row["projection_status"] is ProjectionStatus.INSUFFICIENT_SAMPLE
        for row in detail_rows
    ):
        warnings.append("projection_insufficient_sample")
    if any(row["unsettled_order_count"] > 0 for row in detail_rows):
        warnings.append("projection_uses_completed_order_full_loss_rate")
    warnings.append("ad_system_other_necessary_costs_not_modeled")

    # 费率 meta：标量 source/rate 在 scope 内口径唯一时可信；多口径混合时
    # 为 "mixed" + 基线参考值。per_shop 携带逐店铺真实口径与实测样本
    # （含覆盖率、样本量、快照日期），前端/对账以它为准。
    fee_per_shop = [shop_fee[spk] for spk in sorted(shop_fee)]
    distinct = {(e.source, e.fee_rate) for e in fee_per_shop}
    if len(distinct) == 1:
        meta_fee_source, meta_fee_rate = next(iter(distinct))
    elif not distinct:
        meta_fee_source, meta_fee_rate = "baseline", FEE_RATE_BASELINE
    else:
        meta_fee_source, meta_fee_rate = "mixed", FEE_RATE_BASELINE

    projection_totals = projection_totals_source
    projection_warnings = list(
        projection_warning_codes(
            projection_totals["projection_status"],
            projection_totals["projection_delivered_basis_order_count"],
        )
    )
    if shop_pk is None:
        projection_scope = "all shops plus applied SPU selection"
    elif selection.__class__.__name__ == "ActivitySelection":
        projection_scope = f"shop_pk={shop_pk}"
    else:
        projection_scope = f"shop_pk={shop_pk} plus applied SPU selection"
    projection_basis = ProjectionBasis(
        status=projection_totals["projection_status"],
        warnings=tuple(projection_warnings),
        as_of=projection_window.as_of,
        lookback_days=projection_policy.lookback_days,
        maturity_lag_days=projection_policy.maturity_lag_days,
        sample_start=projection_window.sample_start,
        sample_end=projection_window.sample_end,
        basis_order_count=projection_totals["projection_delivered_basis_order_count"],
        basis_full_loss_order_count=projection_totals["projection_delivered_full_loss_order_count"],
        completed_full_loss_rate=projection_totals["completed_full_loss_rate"],
        delivered_full_loss_rate=projection_totals["delivered_full_loss_rate"],
        scope_description=projection_scope,
        calculated_at=calculated_at,
    )

    basis = ProfitabilityBasis(
        calculated_at=calculated_at,
        fx=fx_basis,
        fee_rate=meta_fee_rate,
        fee_source=meta_fee_source,
        rubric_version="v10",
        coverage_first_day=(
            data_window_row["first_day"]
            if data_window_row and data_window_row["first_day"]
            else None
        ),
        coverage_last_day=(
            data_window_row["last_day"]
            if data_window_row and data_window_row["last_day"]
            else None
        ),
        ad_first_day=window_row["first_day"] if window_row else None,
        ad_last_day=window_row["last_day"] if window_row else None,
        unattributed_refund_lines=_row_int(unattributed["n"]) if unattributed else 0,
        warnings=tuple(warnings),
        fee_per_shop=tuple(fee_per_shop),
        projection=projection_basis,
    )

    page = listing_rows[offset : offset + limit]
    items = tuple(SpuProfitability(**row) for row in page)
    return ProfitabilityOverview(
        items=items,
        total=len(listing_rows),
        totals=totals,
        basis=basis,
        price_stats=price_stats,
    )


# ═════════════════════════════════════════════════════════════════════
# 明细查询（§6.3；原行内钻取面板已删除，仅 explain_spu 使用）
# ═════════════════════════════════════════════════════════════════════


def _detail_order_gmvs(
    rows: Iterable[Mapping[str, Any]],
) -> dict[int, tuple[Decimal, Decimal]]:
    """Whole-order and SPU-line GMV of the read orders.

    Takes the already-read rows so the caller can fetch them inside a batch
    with the other order-scoped reads instead of one round trip each.
    """
    return {
        int(row["order_pk"]): (
            Decimal(row["order_gmv_vnd"]),
            Decimal(row["spu_gmv_vnd"]),
        )
        for row in rows
    }


def _detail_orders(
    sess: Session,
    spu_pk: int,
    w_start: date | None,
    w_end: date | None,
    *,
    reporting_timezone: tzinfo | None = None,
    fx: FxBasis | None = None,
    spu_id: str | None = None,
) -> dict:
    """The drill-down orders of one SPU.

    ``reporting_timezone``, ``fx`` and ``spu_id`` let a caller that already
    resolved them in the same read snapshot pass them in; the reader resolves
    them itself when they are not supplied.
    """
    timezone = (
        reporting_timezone
        if reporting_timezone is not None
        else REPORTING_TIMEZONE
    )
    ws_dt, we_dt = _window_dates(w_start, w_end, timezone)
    rows = (
        sess.execute(
            _SQL_DETAIL_ORDERS,
            {
                "spu_pk": spu_pk,
                "ac": _TRACK_ACTION_CODE_OVERSEAS,
                "returned_to_seller_action_code": _TRACK_ACTION_CODE_RETURNED_TO_SELLER,
                "delivered_action_code": _TRACK_ACTION_CODE_DELIVERED,
                "delivery_terminal_shipment_statuses": list(
                    _DELIVERY_TERMINAL_SHIPMENT_STATUSES
                ),
                "ws": ws_dt,
                "we": we_dt,
                "lim": _ORDERS_MAX,
            },
        )
        .mappings()
        .all()
    )
    truncated = len(rows) >= _ORDERS_MAX
    if fx is not None:
        vnd_per_cny = _vnd_per_cny(fx)
    else:
        _, vnd_per_cny = _resolve_conversion_rates(sess)
    order_pks = sorted({int(row["order_pk"]) for row in rows})
    shipment_pks = sorted(
        {int(row["shipment_pk"]) for row in rows if row["shipment_pk"]}
    )
    # The order-scoped follow-up reads depend on the keys of the rows above,
    # never on each other: one batch keeps their statement order and replaces
    # four serial round trips with one.
    dependent: dict[str, ReadQuery] = {}
    if order_pks:
        dependent["order_gmv"] = ReadQuery(
            _SQL_DETAIL_ORDER_GMV,
            {"order_pks": order_pks, "spu_pk": spu_pk},
        )
        dependent["strict_refunds"] = ReadQuery(
            _SQL_DETAIL_STRICT_REFUNDS,
            {
                "order_pks": order_pks,
                "st0": _CASE_COMPLETED_STATUSES[0],
                "st1": _CASE_COMPLETED_STATUSES[1],
            },
        )
        dependent["settled_refunds"] = ReadQuery(
            _SQL_DETAIL_SETTLED_REFUNDS, {"order_pks": order_pks}
        )
    if shipment_pks:
        dependent["tracking"] = ReadQuery(
            _SQL_DETAIL_TRACKING, {"shipment_pks": shipment_pks}
        )
    dependent_rows = _query_reader.read_batch(sess, dependent)
    order_gmvs = _detail_order_gmvs(dependent_rows.get("order_gmv", []))
    completed_refunds = {
        int(row["order_pk"]): Decimal(row["refund_amount"])
        for row in dependent_rows.get("strict_refunds", [])
    }
    settled_refunds = {
        int(row["order_pk"]): Decimal(row["refund_amount"])
        for row in dependent_rows.get("settled_refunds", [])
    }
    tracking_by_shipment: dict[int, list[dict]] = {}
    for tracking_row in dependent_rows.get("tracking", []):
        tracking_by_shipment.setdefault(int(tracking_row["shipment_id"]), []).append(
            {
                "action_code": _row_int(tracking_row["action_code"]),
                "desc": tracking_row["description"],
                "event_at": tracking_row["event_at"],
            }
        )
    orders: list[dict] = []
    for r in rows:
        order_pk = int(r["order_pk"])
        line_gmv_cny = Decimal(r["line_gmv_vnd"]) / vnd_per_cny
        settlement_vnd = (
            Decimal(r["settlement_vnd"]) if r["settlement_vnd"] is not None else None
        )
        # share_ratio = line_gmv / order_gmv（占整单 GMV 比例）
        share_ratio: Decimal | None = None
        order_gmv_vnd, _ = order_gmvs.get(order_pk, (Decimal(0), Decimal(0)))
        if order_gmv_vnd > 0:
            share_ratio = Decimal(r["line_gmv_vnd"]) / order_gmv_vnd
        # settled_net_share = SETTLEMENT × share_ratio（未结算 → null）
        settled_net_share: Decimal | None = None
        if settlement_vnd is not None and share_ratio is not None:
            settled_net_share = (settlement_vnd * share_ratio) / vnd_per_cny

        arrived_overseas = bool(r["arrived_overseas"])
        terminal_full_loss = bool(r["is_terminal_full_loss"])
        delivery_terminal = (
            r["status"] in _DELIVERY_TERMINAL_ORDER_STATUSES
            or bool(r["has_delivery_terminal_shipment"])
        )
        is_paid = (
            r["status"] in PAID_SALES_ORDER_STATUSES
            or (r["status"] == "CANCELLED" and r["actual_paid_at"] is not None)
        )
        is_completed = (
            is_paid
            and (
                bool(r["is_settled"])
                or delivery_terminal
                or terminal_full_loss
                or r["status"] == "CANCELLED"
            )
        ) or (
            r["status"] == "CANCELLED"
            and terminal_full_loss
            and arrived_overseas
        )
        final_refund = max(
            abs(settled_refunds.get(order_pk, Decimal(0))),
            completed_refunds.get(order_pk, Decimal(0)),
        )
        strict_full_loss = is_completed and (
            terminal_full_loss
            or (
                (delivery_terminal or arrived_overseas)
                and order_gmv_vnd > 0
                and final_refund >= order_gmv_vnd
            )
        )

        # The batch preserves each shipment's event_at / id timeline order.
        tracking = tracking_by_shipment.get(r["shipment_pk"], [])

        orders.append(
            {
                "order_id": r["order_id"],
                "status": r["status"],
                "qty": _row_int(r["qty"]),
                "line_gmv": line_gmv_cny,
                "paid_at": r["paid_at"],
                "is_settled": settlement_vnd is not None,
                "settled_net_share": settled_net_share,
                "arrived_overseas": arrived_overseas,
                "strict_full_loss": strict_full_loss,
                "shipment": (
                    {
                        "status": r["shipment_status"],
                        "tracking_number": r["shipment_tracking_number"],
                    }
                    if r["shipment_pk"]
                    else None
                ),
                "tracking": tracking,
            }
        )

    if spu_id is None:
        spu_id = sess.execute(
            text("SELECT spu_id FROM commerce.products_spu WHERE id = :pk"),
            {"pk": spu_pk},
        ).scalar()
    return {
        "spu_pk": spu_pk,
        "spu_id": spu_id,
        "window": {"w_start": w_start, "w_end": w_end},
        "orders": orders,
        "meta": {
            "orders_truncated": truncated,
            "rubric_version": "v10",
            "computed_at": datetime.now(UTC).isoformat(),
        },
    }


def _detail_settlements(
    sess: Session,
    spu_pk: int,
    w_start: date | None,
    w_end: date | None,
    *,
    reporting_timezone: tzinfo | None = None,
    fx: FxBasis | None = None,
) -> dict:
    """The drill-down settlement components of one SPU.

    ``reporting_timezone`` and ``fx`` let a caller that already resolved them
    in the same read snapshot pass them in.
    """
    timezone = (
        reporting_timezone
        if reporting_timezone is not None
        else REPORTING_TIMEZONE
    )
    ws_dt, we_dt = _window_dates(w_start, w_end, timezone)
    rows = (
        sess.execute(
            _SQL_DETAIL_SETTLEMENTS,
            {"spu_pk": spu_pk, "ws": ws_dt, "we": we_dt},
        )
        .mappings()
        .all()
    )
    if fx is not None:
        vnd_per_cny = _vnd_per_cny(fx)
    else:
        _, vnd_per_cny = _resolve_conversion_rates(sess)
    order_pks = sorted({int(row["order_pk"]) for row in rows})
    txn_pks = sorted({int(row["txn_pk"]) for row in rows})
    # Both follow-up reads only depend on the keys of the rows above, so one
    # batch replaces two serial round trips without reordering the statements.
    dependent: dict[str, ReadQuery] = {}
    if order_pks:
        dependent["order_gmv"] = ReadQuery(
            _SQL_DETAIL_ORDER_GMV,
            {"order_pks": order_pks, "spu_pk": spu_pk},
        )
    if txn_pks:
        dependent["components"] = ReadQuery(
            _SQL_DETAIL_SETTLE_COMPONENTS, {"txn_pks": txn_pks}
        )
    dependent_rows = _query_reader.read_batch(sess, dependent)
    order_gmvs = _detail_order_gmvs(dependent_rows.get("order_gmv", []))
    components_by_transaction: dict[int, list[dict]] = {}
    for component in dependent_rows.get("components", []):
        components_by_transaction.setdefault(
            int(component["transaction_id"]), []
        ).append(
            {
                "code": component["component_code"],
                "amount_vnd": Decimal(component["amount"]),
                "amount": Decimal(component["amount"]) / vnd_per_cny,
            }
        )
    settlements: list[dict] = []
    for r in rows:
        order_pk = int(r["order_pk"])
        # share_ratio（SPU 行占整单 GMV 比例）
        order_gmv_vnd, spu_line_gmv_vnd = order_gmvs.get(
            order_pk, (Decimal(0), Decimal(0))
        )
        share_ratio: Decimal | None = None
        if order_gmv_vnd > 0:
            share_ratio = spu_line_gmv_vnd / order_gmv_vnd
        components = components_by_transaction.get(int(r["txn_pk"]), [])
        settlements.append(
            {
                "order_id": r["order_id"],
                "status": r["order_status"],
                "statement_time": r["statement_time"],
                "share_ratio": share_ratio,
                "components": components,
            }
        )
    return {
        "spu_pk": spu_pk,
        "settlements": settlements,
        "meta": {
            "rubric_version": "v10",
            "computed_at": datetime.now(UTC).isoformat(),
        },
    }


def _detail_cases(
    sess: Session,
    spu_pk: int,
    w_start: date | None,
    w_end: date | None,
    *,
    reporting_timezone: tzinfo | None = None,
    fx: FxBasis | None = None,
) -> dict:
    """The drill-down after-sales cases of one SPU.

    ``reporting_timezone`` and ``fx`` let a caller that already resolved them
    in the same read snapshot pass them in.
    """
    timezone = (
        reporting_timezone
        if reporting_timezone is not None
        else REPORTING_TIMEZONE
    )
    ws_dt, we_dt = _window_dates(w_start, w_end, timezone)
    rows = (
        sess.execute(
            _SQL_DETAIL_CASES,
            {
                "spu_pk": spu_pk,
                "st0": _CASE_COMPLETED_STATUSES[0],
                "st1": _CASE_COMPLETED_STATUSES[1],
                "ws": ws_dt,
                "we": we_dt,
            },
        )
        .mappings()
        .all()
    )
    if fx is not None:
        vnd_per_cny = _vnd_per_cny(fx)
    else:
        _, vnd_per_cny = _resolve_conversion_rates(sess)
    cases: list[dict] = []
    for r in rows:
        refund_amount_cny = (
            Decimal(r["refund_amount"]) / vnd_per_cny
            if r["refund_amount"] is not None
            else None
        )
        cases.append(
            {
                "case_id": r["case_id"],
                "order_id": r["order_id"],
                "type": r["case_type"],
                "status": r["status"],
                "refund_amount": refund_amount_cny,
                "reason": (
                    f"{r['reason_code']}: {r['reason_text']}"
                    if r["reason_code"] or r["reason_text"]
                    else None
                ),
                "updated_at": r["updated_at_source"],
            }
        )
    return {
        "spu_pk": spu_pk,
        "cases": cases,
        "meta": {
            "rubric_version": "v10",
            "computed_at": datetime.now(UTC).isoformat(),
        },
    }


def _detail_ads(
    sess: Session,
    spu_pk: int,
    w_start: date | None,
    w_end: date | None,
    *,
    fx: FxBasis | None = None,
) -> dict:
    """The drill-down campaign rows of one SPU.

    ``fx`` lets a caller that already resolved the snapshot in the same read
    pass it in.
    """
    ad_start, ad_end = _ad_window_dates(w_start, w_end)
    rows = (
        sess.execute(
            _SQL_DETAIL_ADS,
            {"spu_pk": spu_pk, "ad_start": ad_start, "ad_end": ad_end},
        )
        .mappings()
        .all()
    )
    if fx is not None:
        fx_usd_cny = fx.usd_cny
    else:
        fx_usd_cny, _ = _resolve_conversion_rates(sess)
    ads: list[dict] = []
    for r in rows:
        ads.append(
            {
                "campaign_id": r["campaign_id"],
                "seller_id": r["seller_id"],
                "advertiser_id": r["advertiser_id"],
                "campaignStatus": campaign_status_view(r["campaign_snapshot"]),
                "spend": Decimal(r["spend"]) * fx_usd_cny,
                "orders": _row_int(r["ad_orders"]),
                "first_day": r["first_day"],
                "last_day": r["last_day"],
            }
        )
    return {
        "spu_pk": spu_pk,
        "ads": ads,
        "meta": {
            "rubric_version": "v10",
            "computed_at": datetime.now(UTC).isoformat(),
            "note": "广告域与日期窗口同语义裁剪（v8）",
        },
    }


@dataclass(frozen=True, slots=True)
class _DailyFacts:
    """Every fact the daily read needs, resolved to plain values.

    The daily net profit and the daily ROI share this one fetch and this one
    formula call, so the two can never drift apart.
    """

    usd_cny: Decimal
    usd_vnd: Decimal
    unit_cost_by_spu: Mapping[int, Decimal]
    fee_rate_by_spu: Mapping[int, Decimal]
    sales_rows: tuple[Mapping[str, Any], ...]
    ad_rows: tuple[Mapping[str, Any], ...]
    full_loss_rows: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True, slots=True)
class _DailyAggregates:
    """Per-day net profit plus the four daily ROI ratios of the same facts.

    ``components_by_day`` keeps the numerators and denominators the ratios
    were built from, so a caller can store them and re-derive the ratios
    later (sum the components across shops first, then divide).
    """

    profit_by_day: Mapping[date, Decimal]
    roi_by_day: tuple[DailyRoi, ...]
    components_by_day: Mapping[date, DailyRoiComponents]


def _scope_catalog_flags(
    scope: ProfitScope,
    *,
    listed_only: bool = False,
    delisted_only: bool = False,
) -> tuple[bool, bool]:
    """Return ``(active_only, include_without_activity)`` for one scope.

    These flags drive the *listing* catalog of the window read only.  The
    daily read and the window totals use the wide set instead, so they no
    longer share this computation with the listing.

    Status and activity are independent: ``include_inactive`` drops the
    implicit ACTIVATE filter, while explicit listing filters still apply.
    Only ``include_without_activity`` adds catalog rows with no window facts.
    """
    active_only = not delisted_only and (listed_only or not scope.include_inactive)
    return active_only, scope.include_without_activity


def _read_daily_facts(
    sess: Session, *, scope: ProfitScope, calculated_at: datetime
) -> _DailyFacts | None:
    """Read every fact the daily read needs; ``None`` when the scope is empty.

    Each daily bucket reuses the same fact definitions as ``_query_spu_roi``
    (paid-order sales, shipment allocation, confirmed refunds, strict
    full-loss cancellations and product-level ad spend). Because the formula
    is linear in those sums and the per-SPU cost / per-shop fee constants do
    not depend on the window, the daily values add up to the window total.

    The daily read uses the wide set: every authorized SPU of the scope,
    regardless of directory status, ``spu_ids`` or ``focused``.  That is
    the same set the window totals use, so the daily ROI and the cockpit
    totals of one window can never drift apart.
    """
    fx_basis = _resolve_fx_basis(sess)
    usd_cny = fx_basis.usd_cny
    usd_vnd = fx_basis.usd_vnd

    reporting_tz = _scope_reporting_timezone(sess, scope)
    ws_dt, we_dt = _window_dates(
        scope.start_date, scope.end_date, reporting_tz
    )

    # 大盘集合：同店铺、同授权范围，不带任何目录过滤（与窗口 totals 同一集合）。
    selection_query = wide_spu_query(shop_pk=scope.shop_pk)
    catalog = (
        sess.execute(selection_query.statement, selection_query.params)
        .mappings()
        .all()
    )
    selected_pks = [int(cat["spu_pk"]) for cat in catalog]
    if not selected_pks:
        return None
    seller_ids = sorted(
        {str(cat["shop_id"]) for cat in catalog if cat.get("shop_id")}
    )
    shop_by_spu = {
        int(cat["spu_pk"]): int(cat["shop_pk"]) for cat in catalog
    }
    cost_map = _resolve_costs_batch(sess, selected_pks)

    estimates = _load_shop_fee_estimates(sess)
    fresh_before = (
        calculated_at.astimezone(REPORTING_TIMEZONE).date()
        - timedelta(days=MAX_ESTIMATE_AGE_DAYS)
    )
    shop_fee: dict[int, ShopFeeRateEntry] = {}
    for cat in catalog:
        spk = int(cat["shop_pk"])
        if spk not in shop_fee:
            shop_fee[spk] = _resolve_shop_fee(
                spk,
                shop_name=cat["shop_name"],
                estimates=estimates,
                fresh_before=fresh_before,
            )

    st0, st1 = _CASE_COMPLETED_STATUSES
    common = {
        "selected_pks": selected_pks,
        "paid_statuses": list(PAID_SALES_ORDER_STATUSES),
        "st0": st0,
        "st1": st1,
        "ws": ws_dt,
        "we": we_dt,
        "reporting_timezone": getattr(reporting_tz, "key", "UTC"),
    }
    ad_start, ad_end = _ad_window_dates(scope.start_date, scope.end_date)
    projection_policy = ProjectionPolicy(lookback_days=30)
    projection_window = projection_policy.window(calculated_at, reporting_tz)
    sample_start, sample_end = _window_dates(
        projection_window.sample_start,
        projection_window.sample_end,
        reporting_tz,
    )
    _, as_of_end = _window_dates(
        projection_window.as_of, projection_window.as_of, reporting_tz
    )
    projection_params = {
        **common,
        "projection_sample_start": sample_start,
        "projection_sample_end": sample_end,
        "projection_as_of_end": as_of_end,
        "projection_target_start": ws_dt,
        "projection_target_end": we_dt,
        "current_start": ws_dt,
        "current_end": we_dt,
        "delivery_terminal_order_statuses": list(
            _DELIVERY_TERMINAL_ORDER_STATUSES
        ),
        "delivery_terminal_shipment_statuses": list(
            _DELIVERY_TERMINAL_SHIPMENT_STATUSES
        ),
        "delivered_action_code": _TRACK_ACTION_CODE_DELIVERED,
        "overseas_action_code": _TRACK_ACTION_CODE_OVERSEAS,
        "returned_to_seller_action_code": _TRACK_ACTION_CODE_RETURNED_TO_SELLER,
    }

    sales_rows = sess.execute(_SQL_ROI_SALES_DAILY, common).mappings().all()
    ad_rows = (
        sess.execute(
            _SQL_ROI_AD_DAILY,
            {
                "selected_pks": selected_pks,
                "selected_seller_ids": seller_ids,
                "ad_start": ad_start,
                "ad_end": ad_end,
            },
        )
        .mappings()
        .all()
    )
    full_loss_rows = (
        sess.execute(_SQL_ROI_PROJECTION_DAILY, projection_params)
        .mappings()
        .all()
    )

    return _DailyFacts(
        usd_cny=usd_cny,
        usd_vnd=usd_vnd,
        unit_cost_by_spu={
            spu_pk: cost for spu_pk, (cost, _source) in cost_map.items()
        },
        fee_rate_by_spu={
            spu_pk: shop_fee[shop_pk].fee_rate
            for spu_pk, shop_pk in shop_by_spu.items()
        },
        sales_rows=tuple(sales_rows),
        ad_rows=tuple(ad_rows),
        full_loss_rows=tuple(full_loss_rows),
    )


def _daily_aggregates(facts: _DailyFacts) -> _DailyAggregates:
    """Aggregate the daily facts into per-day net profit and the four ROI.

    Every ratio follows the window ``totals`` rule: sum the numerators and the
    denominators over the day's SPUs first, then divide.  Averaging the
    per-SPU ratios would weigh a one-piece SPU like a hundred-piece one.
    ``cogs_kept`` is truncated per (SPU, day) before it is summed, so a single
    day matches the window value of that same day.
    """
    sales_by: dict[tuple[int, date], Mapping[str, Any]] = {
        (int(row["spu_pk"]), row["report_day"]): row
        for row in facts.sales_rows
    }
    spend_by: dict[tuple[int, date], Decimal] = defaultdict(Decimal)
    ad_gmv_by: dict[tuple[int, date], Decimal] = defaultdict(Decimal)
    ad_orders_by: dict[tuple[int, date], int] = defaultdict(int)
    for row in facts.ad_rows:
        key = (int(row["spu_pk"]), row["report_day"])
        spend_by[key] += Decimal(row["spend_usd"] or 0)
        ad_gmv_by[key] += Decimal(row["ad_gmv_usd"] or 0)
        ad_orders_by[key] += _row_int(row["ad_orders"])
    full_loss_by: dict[tuple[int, date], tuple[int, int]] = {}
    for row in facts.full_loss_rows:
        full_loss_by[(int(row["spu_pk"]), row["report_day"])] = (
            _row_int(row["full_loss_cancelled_qty"]),
            _row_int(row["strict_full_loss_qty"]),
        )

    profit_by_day: dict[date, Decimal] = defaultdict(Decimal)
    nc_prime_by_day: dict[date, Decimal] = defaultdict(Decimal)
    spend_cny_by_day: dict[date, Decimal] = defaultdict(Decimal)
    cogs_kept_by_day: dict[date, Decimal] = defaultdict(Decimal)
    ad_gmv_cny_by_day: dict[date, Decimal] = defaultdict(Decimal)
    max_ad_spend_by_day: dict[date, Decimal] = defaultdict(Decimal)
    for spu_pk, day in set(sales_by) | set(spend_by) | set(full_loss_by):
        # Undated facts remain in unbounded window totals, but cannot belong
        # to a daily profit/ROI bucket. Do not invent a day for those orders.
        if day is None:
            continue
        sales = sales_by.get((spu_pk, day), {})
        unit_cost = facts.unit_cost_by_spu.get(spu_pk, K1_DEFAULT_CNY)
        fee_rate = facts.fee_rate_by_spu[spu_pk]
        cancelled_qty, strict_full_loss_qty = full_loss_by.get(
            (spu_pk, day), (0, 0)
        )
        output = calculate(
            FormulaInput(
                spend_usd=spend_by.get((spu_pk, day), Decimal(0)),
                ad_gmv_usd=ad_gmv_by.get((spu_pk, day), Decimal(0)),
                ad_orders=ad_orders_by.get((spu_pk, day), 0),
                order_count=_row_int(sales.get("order_count")),
                cancelled_orders=0,
                domestic_cancelled_orders=0,
                overseas_cancelled_orders=0,
                units_sold=_row_int(sales.get("units_sold")),
                strict_full_loss_cancelled_qty=cancelled_qty,
                strict_full_loss_qty=strict_full_loss_qty,
                strict_full_loss_order_count=0,
                refund_order_count=0,
                refund_only_qty=0,
                refund_return_qty=0,
                sales_vnd=Decimal(sales.get("sales_vnd") or 0),
                settled_net_vnd=Decimal(sales.get("settled_net_vnd") or 0),
                settled_sales_vnd=Decimal(
                    sales.get("settled_sales_vnd") or 0
                ),
                unsettled_sales_vnd=Decimal(
                    sales.get("unsettled_sales_vnd") or 0
                ),
                confirmed_unsettled_refund_vnd=Decimal(
                    sales.get("confirmed_unsettled_refund_vnd") or 0
                ),
                refund_only_vnd=Decimal(0),
                refund_return_vnd=Decimal(0),
                refund_cancelled_vnd=Decimal(0),
                cancelled_sales_vnd=Decimal(0),
                unit_cost_cny=unit_cost,
                usd_cny=facts.usd_cny,
                usd_vnd=facts.usd_vnd,
                unsettled_fee_rate=fee_rate,
            )
        )
        profit_by_day[day] += output.net_profit_cny
        nc_prime_by_day[day] += (
            output.net_revenue_cny - output.strict_full_loss_cost_cny
        )
        spend_cny_by_day[day] += output.spend_cny
        cogs_kept_by_day[day] += output.cogs_kept_cny
        ad_gmv_cny_by_day[day] += output.ad_gmv_cny
        max_ad_spend_by_day[day] += output.ad_system_max_ad_spend_cny

    components_by_day: dict[date, DailyRoiComponents] = {}
    roi_by_day: list[DailyRoi] = []
    for day in sorted(profit_by_day):
        spend_cny = spend_cny_by_day[day]
        nc_prime = nc_prime_by_day[day]
        cogs_kept = cogs_kept_by_day[day]
        ad_gmv_cny = ad_gmv_cny_by_day[day]
        max_ad_spend = max_ad_spend_by_day[day]
        (
            roi_real,
            roi_breakeven,
            ad_system_actual_roi,
            ad_system_breakeven_roi,
        ) = daily_roi_ratios(
            nc_prime_cny=nc_prime,
            spend_cny=spend_cny,
            cogs_kept_cny=cogs_kept,
            ad_gmv_cny=ad_gmv_cny,
            ad_max_spend_cny=max_ad_spend,
        )
        components_by_day[day] = DailyRoiComponents(
            day=day,
            nc_prime_cny=nc_prime,
            spend_cny=spend_cny,
            cogs_kept_cny=cogs_kept,
            ad_gmv_cny=ad_gmv_cny,
            ad_max_spend_cny=max_ad_spend,
        )
        roi_by_day.append(
            DailyRoi(
                day=day,
                roi_real=roi_real,
                roi_breakeven=roi_breakeven,
                ad_system_actual_roi=ad_system_actual_roi,
                ad_system_breakeven_roi=ad_system_breakeven_roi,
            )
        )

    return _DailyAggregates(
        profit_by_day=dict(profit_by_day),
        roi_by_day=tuple(roi_by_day),
        components_by_day=components_by_day,
    )


def _daily_profit_rows(aggregates: _DailyAggregates) -> tuple[DailyNetProfit, ...]:
    """The daily net profit rows of one aggregation, in day order."""
    return tuple(
        DailyNetProfit(day=day, net_profit_cny=aggregates.profit_by_day[day])
        for day in sorted(aggregates.profit_by_day)
    )


def _read_daily_profit_and_roi(
    sess: Session, *, scope: ProfitScope, calculated_at: datetime
) -> DailyProfitAndRoi:
    """One daily facts fetch and one formula pass for both daily products.

    Only days with fact rows are returned; the caller fills the gaps.
    """
    facts = _read_daily_facts(sess, scope=scope, calculated_at=calculated_at)
    if facts is None:
        return DailyProfitAndRoi(net_profit=(), roi=())
    aggregates = _daily_aggregates(facts)
    return DailyProfitAndRoi(
        net_profit=_daily_profit_rows(aggregates),
        roi=aggregates.roi_by_day,
        components=tuple(
            aggregates.components_by_day[day]
            for day in sorted(aggregates.components_by_day)
        ),
    )


def _read_daily_net_profit(
    sess: Session, *, scope: ProfitScope, calculated_at: datetime
) -> tuple[DailyNetProfit, ...]:
    """Daily net profit by order-day attribution using the canonical v10 formula.

    The daily ROI reads the same facts through the same formula call, so the
    daily net profit and the daily ROI can never drift apart.
    """
    return _read_daily_profit_and_roi(
        sess, scope=scope, calculated_at=calculated_at
    ).net_profit


def _read_daily_roi(
    sess: Session, *, scope: ProfitScope, calculated_at: datetime
) -> tuple[DailyRoi, ...]:
    """The four daily ROI ratios, from the same facts as the daily net profit."""
    return _read_daily_profit_and_roi(
        sess, scope=scope, calculated_at=calculated_at
    ).roi

# ═════════════════════════════════════════════════════════════════════
# 日维度事实读取（cockpit 日预聚合表的取数侧）
#
# 引擎仍然是公式的唯一所有者：这里只输出可加总的原生事实（日维度），
# 读取侧把同一 SPU 的日事实求和后仍调用本模块的 calculate()。
# ═════════════════════════════════════════════════════════════════════


def _scope_reporting_timezone(sess: Session, scope: ProfitScope) -> tzinfo:
    """Share one Vietnam calendar across single-shop and cross-shop readers."""
    return _shop_reporting_timezone(sess, shop_pk=scope.shop_pk)


def _daily_scope_catalog(
    sess: Session, scope: ProfitScope
) -> list[Mapping[str, Any]]:
    """Read the same authorized catalog the window path reads for one scope."""

    query = selected_spu_query(
        selection=scope.effective_selection,
        shop_pk=scope.shop_pk,
        catalog_search=None,
        active_only=not scope.include_inactive,
    )
    return list(sess.execute(query.statement, query.params).mappings())


def _wide_scope_catalog(
    sess: Session, scope: ProfitScope
) -> list[Mapping[str, Any]]:
    """Read the wide (大盘) catalog of one scope: no directory filter.

    Same shop and same authorization as the listing catalog, but every
    catalog filter (status, spu_ids, focused membership, search text) is
    dropped.  The window totals use exactly this set, so the daily facts
    of a scope must be able to cover it.
    """

    query = wide_spu_query(shop_pk=scope.shop_pk, only_spu_pk=None)
    return list(sess.execute(query.statement, query.params).mappings())


def read_wide_catalog(
    sess: Session, *, shop_pk: int | None
) -> tuple[Mapping[str, Any], ...]:
    """The wide (大盘) catalog of one shop scope, for readers that need it.

    Authorization is a security boundary, not a catalog filter, so it
    constrains this set exactly as it constrains the listing set.
    """

    query = wide_spu_query(shop_pk=shop_pk, only_spu_pk=None)
    return tuple(sess.execute(query.statement, query.params).mappings())


def read_daily_scope_catalog(
    sess: Session, *, scope: ProfitScope
) -> tuple[Mapping[str, Any], ...]:
    """The listing catalog the daily read uses for one scope."""

    return tuple(_daily_scope_catalog(sess, scope))


def _counting_scope_pks(sess: Session, scope: ProfitScope) -> list[int]:
    """Read the SPU set the scope-level counts are defined over.

    Every SPU of the scope's shop(s) regardless of the catalog status: the
    non-active SPUs carry real orders, and a day pre-aggregation job cannot
    know the query window's row set in advance.  The selection relation of
    the scope still applies, so an exact or focused scope counts only its
    own SPUs.
    """

    query = selected_spu_query(
        selection=scope.effective_selection,
        shop_pk=scope.shop_pk,
        catalog_search=None,
        active_only=False,
    )
    return [
        int(cat["spu_pk"])
        for cat in sess.execute(query.statement, query.params).mappings()
    ]


def _daily_projection_params(
    *,
    selected_pks: list[int],
    reporting_tz: tzinfo,
    ws_dt: datetime | None,
    we_dt: datetime | None,
    body_ws_dt: datetime | None,
    body_we_dt: datetime | None,
    calculated_at: datetime,
) -> dict[str, Any]:
    """Build the projection parameters the daily facts and counts share.

    The current window, the projection sample and the projection target are
    the ones the window path derives, so both paths classify the same orders.
    The body window bounds the orders the projection chain even looks at: the
    window path reads every order of the selected SPUs and marks the current
    ones, the daily path reads only the current ones.  Both select the same
    current-window orders.
    """

    st0, st1 = _CASE_COMPLETED_STATUSES
    projection_policy = ProjectionPolicy(lookback_days=30)
    projection_window = projection_policy.window(calculated_at, reporting_tz)
    sample_start, sample_end = _window_dates(
        projection_window.sample_start,
        projection_window.sample_end,
        reporting_tz,
    )
    _, as_of_end = _window_dates(
        projection_window.as_of, projection_window.as_of, reporting_tz
    )
    return {
        "selected_pks": selected_pks,
        "paid_statuses": list(PAID_SALES_ORDER_STATUSES),
        "st0": st0,
        "st1": st1,
        "ws": body_ws_dt,
        "we": body_we_dt,
        "reporting_timezone": getattr(reporting_tz, "key", "UTC"),
        "projection_sample_start": sample_start,
        "projection_sample_end": sample_end,
        "projection_as_of_end": as_of_end,
        "projection_target_start": ws_dt,
        "projection_target_end": we_dt,
        "current_start": ws_dt,
        "current_end": we_dt,
        "delivery_terminal_order_statuses": list(
            _DELIVERY_TERMINAL_ORDER_STATUSES
        ),
        "delivery_terminal_shipment_statuses": list(
            _DELIVERY_TERMINAL_SHIPMENT_STATUSES
        ),
        "delivered_action_code": _TRACK_ACTION_CODE_DELIVERED,
        "overseas_action_code": _TRACK_ACTION_CODE_OVERSEAS,
        "returned_to_seller_action_code": _TRACK_ACTION_CODE_RETURNED_TO_SELLER,
    }


def _read_spu_daily_facts(
    sess: Session,
    *,
    scope: ProfitScope,
    calculated_at: datetime,
    wide: bool = False,
    catalog: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[SpuDailyFacts, ...]:
    """Read the additive facts of one scope, split by (shop, SPU, day).

    The catalog selection, the window bounds, the ad window and the projection
    policy are the ones the window path uses, so one scope yields the same
    days on both paths.  Every amount keeps its native currency and every
    count stays an integer: no CNY conversion and no formula output happens
    here.

    wide=True swaps the listing catalog for the wide (大盘) catalog: same
    shop and same authorization, but no directory filter.  The window
    totals are summed over that wide set, so a pre-aggregation job must
    read the wide set or its totals would miss the non-active SPUs that
    still carry orders.

    Orders without an order_time and without a paid_at have no attributable
    day and are left out; they can only appear in a window that is unbounded
    on both sides.
    """

    reporting_tz = _scope_reporting_timezone(sess, scope)
    ws_dt, we_dt = _window_dates(scope.start_date, scope.end_date, reporting_tz)
    if catalog is None:
        catalog = (
            _wide_scope_catalog(sess, scope)
            if wide
            else _daily_scope_catalog(sess, scope)
        )
    selected_pks = [int(cat["spu_pk"]) for cat in catalog]
    if not selected_pks:
        return ()
    shop_by_spu = {int(cat["spu_pk"]): int(cat["shop_pk"]) for cat in catalog}
    seller_ids = sorted(
        {str(cat["shop_id"]) for cat in catalog if cat.get("shop_id")}
    )
    ad_start, ad_end = _ad_window_dates(scope.start_date, scope.end_date)
    common = {
        "selected_pks": selected_pks,
        "paid_statuses": list(PAID_SALES_ORDER_STATUSES),
        "st0": _CASE_COMPLETED_STATUSES[0],
        "st1": _CASE_COMPLETED_STATUSES[1],
        "ws": ws_dt,
        "we": we_dt,
        "reporting_timezone": getattr(reporting_tz, "key", "UTC"),
    }
    projection_params = _daily_projection_params(
        selected_pks=selected_pks,
        reporting_tz=reporting_tz,
        ws_dt=ws_dt,
        we_dt=we_dt,
        body_ws_dt=ws_dt,
        body_we_dt=we_dt,
        calculated_at=calculated_at,
    )
    facts = _query_reader.read_batch(
        sess,
        {
            "ads": ReadQuery(
                _SQL_ROI_AD_DAILY,
                {
                    "selected_pks": selected_pks,
                    "selected_seller_ids": seller_ids,
                    "ad_start": ad_start,
                    "ad_end": ad_end,
                },
            ),
            "sales": ReadQuery(_SQL_ROI_SALES_DAILY, common),
            "row_status": ReadQuery(
                _SQL_ROI_ROW_STATUS_DAILY,
                {**common, "ac": _TRACK_ACTION_CODE_OVERSEAS},
            ),
            "refunds": ReadQuery(_SQL_ROI_REFUNDS_DAILY, common),
            "projection": ReadQuery(_SQL_ROI_PROJECTION_DAILY, projection_params),
        },
    )
    ads_by = {
        (int(row["spu_pk"]), row["report_day"]): row
        for row in facts.get("ads", [])
    }
    sales_by = {
        (int(row["spu_pk"]), row["report_day"]): row
        for row in facts.get("sales", [])
    }
    row_status_by = {
        (int(row["spu_pk"]), row["report_day"]): row
        for row in facts.get("row_status", [])
    }
    refunds_by = {
        (int(row["spu_pk"]), row["report_day"]): row
        for row in facts.get("refunds", [])
    }
    full_loss_by = {
        (int(row["spu_pk"]), row["report_day"]): row
        for row in facts.get("projection", [])
    }
    rows: list[SpuDailyFacts] = []
    daily_keys = (
        set(ads_by)
        | set(sales_by)
        | set(row_status_by)
        | set(refunds_by)
        | set(full_loss_by)
    )
    for spu_pk, day in sorted(key for key in daily_keys if key[1] is not None):
        ad = ads_by.get((spu_pk, day), {})
        sales = sales_by.get((spu_pk, day), {})
        row_status = row_status_by.get((spu_pk, day), {})
        refund = refunds_by.get((spu_pk, day), {})
        full_loss = full_loss_by.get((spu_pk, day), {})
        rows.append(
            SpuDailyFacts(
                shop_pk=shop_by_spu[spu_pk],
                spu_pk=spu_pk,
                report_day=day,
                spend_usd=Decimal(ad.get("spend_usd") or 0),
                ad_gmv_usd=Decimal(ad.get("ad_gmv_usd") or 0),
                ad_orders=_row_int(ad.get("ad_orders")),
                order_count=_row_int(sales.get("order_count")),
                settled_order_count=_row_int(sales.get("settled_order_count")),
                cancelled_orders=_row_int(
                    row_status.get("cancelled_order_count")
                ),
                domestic_cancelled_orders=_row_int(
                    row_status.get("domestic_cancelled_order_count")
                ),
                overseas_cancelled_orders=_row_int(
                    row_status.get("overseas_cancelled_order_count")
                ),
                units_sold=_row_int(sales.get("units_sold")),
                strict_full_loss_cancelled_qty=_row_int(
                    full_loss.get("full_loss_cancelled_qty")
                ),
                strict_full_loss_qty=_row_int(
                    full_loss.get("current_strict_full_loss_qty")
                ),
                strict_full_loss_order_count=_row_int(
                    full_loss.get("current_strict_full_loss_order_count")
                ),
                refund_order_count=_row_int(row_status.get("refund_order_count")),
                refund_only_qty=_row_int(refund.get("refund_only_qty")),
                refund_return_qty=_row_int(refund.get("refund_return_qty")),
                refund_cancelled_qty=_row_int(refund.get("refund_cancelled_qty")),
                refund_cancelled_missing_lines=_row_int(
                    refund.get("refund_cancelled_missing_lines")
                ),
                sales_vnd=Decimal(sales.get("sales_vnd") or 0),
                settled_net_vnd=Decimal(sales.get("settled_net_vnd") or 0),
                settled_sales_vnd=Decimal(sales.get("settled_sales_vnd") or 0),
                unsettled_sales_vnd=Decimal(
                    sales.get("unsettled_sales_vnd") or 0
                ),
                confirmed_unsettled_refund_vnd=Decimal(
                    sales.get("confirmed_unsettled_refund_vnd") or 0
                ),
                refund_only_vnd=Decimal(refund.get("refund_only_amount") or 0),
                refund_return_vnd=Decimal(
                    refund.get("refund_return_amount") or 0
                ),
                refund_cancelled_vnd=Decimal(
                    refund.get("refund_cancelled_amount") or 0
                ),
                cancelled_sales_vnd=Decimal(
                    row_status.get("cancelled_sales") or 0
                ),
                has_ad_facts=(spu_pk, day) in ads_by,
                has_sales_facts=(spu_pk, day) in sales_by,
                has_row_status_facts=(spu_pk, day) in row_status_by,
                has_refund_facts=(spu_pk, day) in refunds_by,
            )
        )
    return tuple(rows)


def _read_shop_daily_scope_counts(
    sess: Session, *, scope: ProfitScope, calculated_at: datetime
) -> tuple[ShopDailyScopeCounts, ...]:
    """Read the scope-level distinct counts of one scope, split by (shop, day).

    The counts follow the window path's own definition: every SPU of the
    scope's shop(s) regardless of the catalog status, not the subset of SPUs
    that produced a row.  The daily counts therefore do not depend on the
    query window's row set and add up across the days of a window.
    """

    reporting_tz = _scope_reporting_timezone(sess, scope)
    ws_dt, we_dt = _window_dates(scope.start_date, scope.end_date, reporting_tz)
    counting_pks = _counting_scope_pks(sess, scope)
    if not counting_pks:
        return ()

    common = {
        "paid_statuses": list(PAID_SALES_ORDER_STATUSES),
        "st0": _CASE_COMPLETED_STATUSES[0],
        "st1": _CASE_COMPLETED_STATUSES[1],
        "ws": ws_dt,
        "we": we_dt,
        "reporting_timezone": getattr(reporting_tz, "key", "UTC"),
    }
    scope_params = {**common, "pks": counting_pks, "ac": _TRACK_ACTION_CODE_OVERSEAS}
    projection_params = _daily_projection_params(
        selected_pks=counting_pks,
        reporting_tz=reporting_tz,
        ws_dt=ws_dt,
        we_dt=we_dt,
        body_ws_dt=ws_dt,
        body_we_dt=we_dt,
        calculated_at=calculated_at,
    )
    facts = _query_reader.read_batch(
        sess,
        {
            "orders": ReadQuery(_SQL_ROI_ORDER_SCOPE_DAILY, scope_params),
            "refunds": ReadQuery(_SQL_ROI_REFUND_SCOPE_DAILY, scope_params),
            "projection": ReadQuery(
                _SQL_ROI_PROJECTION_SCOPE_COUNTS_DAILY, projection_params
            ),
        },
    )
    buckets: dict[tuple[int, date], dict[str, Any]] = {}
    for row in facts.get("orders", []):
        key = (int(row["shop_pk"]), row["report_day"])
        bucket = buckets.setdefault(key, {})
        bucket["order_count"] = _row_int(row["order_count"])
        bucket["cancelled_order_count"] = _row_int(
            row["cancelled_order_count"]
        )
        bucket["domestic_cancelled_order_count"] = _row_int(
            row["domestic_cancelled_order_count"]
        )
        bucket["overseas_cancelled_order_count"] = _row_int(
            row["overseas_cancelled_order_count"]
        )
        bucket["gmv_vnd"] = Decimal(row["gmv_vnd"] or 0)
    for row in facts.get("refunds", []):
        key = (int(row["shop_pk"]), row["report_day"])
        buckets.setdefault(key, {})["refund_order_count"] = _row_int(
            row["refund_order_count"]
        )
    for row in facts.get("projection", []):
        key = (int(row["shop_pk"]), row["report_day"])
        buckets.setdefault(key, {})[
            "current_strict_full_loss_order_count"
        ] = _row_int(row["current_strict_full_loss_order_count"])
    rows: list[ShopDailyScopeCounts] = []
    for shop_pk, day in sorted(key for key in buckets if key[1] is not None):
        bucket = buckets[(shop_pk, day)]
        rows.append(
            ShopDailyScopeCounts(
                shop_pk=shop_pk,
                report_day=day,
                order_count=_row_int(bucket.get("order_count")),
                cancelled_order_count=_row_int(
                    bucket.get("cancelled_order_count")
                ),
                domestic_cancelled_order_count=_row_int(
                    bucket.get("domestic_cancelled_order_count")
                ),
                overseas_cancelled_order_count=_row_int(
                    bucket.get("overseas_cancelled_order_count")
                ),
                refund_order_count=_row_int(bucket.get("refund_order_count")),
                current_strict_full_loss_order_count=_row_int(
                    bucket.get("current_strict_full_loss_order_count")
                ),
                gmv_vnd=Decimal(bucket.get("gmv_vnd") or 0),
            )
        )
    return tuple(rows)


def _read_formula_constants(
    sess: Session,
    *,
    scope: ProfitScope,
    calculated_at: datetime,
    wide: bool = False,
    catalog: Sequence[Mapping[str, Any]] | None = None,
) -> FormulaConstants:
    """Resolve the per-SPU formula constants of one scope with the engine's own code.

    The unit cost comes from the shared purchase-price resolver, the fee rate
    from the shared shop-fee resolver and the FX rates from the shared FX
    snapshot, so a later read side never re-implements any of them.
    """

    fx_basis = _resolve_fx_basis(sess)
    if catalog is None:
        catalog = (
            _wide_scope_catalog(sess, scope)
            if wide
            else _daily_scope_catalog(sess, scope)
        )
    selected_pks = [int(cat["spu_pk"]) for cat in catalog]
    if not selected_pks:
        return FormulaConstants(fx=fx_basis, by_spu=())
    cost_map = _resolve_costs_batch(sess, selected_pks)
    estimates = _load_shop_fee_estimates(sess)
    fresh_before = (
        calculated_at.astimezone(REPORTING_TIMEZONE).date()
        - timedelta(days=MAX_ESTIMATE_AGE_DAYS)
    )
    fee_by_shop: dict[int, ShopFeeRateEntry] = {}
    entries: list[SpuFormulaConstants] = []
    for cat in catalog:
        spu_pk = int(cat["spu_pk"])
        shop_pk = int(cat["shop_pk"])
        unit_cost, cost_source = cost_map.get(
            spu_pk, (K1_DEFAULT_CNY, "DEFAULT_K1")
        )
        fee_entry = fee_by_shop.get(shop_pk)
        if fee_entry is None:
            fee_entry = _resolve_shop_fee(
                shop_pk,
                shop_name=cat["shop_name"],
                estimates=estimates,
                fresh_before=fresh_before,
            )
            fee_by_shop[shop_pk] = fee_entry
        entries.append(
            SpuFormulaConstants(
                spu_pk=spu_pk,
                shop_pk=shop_pk,
                unit_cost_cny=unit_cost,
                cost_source=cost_source,
                unsettled_fee_rate=fee_entry.fee_rate,
                fee_source=fee_entry.source,
            )
        )
    return FormulaConstants(fx=fx_basis, by_spu=tuple(entries))
