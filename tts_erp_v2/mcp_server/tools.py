"""Read-only MCP tool definitions for the tts-erp v2 API.

Each closure wraps one GET endpoint. Business formulas, date-window rules,
thresholds and permissions stay on the backend; tools only forward explicit
parameters and return the response text unchanged (apart from truncation).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from mcp.server.mcpserver.exceptions import ToolError

from tts_erp_v2.mcp_server.client import ErpError, ErpReader


async def _get(
    client: ErpReader, path: str, params: dict[str, Any] | None = None
) -> str:
    try:
        return await client.get(path, params)
    except ErpError as exc:
        raise ToolError(str(exc)) from exc


def build_tools(client: ErpReader) -> list[Callable[..., Any]]:
    """Build the tool callables bound to one ERP client."""

    async def get_llm_context(output_format: str = "md") -> str:
        """查业务口径和可见表结构。output_format 可选 md 或 json。"""
        return await _get(client, "/v2/llm-context", {"format": output_format})

    async def list_shops(
        platform: str | None = None,
        q: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> str:
        """按平台店铺号、名称、别名或店铺编码搜索。返回的 id 即内部 shop_pk。"""
        return await _get(
            client,
            "/v2/commerce/channel-accounts",
            {"platform": platform, "q": q, "limit": limit, "offset": offset},
        )

    async def spu_roi(
        shop_pk: int | None = None,
        scope: str | None = None,
        w_start: str | None = None,
        w_end: str | None = None,
        q: str | None = None,
        spu_ids: str | None = None,
        sort: str | None = None,
        order: str | None = None,
        profit_basis: str = "model",
        listed_only: bool | None = None,
        delisted_only: bool | None = None,
        ad_delivery: str | None = None,
        view: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> str:
        """查 SPU 盈利和 ROI。单店传 shop_pk，跨店传 scope=all 并省略 shop_pk。
        日期用 YYYY-MM-DD，view 仅支持 overview。单店全量查询可用 spu_ids 筛选明细，
        填逗号分隔的 spu_id，与 q 互斥。model_projection 仅适用于 scope=focused。
        """
        return await _get(
            client,
            "/v2/analytics/spu-roi",
            {
                "shop_pk": shop_pk,
                "scope": scope,
                "w_start": w_start,
                "w_end": w_end,
                "q": q,
                "spu_ids": spu_ids,
                "sort": sort,
                "order": order,
                "report_version": "2",
                "profit_basis": profit_basis,
                "listed_only": listed_only,
                "delisted_only": delisted_only,
                "ad_delivery": ad_delivery,
                "view": view,
                "limit": limit,
                "offset": offset,
            },
        )

    async def business_cockpit(
        shop_pk: int | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> str:
        """查经营汇总、每日趋势和店铺拆分。省略 shop_pk 查全部店铺，日期用 YYYY-MM-DD。"""
        return await _get(
            client,
            "/v2/bi/cockpit",
            {
                "shop_pk": shop_pk,
                "start_date": start_date,
                "end_date": end_date,
            },
        )

    async def ad_daily(
        seller_id: str | None = None,
        advertiser_id: str | None = None,
        endpoint: str | None = None,
        day_from: str | None = None,
        day_to: str | None = None,
        q: str | None = None,
        sort: str | None = None,
        order: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        """查广告日明细。q 匹配广告系列或商品 ID，日期用 YYYY-MM-DD。"""
        return await _get(
            client,
            "/v2/reporting/ad-daily",
            {
                "seller_id": seller_id,
                "advertiser_id": advertiser_id,
                "endpoint": endpoint,
                "day_from": day_from,
                "day_to": day_to,
                "q": q,
                "sort": sort,
                "order": order,
                "limit": limit,
                "offset": offset,
            },
        )

    async def ad_daily_options() -> str:
        """查广告筛选项和可用日期范围。"""
        return await _get(client, "/v2/reporting/ad-daily/options")

    async def list_orders(
        shop_pk: int | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> str:
        """按店铺和状态列出销售订单，返回的 id 即 order_pk。"""
        return await _get(
            client,
            "/v2/commerce/sales-orders",
            {
                "shop_pk": shop_pk,
                "status": status,
                "limit": limit,
                "offset": offset,
            },
        )

    async def get_order(order_pk: int) -> str:
        """查销售订单详情。"""
        return await _get(client, f"/v2/commerce/sales-orders/{order_pk}")

    async def get_order_lines(order_pk: int) -> str:
        """查订单内的商品明细。"""
        return await _get(client, f"/v2/commerce/sales-orders/{order_pk}/lines")

    async def list_products(
        shop_pk: int | None = None,
        status: str | None = None,
        q: str | None = None,
        has_orders: bool | None = None,
        missing_purchase_cost: bool | None = None,
        sort: str | None = None,
        order: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> str:
        """按 spu_id 或标题检索商品。返回的 id 即内部 spu_pk。"""
        return await _get(
            client,
            "/v2/commerce/channel-products",
            {
                "shop_pk": shop_pk,
                "status": status,
                "q": q,
                "has_orders": has_orders,
                "missing_purchase_cost": missing_purchase_cost,
                "sort": sort,
                "order": order,
                "limit": limit,
                "offset": offset,
            },
        )

    async def get_product(spu_pk: int) -> str:
        """查 SPU 商品详情。"""
        return await _get(client, f"/v2/commerce/channel-products/{spu_pk}")

    async def get_product_variants(spu_pk: int) -> str:
        """查 SPU 下的 SKU 和规格。"""
        return await _get(client, f"/v2/commerce/channel-products/{spu_pk}/variants")

    async def missing_cost_products(
        shop_pk: int | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> str:
        """查缺少有效采购成本的在售 SPU。"""
        return await _get(
            client,
            "/v2/reporting/missing-cost-products",
            {"shop_pk": shop_pk, "limit": limit, "offset": offset},
        )

    async def list_purchase_prices(
        shop_pk: int | None = None,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        """按商品 ID 或标题查采购价提交记录。"""
        return await _get(
            client,
            "/v2/reporting/purchase-prices",
            {"shop_pk": shop_pk, "q": q, "limit": limit, "offset": offset},
        )

    async def focused_spus(
        shop_pk: int,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        """查单店关注的 SPU。"""
        return await _get(
            client,
            f"/v2/reporting/focused-spus/{shop_pk}",
            {"q": q, "limit": limit, "offset": offset},
        )

    async def after_sales_cases(
        shop_pk: int | None = None,
        case_type: str | None = None,
        status: str | None = None,
        spu_pk: int | None = None,
        handled: bool | None = None,
        reason_search: str | None = None,
        order_id_search: str | None = None,
        created_from: str | None = None,
        created_to: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        """查售后、退款或取消案件。创建时间用 ISO 8601。"""
        return await _get(
            client,
            "/v2/after-sales/cases",
            {
                "shopPk": shop_pk,
                "caseType": case_type,
                "status": status,
                "spuPk": spu_pk,
                "handled": handled,
                "reasonSearch": reason_search,
                "orderIdSearch": order_id_search,
                "createdFrom": created_from,
                "createdTo": created_to,
                "limit": limit,
                "offset": offset,
            },
        )

    async def sync_status() -> str:
        """查同步作业最近运行时间和滞后状态。"""
        return await _get(client, "/v2/sync/status")

    async def sync_freshness_overview() -> str:
        """查跨店数据新鲜度。"""
        return await _get(client, "/v2/sync/freshness-overview")

    async def sync_freshness(shop_pk: int) -> str:
        """查单店数据新鲜度。"""
        return await _get(client, "/v2/sync/freshness", {"shop_pk": shop_pk})

    async def list_database_tables(
        schema: str | None = None,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        """搜索可见表。schema 精确匹配，q 模糊匹配表名或全名。按 next_offset 翻页。"""
        return await _get(
            client,
            "/v2/db/tables",
            {"schema": schema, "q": q, "limit": limit, "offset": offset},
        )

    async def describe_database_table(
        schema: str, table: str, limit: int = 100, offset: int = 0
    ) -> str:
        """查可见列、类型、可空性和主键。按 next_offset 翻页。"""
        return await _get(
            client,
            f"/v2/db/tables/{quote(schema, safe='')}/{quote(table, safe='')}",
            {"limit": limit, "offset": offset},
        )

    async def query_database_table(
        schema: str,
        table: str,
        filters: dict[str, str] | None = None,
        order_by: str | None = None,
        order: str = "asc",
        limit: int = 100,
        offset: int = 0,
        cursor: str | None = None,
        include_total: bool = False,
    ) -> str:
        """按 filters 单表等值查询，每页最多 500 行。排序和分页单独传参。沿用筛选和排序时可将 next_cursor 传给 cursor，省略 offset。需要总数时设 include_total=true。"""
        params: dict[str, Any] = {
            key: value
            for key, value in (filters or {}).items()
            if key
            not in {"limit", "offset", "order_by", "order", "cursor", "include_total"}
        }
        params.update(
            {
                "order_by": order_by,
                "order": order,
                "limit": limit,
                "offset": offset,
                "cursor": cursor,
                "include_total": include_total,
            }
        )
        return await _get(
            client,
            f"/v2/db/query/{quote(schema, safe='')}/{quote(table, safe='')}",
            params,
        )

    return [
        get_llm_context,
        list_shops,
        spu_roi,
        business_cockpit,
        ad_daily,
        ad_daily_options,
        list_orders,
        get_order,
        get_order_lines,
        list_products,
        get_product,
        get_product_variants,
        missing_cost_products,
        list_purchase_prices,
        focused_spus,
        after_sales_cases,
        sync_status,
        sync_freshness_overview,
        sync_freshness,
        list_database_tables,
        describe_database_table,
        query_database_table,
    ]
