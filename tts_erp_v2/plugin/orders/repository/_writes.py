"""订单域各表的 PostgreSQL upsert 与 dump 健康记录写入。"""


from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.plugin import (
    ChromeAfterSale,
    ChromeAfterSaleItem,
    ChromeOrder,
    ChromeOrderDetail,
    ChromeOrderLine,
    ChromeOrderTimeline,
    ChromeSettlement,
    ChromeSettlementDetail,
    ChromeShipment,
    ChromeTrackingEvent,
)

# ── orders upsert ───────────────────────────────────────────────────


def upsert_order(
    sess: Session,
    *,
    shop_id: str,
    order_id: str,
    main_order_status: int | None = None,
    sku_display_status: int | None = None,
    currency: str | None = None,
    payment_amount: Decimal | None = None,
    total_amount: Decimal | None = None,
    fulfillment_type: int | None = None,
    pay_method: str | None = None,
    sale_region: str | None = None,
    order_time: datetime | None = None,
    update_time: datetime | None = None,
    latest_rts_time: datetime | None = None,
    latest_tts_time: datetime | None = None,
    buyer_nickname: str | None = None,
) -> str:
    """UPSERT 订单头。返回 'inserted' 或 'updated'。"""
    now = datetime.now(UTC)
    stmt = (
        pg_insert(ChromeOrder)
        .values(
            shop_id=shop_id,
            order_id=order_id,
            main_order_status=main_order_status,
            sku_display_status=sku_display_status,
            currency=currency,
            payment_amount=payment_amount,
            total_amount=total_amount,
            fulfillment_type=fulfillment_type,
            pay_method=pay_method,
            sale_region=sale_region,
            order_time=order_time,
            update_time=update_time,
            latest_rts_time=latest_rts_time,
            latest_tts_time=latest_tts_time,
            buyer_nickname=buyer_nickname,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=[ChromeOrder.shop_id, ChromeOrder.order_id],
            set_={
                "main_order_status": main_order_status,
                "sku_display_status": sku_display_status,
                "currency": currency,
                "payment_amount": payment_amount,
                "total_amount": total_amount,
                "fulfillment_type": fulfillment_type,
                "pay_method": pay_method,
                "sale_region": sale_region,
                "order_time": order_time,
                "update_time": update_time,
                "latest_rts_time": latest_rts_time,
                "latest_tts_time": latest_tts_time,
                "buyer_nickname": buyer_nickname,
                "updated_at": now,
            },
        )
    )
    sess.execute(stmt)
    return "inserted"


# ── order_lines upsert ──────────────────────────────────────────────


def upsert_order_line(
    sess: Session,
    *,
    shop_id: str,
    order_id: str,
    sku_id: str,
    product_id: str | None = None,
    product_name: str | None = None,
    variant_name: str | None = None,
    image_url: str | None = None,
    quantity: Decimal | None = None,
    unit_price: Decimal | None = None,
    total_price: Decimal | None = None,
    currency: str | None = None,
    main_order_status: int | None = None,
    sku_display_status: int | None = None,
) -> str:
    """UPSERT 订单行。返回 'inserted'。"""
    now = datetime.now(UTC)
    stmt = (
        pg_insert(ChromeOrderLine)
        .values(
            shop_id=shop_id,
            order_id=order_id,
            sku_id=sku_id,
            product_id=product_id,
            product_name=product_name,
            variant_name=variant_name,
            image_url=image_url,
            quantity=quantity,
            unit_price=unit_price,
            total_price=total_price,
            currency=currency,
            main_order_status=main_order_status,
            sku_display_status=sku_display_status,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=[
                ChromeOrderLine.shop_id,
                ChromeOrderLine.order_id,
                ChromeOrderLine.sku_id,
            ],
            set_={
                "product_id": product_id,
                "product_name": product_name,
                "variant_name": variant_name,
                "image_url": image_url,
                "quantity": quantity,
                "unit_price": unit_price,
                "total_price": total_price,
                "currency": currency,
                "main_order_status": main_order_status,
                "sku_display_status": sku_display_status,
                "updated_at": now,
            },
        )
    )
    sess.execute(stmt)
    return "inserted"


