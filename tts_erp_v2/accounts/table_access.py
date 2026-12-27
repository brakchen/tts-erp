"""通用查表权限。仅登记可复用业务页面的表、可读字段和固定行条件。"""

from __future__ import annotations

from dataclasses import dataclass

from tts_erp_v2.access import AccessGrant, Role, required_role
from tts_erp_v2.accounts.route_pages import required_pages
from tts_erp_v2.commerce.shop_access import authorized_shop_clause


@dataclass(frozen=True)
class TableRule:
    route: str
    columns: frozenset[str]
    row_filter: str


# WHERE 片段仅由源码中的表名和固定条件组成，不接受用户输入。
_SHOP_AUTH = authorized_shop_clause("s")
_VISIBLE_SHOP = f"shop_pk IN (SELECT s.id FROM commerce.shops s WHERE {_SHOP_AUTH})"
_VISIBLE_PRODUCT = (
    f"spu_pk IN (SELECT id FROM commerce.products_spu WHERE {_VISIBLE_SHOP})"
)
_TIKTOK = f"s.platform = 'tiktok' AND {_SHOP_AUTH}"
_ACCOUNTS = "/v2/commerce/channel-accounts"

# 必须精确匹配 (schema, table)。不能按 schema、名称前缀或 API 档位推断页面。
TABLE_RULES: dict[tuple[str, str], TableRule] = {
    ("commerce", "shops"): TableRule(
        _ACCOUNTS,
        frozenset(
            {
                "id",
                "platform",
                "shop_id",
                "account_name",
                "shop_alias",
                "region",
                "seller_type",
                "status",
                "synced_at",
                "opened_date",
                "service_id",
                "shop_code",
                "discovered_at",
            }
        ),
        authorized_shop_clause(),
    ),
    ("commerce", "products_spu"): TableRule(
        "/v2/commerce/channel-products",
        frozenset(
            {
                "id",
                "shop_pk",
                "spu_id",
                "title",
                "status",
                "source_created_at",
                "source_updated_at",
                "main_image_url",
            }
        ),
        _VISIBLE_SHOP,
    ),
    ("commerce", "products_sku"): TableRule(
        "/v2/commerce/channel-products/{spu_pk}/variants",
        frozenset({"id", "spu_pk", "sku_id", "seller_sku", "variant_name"}),
        _VISIBLE_PRODUCT,
    ),
    ("procurement", "manual_product_costs"): TableRule(
        "/v2/reporting/purchase-prices",
        frozenset(
            {
                "id",
                "spu_pk",
                "unit_cost",
                "currency",
                "valid_from",
                "valid_to",
                "note",
                "created_at",
            }
        ),
        _VISIBLE_PRODUCT,
    ),
    ("reporting", "focused_spus"): TableRule(
        "/v2/reporting/focused-spus/{shop_pk}",
        frozenset({"shop_pk", "spu_id", "created_at", "updated_at"}),
        f"{_VISIBLE_SHOP} AND active IS TRUE AND EXISTS ("
        "SELECT 1 FROM commerce.products_spu cp "
        "WHERE cp.shop_pk = reporting.focused_spus.shop_pk "
        "AND cp.spu_id = reporting.focused_spus.spu_id)",
    ),
    ("plugin", "ad_daily"): TableRule(
        "/v2/reporting/ad-daily",
        frozenset(
            {
                "id",
                "seller_id",
                "advertiser_id",
                "campaign_id",
                "product_id",
                "endpoint",
                "day",
                "mixed_real_cost",
                "onsite_roi2_shopping_sku",
                "onsite_roi2_shopping_value",
                "onsite_mixed_real_roi2_shopping",
                "created_at",
                "updated_at",
            }
        ),
        "TRUE",  # 与广告日报一致，包含所有 seller。
    ),
    ("plugin", "intercepted_requests"): TableRule(
        "/v2/intercept/requests",
        frozenset(
            {
                "method",
                "endpoint_host",
                "response_status",
                "duration_ms",
                "is_whitelisted",
                "seller_id",
                "captured_at",
            }
        ),
        "(seller_id IS NULL OR seller_id IN "
        f"(SELECT s.shop_id FROM commerce.shops s WHERE {_TIKTOK}))",
    ),
    ("analytics", "bi_shop_daily"): TableRule(
        "/v2/bi/cockpit",
        frozenset(
            {
                "shop_pk",
                "report_day",
                "gmv_vnd",
                "order_count",
                "ad_spend_usd",
                "net_profit_cny",
                "calculated_at",
            }
        ),
        _VISIBLE_SHOP,
    ),
    ("analytics", "bi_scope_daily"): TableRule(
        "/v2/bi/cockpit",
        frozenset(
            {
                "shop_pk",
                "report_day",
                "order_count",
                "cancelled_order_count",
                "refund_order_count",
                "gmv_vnd",
                "calculated_at",
            }
        ),
        _VISIBLE_SHOP,
    ),
    ("finance_next", "component_types"): TableRule(
        "/v2/finance/components",
        frozenset({"component_code", "label_zh", "category", "amount_role"}),
        f"EXISTS (SELECT 1 FROM commerce.shops s WHERE {_TIKTOK})",
    ),
    ("finance_next", "payouts"): TableRule(
        "/v2/finance/payouts",
        frozenset(
            {
                "shop_pk",
                "external_payout_id",
                "paid_at",
                "status",
                "amount",
                "currency",
                "settlement_amount",
                "settlement_currency",
                "revision",
            }
        ),
        f"shop_pk IN (SELECT s.id FROM commerce.shops s WHERE {_TIKTOK}) "
        "AND published_at <= transaction_timestamp() AND NOT EXISTS ("
        "SELECT 1 FROM finance_next.payouts p "
        "WHERE p.shop_pk = finance_next.payouts.shop_pk "
        "AND p.external_payout_id = finance_next.payouts.external_payout_id "
        "AND p.published_at <= transaction_timestamp() "
        "AND p.revision > finance_next.payouts.revision)",
    ),
}


def is_table_admin(grant: AccessGrant) -> bool:
    """管理员 Key 或内置 admin 角色。仅具备高 API 档位的自定义角色仍受页面限制。"""
    if grant.role is not Role.ADMIN:
        return False
    if grant.user is None:
        return grant.auth_method == "bearer"
    return grant.user.is_builtin_admin


def can_read_table(grant: AccessGrant, schema: str, table: str) -> bool:
    """在全局敏感表排除之外，检查该身份能否读取指定业务表。"""
    if is_table_admin(grant):
        return True
    rule = TABLE_RULES.get((schema, table))
    if not rule or not grant.user:
        return False
    tier = required_role("GET", rule.route)
    pages = required_pages("GET", rule.route)
    # 路由撤销页面映射时，不把业务表变成公开表。
    return (
        tier is not None
        and grant.allows(tier)
        and not grant.user.pages.isdisjoint(pages)
    )


def row_filter(grant: AccessGrant, schema: str, table: str) -> str | None:
    """仅供已通过 can_read_table 的查询使用，列表、计数与游标复用同一条件。"""
    if is_table_admin(grant):
        return None
    if (schema, table) == ("commerce", "shops") and grant.user:
        management = required_pages("GET", _ACCOUNTS, {"view": "management"})
        if not grant.user.pages.isdisjoint(management):
            return None
    return TABLE_RULES[schema, table].row_filter
