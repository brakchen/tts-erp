"""结算账单与售后/退款响应的解析规则。"""


from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from tts_erp_v2.plugin.orders.repository import (
    _parse_bill_period,
    _payment_status_to_text,
    _to_decimal,
    _ts_to_datetime,
    upsert_after_sale,
    upsert_after_sale_item,
    upsert_settlement,
    upsert_settlement_detail,
)

from ._normalize import _parse_amount, _parse_iso_dt, flatten_fees, log


def parse_statement_list_response(
    sess: Session,
    *,
    shop_id: str,
    response_body: dict,
    captured_at: datetime,
) -> int:
    """解析 statement/list/detail 响应 → 写 settlements。返回写入行数。"""
    rows_written = 0
    if "statement_id" in response_body:
        # Plugin order polling intentionally sends one statement object per dump
        # so the backend must accept that wire shape as well as the full list
        # envelope.
        statement_records = [response_body]
    else:
        data = response_body.get("data")
        if not isinstance(data, dict) or "statement_records" not in data:
            raise ValueError("statement response missing data.statement_records")
        statement_records = data["statement_records"]
        if not isinstance(statement_records, list):
            raise ValueError("statement response data.statement_records must be a list")

    for record in statement_records:
        if not isinstance(record, dict):
            raise ValueError(  # noqa: TRY004 - 上游 payload 结构不符时抛 ValueError 是模块既有契约,调用方按 ValueError 捕获
                "statement response data.statement_records items must be objects"
            )
        statement_id = str(record.get("statement_id", ""))
        if not statement_id:
            raise ValueError(
                "statement response data.statement_records item missing statement_id"
            )

        statement_version = record.get("statement_version", 0)
        bill_period = record.get("bill_period")
        period_start, period_end = _parse_bill_period(bill_period)
        settlement_time = _parse_iso_dt(record.get("settlement_time"))
        settlement_id = record.get("settlement_id")
        payment_id = record.get("payment_id")
        payment_status = _payment_status_to_text(record.get("payment_status"))
        statement_type = record.get("statement_type")
        payment_pending_reason = record.get("payment_pending_reason")

        settle_amount_obj = record.get("settle_amount") or {}
        earning_amount_obj = record.get("earning_amount") or {}
        fee_amount_obj = record.get("fee_amount") or {}
        adjust_amount_obj = record.get("adjust_amount") or {}
        payable_amount_obj = record.get("payable_amount") or {}
        shipping_amount_obj = record.get("shipping_amount") or {}
        total_reserve_amount_obj = record.get("total_reserve_amount") or {}

        upsert_settlement(
            sess,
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
            settle_amount=_parse_amount(settle_amount_obj),
            earning_amount=_parse_amount(earning_amount_obj),
            fee_amount=_parse_amount(fee_amount_obj),
            adjust_amount=_parse_amount(adjust_amount_obj),
            payable_amount=_parse_amount(payable_amount_obj),
            shipping_amount=_parse_amount(shipping_amount_obj),
            total_reserve_amount=_parse_amount(total_reserve_amount_obj),
            currency=settle_amount_obj.get("currency"),
        )
        rows_written += 1

    return rows_written


def parse_statement_transaction_response(
    sess: Session,
    *,
    shop_id: str,
    response_body: dict,
    captured_at: datetime,
) -> int:
    """解析 statement/transaction/detail 响应 → 写 settlement_details。返回写入行数。"""
    rows_written = 0
    data = response_body.get("data")
    if not isinstance(data, dict) or "sku_record" not in data:
        raise ValueError("statement transaction response missing data.sku_record")
    sku_record = data["sku_record"]
    if not isinstance(sku_record, dict):
        raise ValueError(  # noqa: TRY004 - 上游 payload 结构不符时抛 ValueError 是模块既有契约,调用方按 ValueError 捕获
            "statement transaction response data.sku_record must be an object"
        )

    sku_detail_id = str(sku_record.get("statement_sku_detail_id", ""))
    if not sku_detail_id:
        raise ValueError(
            "statement transaction response missing statement_sku_detail_id"
        )

    statement_id = str(sku_record.get("statement_id", ""))
    statement_version = sku_record.get("statement_version", 0)
    trade_order_id = sku_record.get("trade_order_id")
    sku_id = str(sku_record.get("sku_id", "")) or None
    product_name = sku_record.get("product_name")
    sku_name = sku_record.get("sku_name")
    quantity = _to_decimal(
        sku_record.get("quantity"), field="settlement_details.quantity"
    )
    settlement_status = (
        str(sku_record.get("settlement_status", ""))
        if sku_record.get("settlement_status") is not None
        else None
    )
    placed_time = _parse_iso_dt(sku_record.get("placed_time"))

    settlement_amount_obj = sku_record.get("settlement_amount") or {}
    earning_amount_obj = sku_record.get("earning_amount") or {}
    fees_obj = sku_record.get("fees") or {}

    # 递归展开费用树
    in_come = sku_record.get("in_come") or {}
    out_come = sku_record.get("out_come") or {}
    fee_components = flatten_fees(in_come.get("fee_list")) + flatten_fees(
        out_come.get("fee_list")
    )

    seller_web_cut_flow = response_body.get("seller_web_cut_flow")
    seller_app_cut_flow = response_body.get("seller_app_cut_flow")

    upsert_settlement_detail(
        sess,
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
        settlement_amount=_parse_amount(settlement_amount_obj),
        earning_amount=_parse_amount(earning_amount_obj),
        fees_amount=_parse_amount(fees_obj),
        currency=settlement_amount_obj.get("currency"),
        fee_components=fee_components if fee_components else None,
        seller_web_cut_flow=seller_web_cut_flow,
        seller_app_cut_flow=seller_app_cut_flow,
    )
    rows_written += 1

    return rows_written