# ── shipments upsert ────────────────────────────────────────────────


def upsert_shipment(
    sess: Session,
    *,
    shop_id: str,
    order_id: str,
    package_id: str,
    tracking_number: str | None = None,
    carrier_name: str | None = None,
    status: str | None = None,
    shipped_at: datetime | None = None,
    delivered_at: datetime | None = None,
) -> str:
    """UPSERT 物流包裹。返回 'inserted'。"""
    now = datetime.now(UTC)
    stmt = (
        pg_insert(ChromeShipment)
        .values(
            shop_id=shop_id,
            order_id=order_id,
            package_id=package_id,
            tracking_number=tracking_number,
            carrier_name=carrier_name,
            status=status,
            shipped_at=shipped_at,
            delivered_at=delivered_at,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=[ChromeShipment.shop_id, ChromeShipment.package_id],
            set_={
                "order_id": order_id,
                "tracking_number": tracking_number,
                "carrier_name": carrier_name,
                "status": status,
                "shipped_at": shipped_at,
                "delivered_at": delivered_at,
                "updated_at": now,
            },
        )
    )
    sess.execute(stmt)
    return "inserted"


# ── tracking_events upsert ──────────────────────────────────────────


def upsert_tracking_event(
    sess: Session,
    *,
    shop_id: str,
    package_id: str,
    event_key: str,
    action_code: int | None = None,
    event_at: datetime | None = None,
    description: str | None = None,
    location: str | None = None,
) -> str:
    """UPSERT 物流轨迹事件。返回 'inserted'。"""
    now = datetime.now(UTC)
    stmt = (
        pg_insert(ChromeTrackingEvent)
        .values(
            shop_id=shop_id,
            package_id=package_id,
            event_key=event_key,
            action_code=action_code,
            event_at=event_at,
            description=description,
            location=location,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=[
                ChromeTrackingEvent.shop_id,
                ChromeTrackingEvent.package_id,
                ChromeTrackingEvent.event_key,
            ],
            set_={
                "event_at": event_at,
                "action_code": action_code,
                "description": description,
                "location": location,
                "updated_at": now,
            },
        )
    )
    sess.execute(stmt)
    return "inserted"


# ── settlements upsert ──────────────────────────────────────────────


def upsert_settlement(
    sess: Session,
    *,
    shop_id: str,
    statement_id: str,
    statement_version: int = 0,
    bill_period: str | None = None,
    period_start: date | None = None,
    period_end: date | None = None,
    settlement_time: datetime | None = None,
    settlement_id: str | None = None,
    payment_id: str | None = None,
    payment_status: str | None = None,
    statement_type: int | None = None,
    payment_pending_reason: int | None = None,
    settle_amount: Decimal | None = None,
    earning_amount: Decimal | None = None,
    fee_amount: Decimal | None = None,
    adjust_amount: Decimal | None = None,
    payable_amount: Decimal | None = None,
    shipping_amount: Decimal | None = None,
    total_reserve_amount: Decimal | None = None,
    currency: str | None = None,
) -> str:
    """UPSERT 结算单头。返回 'inserted'。"""
    now = datetime.now(UTC)
    stmt = (
        pg_insert(ChromeSettlement)
        .values(
            shop_id=shop_id,
            statement_id=statement_id,
            statement_version=statement_version,
            bill_period=bill_period,
            period_start=period_start,
            period_end=period_end,
            settlement_time=settlement_time,
            settlement_id=settlement_id,
            payment_id=payment_id,
            payment_status=payment_status,
            statement_type=statement_type,
            payment_pending_reason=payment_pending_reason,
            settle_amount=settle_amount,
            earning_amount=earning_amount,
            fee_amount=fee_amount,
            adjust_amount=adjust_amount,
            payable_amount=payable_amount,
            shipping_amount=shipping_amount,
            total_reserve_amount=total_reserve_amount,
            currency=currency,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=[
                ChromeSettlement.shop_id,
                ChromeSettlement.statement_id,
                ChromeSettlement.statement_version,
            ],
            set_={
                "bill_period": bill_period,
                "period_start": period_start,
                "period_end": period_end,
                "settlement_time": settlement_time,
                "settlement_id": settlement_id,
                "payment_id": payment_id,
                "payment_status": payment_status,
                "statement_type": statement_type,
                "payment_pending_reason": payment_pending_reason,
                "settle_amount": settle_amount,
                "earning_amount": earning_amount,
                "fee_amount": fee_amount,
                "adjust_amount": adjust_amount,
                "payable_amount": payable_amount,
                "shipping_amount": shipping_amount,
                "total_reserve_amount": total_reserve_amount,
                "currency": currency,
                "updated_at": now,
            },
        )
    )
    sess.execute(stmt)
    return "inserted"


