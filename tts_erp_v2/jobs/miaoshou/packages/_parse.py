"""上游包裹 payload 的纯解析与类型转换（时间、金额、字符串、字段来源）。"""


from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from ._constants import _MIAOSHOU_TZ


def _parse_datetime(value: Any) -> datetime | None:
    """Parse Miaoshou wall-clock timestamps as China time and store UTC."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        normalized = value.strip().replace("T", " ").split(".")[0]
        parsed = None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(normalized, fmt).replace(tzinfo=_MIAOSHOU_TZ)
                break
            except ValueError:
                continue
        if parsed is None:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_MIAOSHOU_TZ)
    return parsed.astimezone(UTC)


def _to_decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except Exception:  # noqa: BLE001
        return None


def _string(value: Any) -> str | None:
    return str(value) if value not in (None, "") else None


def _parse_package(
    package: dict[str, Any], *, source_endpoint: str
) -> dict[str, Any] | None:
    package_id = _string(package.get("opOrderPackageId"))
    if package_id is None:
        return None
    order_info = package.get("orderInfo")
    if not isinstance(order_info, dict):
        order_info = {}
    logistics = package.get("logisticsAgentProductInfo")
    if not isinstance(logistics, dict) or not logistics:
        logistics = package.get("opOrderPackageToPlatformLastMile")
    if not isinstance(logistics, dict):
        logistics = {}

    tracking_number = (
        package.get("logisticsNo")
        or logistics.get("logisticsNo")
        or logistics.get("platformPackageNo")
    )
    logistics_product_id = logistics.get("logisticsAgentProductId")
    if logistics_product_id in (None, ""):
        logistics_product_id = logistics.get("logisticsAgentId")

    field_sources = {
        "platform": (package, "platform"),
        "site": (package, "site"),
        "shop_id": (package, "shopId"),
        "shop_name": (package, "shopName"),
        "shop_nick": (package, "shopNick"),
        "app_package_no": (package, "appPackageNo"),
        "app_package_status": (package, "appPackageStatus"),
        "app_package_status_text": (package, "appPackageStatusText"),
        "platform_package_status": (package, "platformPackageStatus"),
        "fulfillment_type": (package, "fulfillmentType"),
        "platform_order_sn": (order_info, "platformOrderSn"),
        "platform_order_status": (order_info, "platformOrderStatus"),
        "currency": (order_info, "currency"),
        "source_created_at": (order_info, "gmtOrderStart"),
        "source_updated_at": (order_info, "gmtOrderModified"),
        "shipped_at": (order_info, "gmtDelivery"),
    }
    provided_fields = {
        column for column, (source, key) in field_sources.items() if key in source
    }
    if "logisticsNo" in package or any(
        key in logistics for key in ("logisticsNo", "platformPackageNo")
    ):
        provided_fields.add("logistics_no")
    if any(key in logistics for key in ("logisticsCompany",)):
        provided_fields.add("logistics_company")
    if any(key in logistics for key in ("logisticsAgentProductId", "logisticsAgentId")):
        provided_fields.add("logistics_product_id")
    if "productName" in logistics:
        provided_fields.add("logistics_product_name")
    for column, key in (
        ("order_info", "orderInfo"),
        ("consignee_info", "consigneeInfo"),
        ("logistics_info", "logisticsAgentProductInfo"),
        ("last_mile_info", "opOrderPackageToPlatformLastMile"),
    ):
        if key in package:
            provided_fields.add(column)

    values = {
        "external_package_id": package_id,
        "source_endpoint": source_endpoint,
        "platform": _string(package.get("platform")),
        "site": _string(package.get("site")),
        "shop_id": _string(package.get("shopId")),
        "shop_name": _string(package.get("shopName")),
        "shop_nick": _string(package.get("shopNick")),
        "app_package_no": _string(package.get("appPackageNo")),
        "app_package_status": _string(package.get("appPackageStatus")),
        "app_package_status_text": _string(package.get("appPackageStatusText")),
        "platform_package_status": _string(package.get("platformPackageStatus")),
        "fulfillment_type": _string(package.get("fulfillmentType")),
        "platform_order_sn": _string(order_info.get("platformOrderSn")),
        "platform_order_status": _string(order_info.get("platformOrderStatus")),
        "currency": _string(order_info.get("currency")),
        "logistics_no": _string(tracking_number),
        "logistics_company": _string(logistics.get("logisticsCompany")),
        "logistics_product_id": _string(logistics_product_id),
        "logistics_product_name": _string(logistics.get("productName")),
        "source_created_at": _parse_datetime(order_info.get("gmtOrderStart")),
        "source_updated_at": _parse_datetime(order_info.get("gmtOrderModified")),
        "shipped_at": _parse_datetime(order_info.get("gmtDelivery")),
        "order_info": order_info or None,
        "consignee_info": package.get("consigneeInfo")
        if isinstance(package.get("consigneeInfo"), dict)
        else None,
        "logistics_info": package.get("logisticsAgentProductInfo")
        if isinstance(package.get("logisticsAgentProductInfo"), dict)
        else None,
        "last_mile_info": package.get("opOrderPackageToPlatformLastMile")
        if isinstance(package.get("opOrderPackageToPlatformLastMile"), dict)
        else None,
        "raw_payload": package,
        "provided_fields": provided_fields,
        "items_present": isinstance(package.get("items"), list),
        "items_invalid": "items" in package
        and not isinstance(package.get("items"), list),
        "items": package.get("items") if isinstance(package.get("items"), list) else [],
        "gifts_present": isinstance(package.get("giftItems"), list),
        "gifts_invalid": "giftItems" in package
        and not isinstance(package.get("giftItems"), list),
        "gifts": package.get("giftItems")
        if isinstance(package.get("giftItems"), list)
        else [],
    }
    return values
