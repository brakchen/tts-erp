"""广告投放 SQL：当前投放状态与无链接兜底视图。"""


from __future__ import annotations


from sqlalchemy import text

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