# ── settlement_details upsert ───────────────────────────────────────


def upsert_settlement_detail(
    sess: Session,
    *,
    shop_id: str,
    statement_id: str,
    statement_version: int = 0,
    sku_detail_id: str,
    trade_order_id: str | None = None,
    sku_id: str | None = None,
    product_name: str | None = None,
    sku_name: str | None = None,
    quantity: Decimal | None = None,
    settlement_status: str | None = None,
    placed_time: datetime | None = None,
    settlement_amount: Decimal | None = None,
    earning_amount: Decimal | None = None,
    fees_amount: Decimal | None = None,
    currency: str | None = None,
    fee_components: list[dict] | None = None,
    seller_web_cut_flow: bool | None = None,
    seller_app_cut_flow: bool | None = None,
) -> str:
    """UPSERT SKU 级结算明细。返回 'inserted'。"""
    now = datetime.now(UTC)
    stmt = (
        pg_insert(ChromeSettlementDetail)
        .values(
            shop_id=shop_id,
            statement_id=statement_id,
            statement_version=statement_version,
            sku_detail_id=sku_detail_id,
            trade_order_id=trade_order_id,
            sku_id=sku_id,
            product_name=product_name,
            sku_name=sku_name,
            quantity=quantity,
            settlement_status=settlement_status,
            placed_time=placed_time,
            settlement_amount=settlement_amount,
            earning_amount=earning_amount,
            fees_amount=fees_amount,
            currency=currency,
            fee_components=fee_components,
            seller_web_cut_flow=seller_web_cut_flow,
            seller_app_cut_flow=seller_app_cut_flow,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=[
                ChromeSettlementDetail.shop_id,
                ChromeSettlementDetail.sku_detail_id,
            ],
            set_={
                "statement_id": statement_id,
                "statement_version": statement_version,
                "trade_order_id": trade_order_id,
                "sku_id": sku_id,
                "product_name": product_name,
                "sku_name": sku_name,
                "quantity": quantity,
                "settlement_status": settlement_status,
                "placed_time": placed_time,
                "settlement_amount": settlement_amount,
                "earning_amount": earning_amount,
                "fees_amount": fees_amount,
                "currency": currency,
                "fee_components": fee_components,
                "seller_web_cut_flow": seller_web_cut_flow,
                "seller_app_cut_flow": seller_app_cut_flow,
                "updated_at": now,
            },
        )
    )
    sess.execute(stmt)
    return "inserted"


# ── after_sales (售后/退款) ──────────────────────────────────
def upsert_after_sale(
    sess: Session,
    *,
    shop_id: str,
    cancel_id: str,
    cancel_type: str,
    cancel_status: str,
    main_order_id: str | None,
    reason: str | None,
    request_time: datetime | None,
    complete_time: datetime | None,
    raw_payload: dict | None,
) -> str:
    """upsert plugin.after_sales。幂等键 (shop_id, cancel_id)。

    返回 "inserted" 或 "updated" 供 caller 计入 rows_written。
    """
    now = datetime.now(UTC)
    stmt = (
        pg_insert(ChromeAfterSale)
        .values(
            shop_id=shop_id,
            cancel_id=cancel_id,
            cancel_type=cancel_type,
            cancel_status=cancel_status,
            main_order_id=main_order_id,
            reason=reason,
            request_time=request_time,
            complete_time=complete_time,
            raw_payload=raw_payload,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=[
                ChromeAfterSale.shop_id,
                ChromeAfterSale.cancel_id,
            ],
            set_={
                "cancel_type": cancel_type,
                "cancel_status": cancel_status,
                "main_order_id": main_order_id,
                "reason": reason,
                "request_time": request_time,
                "complete_time": complete_time,
                "raw_payload": raw_payload,
                "updated_at": now,
            },
        )
    )
    sess.execute(stmt)
    return "inserted"


