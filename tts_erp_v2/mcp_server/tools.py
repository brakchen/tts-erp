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
        """获取 tts-erp 系统说明、数据库表结构、业务口径与查询注意事项。

        调用具体数据查询前可先读一次，了解 shop_pk/spu_pk、金额字符串、越南结算日等约定。
        output_format: "md"（默认，Markdown 文本）或 "json"（含 sections 的 JSON）。
        """
        return await _get(client, "/v2/llm-context", {"format": output_format})

    async def list_shops(
        platform: str | None = None,
        q: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> str:
        """列出店铺（channel accounts），用于解析内部 shop_pk。

        多数查询接口只接受内部 shop_pk，而不是 TikTok 的 shop_id。
        platform: 例如 "tiktok"；q: 按 shop_id/店铺名/别名模糊搜索。
        返回 JSON 数组，每项含 id(即 shop_pk)、shop_id、account_name、shop_alias 等。
        """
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
        """查询 SPU 盈利/ROI 看板（GET /v2/analytics/spu-roi）。

        单店传 shop_pk；全部店铺传 scope="all" 且不要传 shop_pk。
        固定发送 report_version="2"；profit_basis 默认 "model"，返回 V15 模型预测净利润
        （人民币四位小数字符串）；"model_projection" 仅用于 scope="focused"。
        w_start/w_end: 日期窗口 YYYY-MM-DD。q: SPU 搜索。spu_ids: 逗号分隔内部 spu_pk。
        view 只接受 "overview"（默认）；through_yesterday 参数已于 2026-12-18 移除。
        金额均为字符串，请勿转浮点再自行计算财务口径。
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
        """查询经营驾驶舱聚合（GET /v2/bi/cockpit）。

        返回窗口汇总、每日趋势、店铺拆分与 Top SPU；窗口与利润口径由服务端计算。
        shop_pk 省略表示全部店铺；start_date/end_date 为 YYYY-MM-DD。
        """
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
        """查询广告日明细（GET /v2/reporting/ad-daily）。

        返回 source-shaped 广告日行及汇总；day_from/day_to 为 YYYY-MM-DD。
        q 对 campaign 与 product id 做子串匹配；seller_id 可先通过 ad_daily_options 获取。
        """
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
        """查询广告明细筛选项（GET /v2/reporting/ad-daily/options）。

        返回可用的 seller、advertiser、endpoint 及数据日期范围，供 ad_daily 过滤使用。
        """
        return await _get(client, "/v2/reporting/ad-daily/options")

    async def list_orders(
        shop_pk: int | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> str:
        """列出销售订单（GET /v2/commerce/sales-orders）。

        shop_pk 为内部店铺主键；status 为订单状态过滤；分页用 limit/offset。
        """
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
        """查询单条销售订单详情（GET /v2/commerce/sales-orders/{order_pk}）。"""
        return await _get(client, f"/v2/commerce/sales-orders/{order_pk}")

    async def get_order_lines(order_pk: int) -> str:
        """查询订单明细行（GET /v2/commerce/sales-orders/{order_pk}/lines）。"""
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
        """列出 SPU 商品目录（GET /v2/commerce/channel-products）。

        q 搜索 SPU id/标题；has_orders=true 只返回有订单的 SPU；
        missing_purchase_cost=true 只返回缺少有效采购价的 SPU。
        """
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
        """查询单个 SPU 商品详情（GET /v2/commerce/channel-products/{spu_pk}）。"""
        return await _get(client, f"/v2/commerce/channel-products/{spu_pk}")

    async def get_product_variants(spu_pk: int) -> str:
        """查询 SPU 的 SKU/规格列表（GET /v2/commerce/channel-products/{spu_pk}/variants）。"""
        return await _get(client, f"/v2/commerce/channel-products/{spu_pk}/variants")

    async def missing_cost_products(
        shop_pk: int | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> str:
        """查询缺少有效采购成本的在售 SPU（GET /v2/reporting/missing-cost-products）。"""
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
        """查询最近提交的采购价记录（GET /v2/reporting/purchase-prices）。"""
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
        """查询指定店铺的重点关注 SPU 列表（GET /v2/reporting/focused-spus/{shop_pk}）。"""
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
        """查询售后/退款/取消案件（GET /v2/after-sales/cases）。

        status 为售后状态；created_from/created_to 为 ISO 时间字符串。
        """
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
        """查询各同步作业的最近运行时间、滞后与红灯判定（GET /v2/sync/status）。"""
        return await _get(client, "/v2/sync/status")

    async def sync_freshness_overview() -> str:
        """查询全店铺广告/订单/售后/汇率数据新鲜度（GET /v2/sync/freshness-overview）。"""
        return await _get(client, "/v2/sync/freshness-overview")

    async def sync_freshness(shop_pk: int) -> str:
        """查询单个店铺的同步新鲜度（GET /v2/sync/freshness?shop_pk=...）。"""
        return await _get(client, "/v2/sync/freshness", {"shop_pk": shop_pk})

    async def list_database_tables(
        schema: str | None = None,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        """搜索当前账号可查的表，返回 schema、表名和可见字段数。

        schema 精确匹配，q 按表名或 schema.table 包含匹配，均忽略大小写。
        每页最多 100 张表，将 next_offset 作为下一页 offset，null 表示末页。
        用 describe_database_table 查看列，再用 query_database_table 读取数据。
        """
        return await _get(
            client,
            "/v2/db/tables",
            {"schema": schema, "q": q, "limit": limit, "offset": offset},
        )

    async def describe_database_table(
        schema: str, table: str, limit: int = 100, offset: int = 0
    ) -> str:
        """查看允许查询的列名、类型、可空性和主键标记。每页最多 100 列，按 next_offset 翻页。"""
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
        """等值过滤查询数据库单表（GET /v2/db/query/{schema}/{table}）。

        仅只读读取；filters 为 列名 -> 值的等值过滤条件，会合并为查询参数。
        limit 最大为 500；分页与排序参数以显式参数为准，filters 中同名键会被忽略。
        默认不执行总数统计，include_total=true 时返回 total；深分页传上一页
        next_cursor 作为 cursor，cursor 不能与非零 offset 同用。
        敏感凭证/密钥/会话表由后端排除；不支持 raw SQL，表与列由后端白名单校验。
        """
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