# ── 售后/退款 解析 ──────────────────────────────────────
def parse_after_sales_response(
    sess: Session,
    *,
    shop_id: str,
    response_body: dict,
    captured_at: datetime,
) -> int:
    """解析 /return_refund/202309/cancellations/search 响应。

    返回 plugin.after_sales + plugin.after_sale_items 写入行数。

    响应结构（假设，按 order-domain-business-rules.md §3 描述设计；
    chrome 扩展未抓到过 0 hit 数据，待首次真实响应后调整字段名）：

    {
      "code": 0, "message": "success",
      "data": {
        "cancellations": [
          {
            "cancel_id": "...",
            "cancel_type": "BUYER_CANCEL" | "CANCEL",
            "cancel_status": "CANCELLATION_REQUEST_COMPLETE" | ...,
            "order_id": "<main_order_id>",
            "reason": "...",
            "request_time": <iso str or unix ms>,
            "complete_time": ...,
            "cancel_line_items": [
              {
                "id": "<line_item_id>",
                "order_line_item_id": "...",
                "sku_id": "...",
                "product_id": "...",
                "quantity": 1,
                "refund_amount": { "amount": "0", "currency": "VND" }
              }
            ]
          }
        ]
      }
    }
    """
    rows_written = 0
    data = response_body.get("data")
    if isinstance(data, dict) and "cancellations" in data:
        cancellations = data["cancellations"]
        if not isinstance(cancellations, list):
            raise ValueError("after-sales response data.cancellations must be a list")
    elif "cancel_id" in response_body:
        cancellations = [response_body]
    else:
        raise ValueError("after-sales response missing data.cancellations")

    for c in cancellations:
        if not isinstance(c, dict):
            raise ValueError(  # noqa: TRY004 - 上游 payload 结构不符时抛 ValueError 是模块既有契约,调用方按 ValueError 捕获
                "after-sales response data.cancellations items must be objects"
            )
        cancel_id = str(c.get("cancel_id") or "")
        if not cancel_id:
            # A non-empty array entry can be safely skipped without
            # discarding valid sibling cancellations. An empty object is a
            # malformed response, not a partial cancellation.
            if not c:
                raise ValueError(
                    "after-sales response data.cancellations item missing cancel_id"
                )
            log.warning("after_sales cancellation missing cancel_id, skipping")
            continue
        cancel_type = str(c.get("cancel_type") or "")
        cancel_status = str(c.get("cancel_status") or "")
        main_order_id = c.get("order_id") or c.get("main_order_id")
        reason = c.get("reason")
        request_time = _ts_to_datetime(c.get("request_time"))
        complete_time = _ts_to_datetime(c.get("complete_time"))

        upsert_after_sale(
            sess,
            shop_id=shop_id,
            cancel_id=cancel_id,
            cancel_type=cancel_type,
            cancel_status=cancel_status,
            main_order_id=str(main_order_id) if main_order_id else None,
            reason=reason,
            request_time=request_time,
            complete_time=complete_time,
            raw_payload=c,
        )
        rows_written += 1

        for li in c.get("cancel_line_items") or []:
            line_item_id = str(li.get("id") or li.get("line_item_id") or "")
            if not line_item_id:
                log.warning("after_sale_item missing id, skipping")
                continue
            order_line_item_id = li.get("order_line_item_id")
            sku_id = li.get("sku_id")
            product_id = li.get("product_id")
            quantity = _to_decimal(
                li.get("quantity"), field="after_sale_items.quantity"
            )
            refund_amount_obj = li.get("refund_amount") or {}
            refund_amount = _to_decimal(
                refund_amount_obj.get("amount"), field="after_sale_items.refund_amount"
            )
            currency = refund_amount_obj.get("currency")

            upsert_after_sale_item(
                sess,
                shop_id=shop_id,
                cancel_id=cancel_id,
                line_item_id=line_item_id,
                order_line_item_id=str(order_line_item_id)
                if order_line_item_id
                else None,
                sku_id=str(sku_id) if sku_id else None,
                product_id=str(product_id) if product_id else None,
                quantity=quantity,
                refund_amount=refund_amount,
                currency=currency,
                raw_payload=li,
            )
            rows_written += 1

    return rows_written