def upsert_after_sale_item(
    sess: Session,
    *,
    shop_id: str,
    cancel_id: str,
    line_item_id: str,
    order_line_item_id: str | None,
    sku_id: str | None,
    product_id: str | None,
    quantity: Decimal | None,
    refund_amount: Decimal | None,
    currency: str | None,
    raw_payload: dict | None,
) -> str:
    """upsert plugin.after_sale_items。幂等键 (shop_id, line_item_id)。"""
    now = datetime.now(UTC)
    stmt = (
        pg_insert(ChromeAfterSaleItem)
        .values(
            shop_id=shop_id,
            cancel_id=cancel_id,
            line_item_id=line_item_id,
            order_line_item_id=order_line_item_id,
            sku_id=sku_id,
            product_id=product_id,
            quantity=quantity,
            refund_amount=refund_amount,
            currency=currency,
            raw_payload=raw_payload,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=[
                ChromeAfterSaleItem.shop_id,
                ChromeAfterSaleItem.line_item_id,
            ],
            set_={
                "cancel_id": cancel_id,
                "order_line_item_id": order_line_item_id,
                "sku_id": sku_id,
                "product_id": product_id,
                "quantity": quantity,
                "refund_amount": refund_amount,
                "currency": currency,
                "raw_payload": raw_payload,
                "updated_at": now,
            },
        )
    )
    sess.execute(stmt)
    return "inserted"


# ── record_dump_health ──────────────────────────────────────────────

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
    CAST(:context AS JSONB),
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

    Purpose: diagnose why certain domains (e.g., statements) have 0 rows.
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
            "plugin_version": "order-sync-v1",
            "plugin_name": "order-sync",
            "level": level,
            "message": message,
            "context": json.dumps(context, ensure_ascii=False),
            "occurred_at": captured_at,
        },
    )


# ── order_details upsert ──────────────────────────────────────────────


def upsert_order_detail(
    sess: Session,
    *,
    shop_id: str,
    order_id: str,
    fields: dict[str, Any],
) -> str:
    """UPSERT 订单全量详情（order/get）。返回 'inserted'。"""
    now = datetime.now(UTC)
    values = {"shop_id": shop_id, "order_id": order_id, "created_at": now, "updated_at": now}
    values.update(fields)
    stmt = (
        pg_insert(ChromeOrderDetail)
        .values(**values)
        .on_conflict_do_update(
            index_elements=[ChromeOrderDetail.shop_id, ChromeOrderDetail.order_id],
            set_={k: v for k, v in fields.items()},
        )
    )
    stmt = stmt.values(updated_at=now)
    sess.execute(stmt)
    return "inserted"


# ── order_timeline upsert ─────────────────────────────────────────────


def upsert_order_timeline(
    sess: Session,
    *,
    shop_id: str,
    order_id: str,
    event_index: int,
    description: str | None = None,
    event_at: datetime | None = None,
    detail: str | None = None,
    raw_payload: dict | None = None,
) -> str:
    """UPSERT 订单时间线事件（order/history）。返回 'inserted'。"""
    now = datetime.now(UTC)
    stmt = (
        pg_insert(ChromeOrderTimeline)
        .values(
            shop_id=shop_id,
            order_id=order_id,
            event_index=event_index,
            description=description,
            event_at=event_at,
            detail=detail,
            raw_payload=raw_payload,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=[
                ChromeOrderTimeline.shop_id,
                ChromeOrderTimeline.order_id,
                ChromeOrderTimeline.event_index,
            ],
            set_={
                "description": description,
                "event_at": event_at,
                "detail": detail,
                "raw_payload": raw_payload,
                "updated_at": now,
            },
        )
    )
    sess.execute(stmt)
    return "inserted"
