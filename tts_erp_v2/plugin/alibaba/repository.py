"""alibaba-collector 数据的持久化：幂等 upsert + 覆盖查询。

所有函数不 commit，由 HTTP/intake 层控制事务边界。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.plugin import (
    AlibabaOrder,
    AlibabaOrderDetail,
    AlibabaRefund,
)
from tts_erp_v2.plugin.alibaba.parser import (
    ParsedOrder,
    ParsedOrderDetail,
    ParsedRefund,
)


class HasDataDomain(StrEnum):
    ORDERS = "orders"
    ORDER_DETAILS = "order_details"
    REFUNDS = "refunds"


_DOMAIN_ID_COLUMNS = {
    HasDataDomain.ORDERS: (AlibabaOrder, AlibabaOrder.order_id),
    HasDataDomain.ORDER_DETAILS: (AlibabaOrderDetail, AlibabaOrderDetail.order_id),
    HasDataDomain.REFUNDS: (AlibabaRefund, AlibabaRefund.refund_id),
}


def has_data_bulk(
    session: Session,
    *,
    account_id: str,
    domain: str,
    ids: list[str],
) -> dict[str, bool]:
    """批量查业务表存在性：id → bool，插件只对缺口发请求。"""
    model, id_column = _DOMAIN_ID_COLUMNS[HasDataDomain(domain)]
    stmt = select(id_column).where(
        model.account_id == account_id,
        id_column.in_(ids),
    )
    covered = set(session.execute(stmt).scalars())
    return {order_id: order_id in covered for order_id in ids}


def upsert_orders(
    session: Session,
    *,
    account_id: str,
    trade_status: str | None,
    orders: list[ParsedOrder],
    captured_at: datetime,
) -> int:
    """订单头幂等 upsert；返回写入行数。重复上报刷新可变字段。"""
    if not orders:
        return 0
    now = datetime.now(UTC)
    values = [
        {
            "account_id": account_id,
            "order_id": order.order_id,
            "status": order.status,
            "status_label": order.status_label,
            "trade_status": trade_status,
            "gmt_create": order.gmt_create,
            "gmt_payment": order.gmt_payment,
            "sum_payment_cents": order.sum_payment_cents,
            "sum_product_payment_cents": order.sum_product_payment_cents,
            "carriage_cents": order.carriage_cents,
            "seller_info": order.seller_info,
            "buyer_info": order.buyer_info,
            "order_entries": order.order_entries,
            "raw_payload": order.raw_payload,
            "captured_at": captured_at,
            "updated_at": now,
        }
        for order in orders
    ]
    stmt = pg_insert(AlibabaOrder).values(values)
    stmt = stmt.on_conflict_do_update(
        constraint="uq_alibaba_orders_account_order",
        set_={
            "status": stmt.excluded.status,
            "status_label": stmt.excluded.status_label,
            "trade_status": stmt.excluded.trade_status,
            "gmt_payment": stmt.excluded.gmt_payment,
            "sum_payment_cents": stmt.excluded.sum_payment_cents,
            "sum_product_payment_cents": stmt.excluded.sum_product_payment_cents,
            "carriage_cents": stmt.excluded.carriage_cents,
            "seller_info": stmt.excluded.seller_info,
            "buyer_info": stmt.excluded.buyer_info,
            "order_entries": stmt.excluded.order_entries,
            "raw_payload": stmt.excluded.raw_payload,
            "captured_at": stmt.excluded.captured_at,
            "updated_at": stmt.excluded.updated_at,
        },
    )
    session.execute(stmt)
    return len(orders)


def upsert_order_detail(
    session: Session,
    *,
    account_id: str,
    detail: ParsedOrderDetail,
    captured_at: datetime,
) -> int:
    """订单详情幂等 upsert（按 account_id+order_id）；返回写入行数。"""
    now = datetime.now(UTC)
    values = {
        "account_id": account_id,
        "order_id": detail.order_id,
        "gmt_create": detail.gmt_create,
        "gmt_payment": detail.gmt_payment,
        "gmt_goods_send": detail.gmt_goods_send,
        "carriage_cents": detail.carriage_cents,
        "to_area": detail.to_area,
        "logistics_bill_no": detail.logistics_bill_no,
        "logistics_company": detail.logistics_company,
        "out_trade_value": detail.out_trade_value,
        "buyer_login_id": detail.buyer_login_id,
        "seller_info": detail.seller_info,
        "raw_payload": detail.raw_payload,
        "captured_at": captured_at,
        "updated_at": now,
    }
    stmt = pg_insert(AlibabaOrderDetail).values([values])
    stmt = stmt.on_conflict_do_update(
        constraint="uq_alibaba_order_details_account_order",
        set_={
            "gmt_create": stmt.excluded.gmt_create,
            "gmt_payment": stmt.excluded.gmt_payment,
            "gmt_goods_send": stmt.excluded.gmt_goods_send,
            "carriage_cents": stmt.excluded.carriage_cents,
            "to_area": stmt.excluded.to_area,
            "logistics_bill_no": stmt.excluded.logistics_bill_no,
            "logistics_company": stmt.excluded.logistics_company,
            "out_trade_value": stmt.excluded.out_trade_value,
            "buyer_login_id": stmt.excluded.buyer_login_id,
            "seller_info": stmt.excluded.seller_info,
            "raw_payload": stmt.excluded.raw_payload,
            "captured_at": stmt.excluded.captured_at,
            "updated_at": stmt.excluded.updated_at,
        },
    )
    session.execute(stmt)
    return 1


def upsert_refunds(
    session: Session,
    *,
    account_id: str,
    refunds: list[ParsedRefund],
    captured_at: datetime,
) -> int:
    """退款单幂等 upsert；返回写入行数。"""
    if not refunds:
        return 0
    now = datetime.now(UTC)
    values = [
        {
            "account_id": account_id,
            "refund_id": refund.refund_id,
            "order_id": refund.order_id,
            "dispute_type": refund.dispute_type,
            "title_type": refund.title_type,
            "detail_url": refund.detail_url,
            "raw_payload": refund.raw_payload,
            "captured_at": captured_at,
            "updated_at": now,
        }
        for refund in refunds
    ]
    stmt = pg_insert(AlibabaRefund).values(values)
    stmt = stmt.on_conflict_do_update(
        constraint="uq_alibaba_refunds_account_refund",
        set_={
            "order_id": stmt.excluded.order_id,
            "dispute_type": stmt.excluded.dispute_type,
            "title_type": stmt.excluded.title_type,
            "detail_url": stmt.excluded.detail_url,
            "raw_payload": stmt.excluded.raw_payload,
            "captured_at": stmt.excluded.captured_at,
            "updated_at": stmt.excluded.updated_at,
        },
    )
    session.execute(stmt)
    return len(refunds)


# ── record_dump_health ──────────────────────────────────────────────
# 与 plugin.orders.repository.record_dump_health 同构，但归因到
# alibaba-sync，避免健康日志混进 order-sync 的统计。

_SQL_INSERT_DUMP_HEALTH = """
INSERT INTO plugin.plugin_logs (
    seller_id,
    advertiser_id,
    plugin_version,
    plugin_name,
    level,
    message,
    context,
    occurred_at
) VALUES (
    :seller_id,
    :advertiser_id,
    :plugin_version,
    :plugin_name,
    :level,
    :message,
    :context,
    :occurred_at
)
"""


def record_dump_health(
    sess: Session,
    *,
    shop_id: str,
    domain: str,
    endpoint: str,
    rows_written: int,
    parse_error_class: str | None,
    captured_at: datetime,
) -> None:
    """Write per-domain dump health metric to plugin.plugin_logs.

    Called as part of the dump transaction (before sess.commit).
    """
    level = "info" if rows_written > 0 and not parse_error_class else "warn"
    context = {
        "domain": domain,
        "shop_id": shop_id,
        "endpoint": endpoint,
        "rows_written": rows_written,
        "parse_error_class": parse_error_class,
        "captured_at": captured_at.isoformat(),
        "server_received_at": datetime.now(UTC).isoformat(),
    }
    message = (
        f"dump_processed domain={domain} rows={rows_written}"
        + (f" parse_error={parse_error_class}" if parse_error_class else "")
    )
    sess.execute(
        text(_SQL_INSERT_DUMP_HEALTH),
        {
            "seller_id": shop_id,
            "advertiser_id": "",
            "plugin_version": "alibaba-sync-v1",
            "plugin_name": "alibaba-sync",
            "level": level,
            "message": message,
            "context": json.dumps(context, ensure_ascii=False),
            "occurred_at": captured_at,
        },
    )
