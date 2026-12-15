"""After-sales case listing service for the 售后管理 page.

Read-only query over ``after_sales.cases`` + ``after_sales.case_lines``,
joined to ``commerce.sales_orders`` (order id) and
``commerce.sales_order_lines`` (product snapshot for line display).
Data is produced by the ``tiktok.after_sales`` sync job (~15min cadence).

Browsing contract:
- cases ordered by ``created_at_source DESC NULLS LAST, id DESC``;
- each case embeds its lines (quantity, refund amount, product snapshot);
- ``total`` is the filtered match count, ``limit``/``offset`` echo the page window;
- ``CANCELLATION`` (v1 migration spelling) is treated as ``CANCEL``: filtering,
  display, and the statuses aggregation all use the canonical ``CANCEL``.

Filter SQL follows the fixed-statement convention of
``reporting/focused_spus.py``: every optional filter is a nullable bind
parameter (``:param IS NULL OR …``) — no dynamic statement assembly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.commerce.shop_access import authorized_shop_clause

CASE_TYPES: frozenset[str] = frozenset({"CANCEL", "REFUND_ONLY", "RETURN_AND_REFUND"})

# 2026-08 v1→v2 迁移写入 CANCELLATION，现行同步任务写 CANCEL；两者视为同一逻辑
# 类型（与 analytics/spu_profitability 口径一致）。下列语句把 CANCEL 过滤请求同时
# 匹配两种存储拼写，展示与状态聚合统一归一化为 CANCEL；存储值不改。

_SQL_PAGE = text(
    """
    SELECT c.id AS case_pk,
           c.external_case_id,
           c.shop_pk,
           c.order_pk,
           o.order_id,
           CASE WHEN c.case_type = 'CANCELLATION' THEN 'CANCEL'
                ELSE c.case_type END AS case_type,
           c.status,
           c.reason_code,
           c.reason_text,
           c.refund_amount,
           c.currency,
           c.created_at_source,
           c.updated_at_source,
           c.handled_at,
           c.handled_by
    FROM after_sales.cases c JOIN commerce.shops auth ON auth.id=c.shop_pk AND auth.platform='tiktok' AND """
    + authorized_shop_clause("auth")
    + """
    JOIN commerce.sales_orders o ON o.id = c.order_pk AND o.shop_pk=c.shop_pk
    WHERE (CAST(:shop_pk AS bigint) IS NULL OR c.shop_pk = CAST(:shop_pk AS bigint))
      AND (CAST(:case_type AS text) IS NULL
           OR c.case_type = CAST(:case_type AS text)
           OR (CAST(:case_type AS text) = 'CANCEL' AND c.case_type = 'CANCELLATION'))
      AND (CAST(:status AS text) IS NULL OR c.status = CAST(:status AS text))
      AND (CAST(:reason_search AS text) IS NULL
           OR lower(btrim(c.reason_code))=ANY(CAST(:matched AS text[]))
           OR concat_ws(' ',c.reason_text,c.reason_code)
              ILIKE '%' || CAST(:reason_search AS text) || '%')
      AND (CAST(:case_no AS text) IS NULL OR c.external_case_id=:case_no)
      AND (CAST(:group_key AS text) IS NULL OR lower(btrim(c.reason_code))=ANY(CAST(:codes AS text[])))
      AND ((CAST(:spu AS bigint) IS NULL AND CAST(:sku AS text) IS NULL) OR EXISTS (
        SELECT 1 FROM after_sales.case_lines al JOIN commerce.sales_order_lines ol ON ol.id=al.sales_order_line_id
        JOIN commerce.products_spu pr ON pr.id=ol.spu_pk AND pr.shop_pk=c.shop_pk
        WHERE al.case_id=c.id AND ol.order_pk=c.order_pk AND (CAST(:spu AS bigint) IS NULL OR pr.id=:spu)
        AND (CAST(:sku AS text) IS NULL OR strpos(pr.spu_id,:sku)>0)))
      AND (CAST(:order_id_search AS text) IS NULL
           OR o.order_id ILIKE '%' || CAST(:order_id_search AS text) || '%')
      AND (CAST(:created_from AS timestamptz) IS NULL
           OR c.created_at_source >= CAST(:created_from AS timestamptz))
      AND (CAST(:created_to AS timestamptz) IS NULL
           OR c.created_at_source <= CAST(:created_to AS timestamptz))
      AND (CAST(:handled AS boolean) IS NULL
           OR (c.handled_at IS NOT NULL) = CAST(:handled AS boolean))
    ORDER BY c.created_at_source DESC NULLS LAST, c.id DESC
    LIMIT :limit OFFSET :offset
    """
)

_SQL_TOTAL = text(
    """
    SELECT count(*)
    FROM after_sales.cases c JOIN commerce.shops auth ON auth.id=c.shop_pk AND auth.platform='tiktok' AND """
    + authorized_shop_clause("auth")
    + """
    JOIN commerce.sales_orders o ON o.id = c.order_pk AND o.shop_pk=c.shop_pk
    WHERE (CAST(:shop_pk AS bigint) IS NULL OR c.shop_pk = CAST(:shop_pk AS bigint))
      AND (CAST(:case_type AS text) IS NULL
           OR c.case_type = CAST(:case_type AS text)
           OR (CAST(:case_type AS text) = 'CANCEL' AND c.case_type = 'CANCELLATION'))
      AND (CAST(:status AS text) IS NULL OR c.status = CAST(:status AS text))
      AND (CAST(:reason_search AS text) IS NULL
           OR lower(btrim(c.reason_code))=ANY(CAST(:matched AS text[]))
           OR concat_ws(' ',c.reason_text,c.reason_code)
              ILIKE '%' || CAST(:reason_search AS text) || '%')
      AND (CAST(:case_no AS text) IS NULL OR c.external_case_id=:case_no)
      AND (CAST(:group_key AS text) IS NULL OR lower(btrim(c.reason_code))=ANY(CAST(:codes AS text[])))
      AND ((CAST(:spu AS bigint) IS NULL AND CAST(:sku AS text) IS NULL) OR EXISTS (
        SELECT 1 FROM after_sales.case_lines al JOIN commerce.sales_order_lines ol ON ol.id=al.sales_order_line_id
        JOIN commerce.products_spu pr ON pr.id=ol.spu_pk AND pr.shop_pk=c.shop_pk
        WHERE al.case_id=c.id AND ol.order_pk=c.order_pk AND (CAST(:spu AS bigint) IS NULL OR pr.id=:spu)
        AND (CAST(:sku AS text) IS NULL OR strpos(pr.spu_id,:sku)>0)))
      AND (CAST(:order_id_search AS text) IS NULL
           OR o.order_id ILIKE '%' || CAST(:order_id_search AS text) || '%')
      AND (CAST(:created_from AS timestamptz) IS NULL
           OR c.created_at_source >= CAST(:created_from AS timestamptz))
      AND (CAST(:created_to AS timestamptz) IS NULL
           OR c.created_at_source <= CAST(:created_to AS timestamptz))
      AND (CAST(:handled AS boolean) IS NULL
           OR (c.handled_at IS NOT NULL) = CAST(:handled AS boolean))
    """
)

_SQL_LINES = text(
    """
    SELECT cl.case_id,
           cl.external_case_line_id,
           cl.quantity,
           cl.refund_amount,
           cl.currency,
           cl.should_replenish_stock,
           sol.product_name_snapshot,
           sol.variant_name_snapshot,
           sol.image_url_snapshot,
           cp.spu_id,
           cp.mirror_object_key
    FROM after_sales.case_lines cl
    JOIN after_sales.cases src ON src.id=cl.case_id
    JOIN commerce.sales_order_lines sol ON sol.id = cl.sales_order_line_id AND sol.order_pk=src.order_pk
    LEFT JOIN commerce.products_spu cp ON cp.id = sol.spu_pk AND cp.shop_pk=src.shop_pk
    WHERE cl.case_id = ANY(:case_ids)
    """
)

_SQL_SET_HANDLED = text(
    """
    UPDATE after_sales.cases
    SET handled_at = CASE WHEN :handled THEN now() ELSE NULL END,
        handled_by = CASE WHEN :handled THEN :actor ELSE NULL END
    WHERE id = :case_pk AND shop_pk IN (SELECT auth.id FROM commerce.shops auth WHERE auth.platform='tiktok' AND """
    + authorized_shop_clause("auth")
    + """)
    RETURNING id
    """
)

_SQL_STATUSES = text(
    """
    SELECT CASE WHEN c.case_type = 'CANCELLATION' THEN 'CANCEL'
                ELSE c.case_type END AS case_type,
           c.status
    FROM after_sales.cases c JOIN commerce.shops auth ON auth.id=c.shop_pk AND auth.platform='tiktok' AND """
    + authorized_shop_clause("auth")
    + """
    WHERE c.status IS NOT NULL
    GROUP BY 1, 2
    ORDER BY 1, 2
    """
)


@dataclass(frozen=True, slots=True)
class AfterSalesQuery:
    shop_pk: int | None = None
    case_type: str | None = None
    status: str | None = None
    spu_pk: int | None = None
    spu_search: str | None = None
    case_no: str | None = None
    reason_group: str | None = None
    reason_search: str | None = None
    order_id_search: str | None = None
    created_from: datetime | None = None
    created_to: datetime | None = None
    handled: bool | None = None
    limit: int = 50
    offset: int = 0


@dataclass(frozen=True, slots=True)
class AfterSalesLine:
    external_case_line_id: str | None
    quantity: Decimal | None
    refund_amount: Decimal | None
    currency: str | None
    product_name: str | None
    variant_name: str | None
    should_replenish_stock: bool | None
    spu_id: str | None
    image_url_snapshot: str | None
    mirror_object_key: str | None


@dataclass(frozen=True, slots=True)
class AfterSalesCase:
    case_pk: int
    external_case_id: str
    shop_pk: int
    order_pk: int
    order_id: str
    case_type: str
    status: str | None
    reason_code: str | None
    reason_text: str | None
    refund_amount: Decimal | None
    currency: str | None
    created_at_source: datetime | None
    updated_at_source: datetime | None
    handled_at: datetime | None = None
    handled_by: str | None = None
    lines: list[AfterSalesLine] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class AfterSalesPage:
    items: list[AfterSalesCase]
    total: int
    limit: int
    offset: int


def _params(query: AfterSalesQuery) -> dict[str, Any]:
    return {
        "shop_pk": query.shop_pk,
        "case_type": query.case_type,
        "status": query.status,
        "reason_search": query.reason_search or None,
        "order_id_search": query.order_id_search or None,
        "created_from": query.created_from,
        "created_to": query.created_to,
        "handled": query.handled,
        "limit": query.limit,
        "offset": query.offset,
    }


def list_after_sales_cases(session: Session, query: AfterSalesQuery) -> AfterSalesPage:
    if query.case_type is not None and query.case_type not in CASE_TYPES:
        raise ValueError(f"unknown case_type: {query.case_type}")
    from .after_sales_monitor import CODES
    from .after_sales_reason_labels import load_reason_labels

    params = _params(query)
    term = query.reason_search or ""
    matched = [
        k.lower() for k, v in load_reason_labels(session).items() if term and term in v
    ]
    for name, words in {
        "fit": "太大或太小不合身",
        "wrong": "拍错尺码",
        "description": "商品描述不符类型不一致",
        "wrong_product": "发错商品",
        "variation": "改颜色或尺寸",
        "pickup_timeout": "超时未揽收",
    }.items():
        if term and term in words:
            matched += CODES[name]
    if term == "尺码":
        matched += CODES["wrong"] + CODES["fit"]
    params.update(
        matched=matched,
        case_no=query.case_no,
        spu=query.spu_pk,
        sku=query.spu_search,
        group_key=query.reason_group,
        codes=CODES.get(query.reason_group or "", []),
    )
    total = int(session.execute(_SQL_TOTAL, params).scalar_one())
    rows = session.execute(_SQL_PAGE, params).mappings().all()

    cases: list[AfterSalesCase] = []
    case_ids: list[int] = []
    for row in rows:
        cases.append(
            AfterSalesCase(
                case_pk=row["case_pk"],
                external_case_id=row["external_case_id"],
                shop_pk=row["shop_pk"],
                order_pk=row["order_pk"],
                order_id=row["order_id"],
                case_type=row["case_type"],
                status=row["status"],
                reason_code=row["reason_code"],
                reason_text=row["reason_text"],
                refund_amount=row["refund_amount"],
                currency=row["currency"],
                created_at_source=row["created_at_source"],
                updated_at_source=row["updated_at_source"],
                handled_at=row["handled_at"],
                handled_by=row["handled_by"],
            )
        )
        case_ids.append(row["case_pk"])

    lines_by_case: dict[int, list[AfterSalesLine]] = {}
    if case_ids:
        for row in session.execute(_SQL_LINES, {"case_ids": case_ids}).mappings().all():
            lines_by_case.setdefault(row["case_id"], []).append(
                AfterSalesLine(
                    external_case_line_id=row["external_case_line_id"],
                    quantity=row["quantity"],
                    refund_amount=row["refund_amount"],
                    currency=row["currency"],
                    product_name=row["product_name_snapshot"],
                    variant_name=row["variant_name_snapshot"],
                    should_replenish_stock=row["should_replenish_stock"],
                    spu_id=row["spu_id"],
                    image_url_snapshot=row["image_url_snapshot"],
                    mirror_object_key=row["mirror_object_key"],
                )
            )
    items = [
        AfterSalesCase(
            case_pk=c.case_pk,
            external_case_id=c.external_case_id,
            shop_pk=c.shop_pk,
            order_pk=c.order_pk,
            order_id=c.order_id,
            case_type=c.case_type,
            status=c.status,
            reason_code=c.reason_code,
            reason_text=c.reason_text,
            refund_amount=c.refund_amount,
            currency=c.currency,
            created_at_source=c.created_at_source,
            updated_at_source=c.updated_at_source,
            handled_at=c.handled_at,
            handled_by=c.handled_by,
            lines=lines_by_case.get(c.case_pk, []),
        )
        for c in cases
    ]
    return AfterSalesPage(
        items=items, total=total, limit=query.limit, offset=query.offset
    )


def set_case_handled(
    session: Session, *, case_pk: int, handled: bool, actor: str
) -> bool:
    """Mark/unmark one case as human-handled; False when the case is absent.

    Only the two annotation columns are touched — synced source facts
    (reason, status, amounts) are never modified by this path. Repeating
    the same state is idempotent in effect (timestamp refreshes).
    """
    updated = session.execute(
        _SQL_SET_HANDLED,
        {"case_pk": case_pk, "handled": handled, "actor": actor},
    ).scalar_one_or_none()
    return updated is not None


def list_after_sales_statuses(session: Session) -> dict[str, list[str]]:
    """Distinct case statuses per case_type, for filter dropdowns."""
    statuses: dict[str, list[str]] = {}
    for row in session.execute(_SQL_STATUSES).mappings().all():
        status = row["status"]
        if isinstance(status, str):
            statuses.setdefault(row["case_type"], []).append(status)
    return statuses
