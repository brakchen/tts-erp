"""1688 mtop 响应报文解析。

两种外层包装（实测确认）：
- buyerOrderList：data.data.result 是二次序列化的 JSON 字符串，
  解开后 .data.data 为订单数组
- queryorder（详情）：data.model 直接是订单对象
- refundList：data.data.cardBlocks 为退款卡片数组（兼容 result 字符串形态）

金额一律为「分」（字符串数字），时间有两种格式：
gmtCreate 为北京时间字符串（yyyy-MM-dd HH:mm:ss），gmtPayment 为毫秒 epoch。
统一归一化为 UTC aware datetime / int cents。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, NamedTuple
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from .order_refresh import OrderWriteReport

CN_TZ = ZoneInfo("Asia/Shanghai")


class ParsedOrder(NamedTuple):
    order_id: str
    status: str | None
    status_label: str | None
    gmt_create: datetime | None
    gmt_payment: datetime | None
    sum_payment_cents: int | None
    sum_product_payment_cents: int | None
    carriage_cents: int | None
    seller_info: dict[str, Any] | None
    buyer_info: dict[str, Any] | None
    order_entries: list[Any] | None
    raw_payload: dict[str, Any]


class ParsedOrderDetail(NamedTuple):
    order_id: str
    gmt_create: datetime | None
    gmt_payment: datetime | None
    gmt_goods_send: datetime | None
    carriage_cents: int | None
    to_area: str | None
    logistics_bill_no: str | None
    logistics_company: str | None
    out_trade_value: str | None
    buyer_login_id: str | None
    seller_info: dict[str, Any] | None
    raw_payload: dict[str, Any]


class ParsedRefund(NamedTuple):
    refund_id: str
    order_id: str | None
    dispute_type: str | None
    title_type: str | None
    detail_url: str | None
    raw_payload: dict[str, Any]


def _parse_cn_datetime(value: Any) -> datetime | None:
    """'yyyy-MM-dd HH:mm:ss'（北京时间）→ UTC aware datetime。"""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.strptime(value.strip(), "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=CN_TZ
        )
    except ValueError:
        return None
    return parsed.astimezone(UTC)


def _parse_epoch_ms(value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        ms = int(value)
    except (TypeError, ValueError):
        return None
    if ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


def _parse_cents(value: Any) -> int | None:
    """金额为分的字符串/数字 → int；空值 → None。"""
    if value is None or value == "":
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _inner_payload(body: dict[str, Any]) -> dict[str, Any] | None:
    """解开 data.data.result 二次序列化字符串，返回内层 dict。"""
    result = body.get("data", {}).get("data", {}).get("result")
    if not isinstance(result, str) or not result:
        return None
    try:
        parsed = json.loads(result)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def parse_order_list_payload(
    body: dict[str, Any], *, report: OrderWriteReport | None = None
) -> list[ParsedOrder]:
    """buyerOrderList 一页响应 → 订单头列表。结构不符抛 ValueError。"""
    inner = _inner_payload(body)
    if inner is None:
        raise ValueError("order_list: data.data.result missing or invalid")
    inner_data = inner.get("data")
    orders = inner_data.get("data") if isinstance(inner_data, dict) else None
    if not isinstance(orders, list):
        raise ValueError("order_list: inner data.data is not a list")

    if report is not None:
        report.received = len(orders)
    parsed_orders: list[ParsedOrder] = []
    for order in orders:
        if not isinstance(order, dict):
            continue
        order_id = str(order.get("idStr") or order.get("id") or "")
        if not order_id:
            continue
        entries = order.get("orderEntries")
        parsed_orders.append(
            ParsedOrder(
                order_id=order_id,
                status=_opt_str(order.get("status")),
                status_label=_opt_str(order.get("statusLabel")),
                gmt_create=_parse_cn_datetime(order.get("gmtCreate")),
                gmt_payment=_parse_epoch_ms(order.get("gmtPayment")),
                sum_payment_cents=_parse_cents(order.get("sumPayment")),
                sum_product_payment_cents=_parse_cents(order.get("sumProductPayment")),
                carriage_cents=_parse_cents(order.get("carriage")),
                seller_info=_opt_dict(order.get("sellerInfo")),
                buyer_info=_opt_dict(order.get("buyerInfo")),
                order_entries=entries if isinstance(entries, list) else None,
                raw_payload=order,
            )
        )
    return parsed_orders


def parse_order_detail_payload(body: dict[str, Any]) -> ParsedOrderDetail:
    """queryorder 详情响应 → 详情。data.model 缺失抛 ValueError。"""
    model = body.get("data", {}).get("model")
    if not isinstance(model, dict):
        raise ValueError("order_detail: data.model missing")
    order_id = str(model.get("id") or "")
    if not order_id:
        raise ValueError("order_detail: model.id missing")
    logistics = model.get("logistics")
    extension_info = model.get("extensionInfo")
    seller_info = model.get("sellerInfo")
    return ParsedOrderDetail(
        order_id=order_id,
        gmt_create=_parse_cn_datetime(model.get("gmtCreate")),
        gmt_payment=_parse_epoch_ms(model.get("gmtPayment"))
        or _parse_cn_datetime(model.get("gmtPayment")),
        gmt_goods_send=_parse_cn_datetime(model.get("gmtGoodsSend"))
        or _parse_epoch_ms(model.get("gmtGoodsSend")),
        carriage_cents=_parse_cents(model.get("carriage")),
        to_area=_opt_str(model.get("toArea")),
        logistics_bill_no=_opt_str(logistics.get("billNo"))
        if isinstance(logistics, dict)
        else None,
        logistics_company=_opt_str(logistics.get("logisticsCompanyName"))
        if isinstance(logistics, dict)
        else None,
        out_trade_value=_opt_str(extension_info.get("outTradeValue"))
        if isinstance(extension_info, dict)
        else None,
        buyer_login_id=_opt_str(model.get("buyerLoginId")),
        seller_info=_opt_dict(seller_info),
        raw_payload=model,
    )


def parse_refund_list_payload(body: dict[str, Any]) -> list[ParsedRefund]:
    """refundList 一页响应 → 退款单列表。兼容 cardBlocks 与 result 字符串。"""
    data = body.get("data", {}).get("data")
    if not isinstance(data, dict):
        raise ValueError("refund_list: data.data missing")
    records: Any = None
    result = data.get("result")
    if isinstance(result, str) and result:
        try:
            inner = json.loads(result)
            inner_data = inner.get("data") if isinstance(inner, dict) else None
            records = inner_data.get("data") if isinstance(inner_data, dict) else None
        except json.JSONDecodeError:
            records = None
    if records is None:
        for key in ("cardBlocks", "list", "refundList", "data"):
            if isinstance(data.get(key), list):
                records = data[key]
                break
    if records is None:
        raise ValueError("refund_list: no record list found")

    parsed_refunds: list[ParsedRefund] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        refund_id = str(
            record.get("refundId")
            or record.get("refundIdStr")
            or record.get("idStr")
            or record.get("id")
            or ""
        )
        if not refund_id:
            continue
        parsed_refunds.append(
            ParsedRefund(
                refund_id=refund_id,
                order_id=_opt_str(record.get("orderId")),
                dispute_type=_opt_str(record.get("disputeType")),
                title_type=_opt_str(record.get("titleType")),
                detail_url=_opt_str(record.get("detailUrl")),
                raw_payload=record,
            )
        )
    return parsed_refunds


def _opt_str(value: Any) -> str | None:
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return None
    return str(value).strip() or None


def _opt_dict(value: Any) -> dict[str, Any] | None:
    return value if isinstance(value, dict) and value else None
