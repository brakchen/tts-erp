"""同一采购账号、同一订单的 1688 退款证据。只核对件数，不推断到账。"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from .refund_values import number, obj, stamp, string

_CONFLICTS = {
    "duplicate_entry_id",
    "quantity_conflict",
    "card_status_conflict",
    "card_order_conflict",
    "refund_count_conflict",
}
_WARNINGS = {"stale_card", "missing_card"}


def _id(row: dict, key: str) -> str | None:
    # 浏览器可能已对数字版长 ID 舍入，优先使用平台给出的字符串版本。
    value = row.get(key)
    if type(value) is int and value > 0:
        value = str(value)
    return string(row.get(key + "Str")) or string(value)


def refund_ids(order_entries: Any) -> set[str]:
    """按与核对相同的规则提取退款号，用于查询订单号缺失或不符的卡片。"""
    if not isinstance(order_entries, list):
        return set()
    return {
        rid
        for row in order_entries
        if (rid := _id(obj(obj(row).get("entryExtension")), "refundId"))
    }


def _quantity(value: Any) -> int | None:
    if isinstance(value, dict):
        value = value.get("realAmountStr") or value.get("realAmount")
    # 列表用 quantity.realAmountStr，详情多为 "1.0"。非整件不能直接比 refundCount。
    match = re.fullmatch(r"([0-9]{1,16})(?:\.0+)?", str(value))
    return (number(match[1]) or None) if match else None


def _phase(status: str | None) -> str:
    value = (status or "").lower()
    if value in {"refundsuccess", "退款成功", "已退款"}:
        return "success"
    if value in {"refundclosed", "退款关闭"}:
        return "closed"
    if value in {
        "waitselleragree",
        "商家拒绝退款待修改",
        "待寄回退货",
        "待买家退货",
        "退款处理中",
    }:
        return "processing"
    return "unknown"


def _older(before: datetime | None, after: datetime | None) -> bool:
    return before is not None and after is not None and before < after


def _entry(
    row: dict | None,
    detail: dict | None,
    entry_id: str | None,
    duplicate: bool,
    cards: dict[str, tuple[str | None, datetime | None]],
    card_order_issues: dict[str, str],
    order_at: datetime | None,
    detail_at: datetime | None,
) -> dict:
    extension = obj(row).get("entryExtension")
    ext = obj(extension)
    refund_id = _id(ext, "refundId")
    raw_status = string(ext.get("refundStatus"))
    phase = _phase(raw_status)
    malformed = (extension is not None and not isinstance(extension, dict)) or (
        ext.get("refundStatus") is not None and not isinstance(ext["refundStatus"], str)
    )
    if not raw_status and not malformed:
        if (
            ext.get("afterSaleComplaintDoing") is True
            or ext.get("refundComplaintDoing") is True
        ):
            phase = "processing"
        elif not refund_id:
            phase = "none"

    ordered = _quantity(obj(row).get("quantity"))
    detailed = _quantity(obj(detail).get("quantity"))
    quantity = ordered if obj(row).get("quantity") is not None else detailed
    count = number(obj(detail).get("refundCount"))
    reasons: list[str] = []

    if row is None:
        reasons.append("missing_order_entry")
    if entry_id is None:
        reasons.append("missing_entry_id")
    if duplicate:
        reasons.append("duplicate_entry_id")
    if "quantity" in obj(detail) and detailed is None:
        reasons.append("invalid_detail_quantity")
    if ordered and detailed and ordered != detailed:
        reasons.append("quantity_conflict")
    if phase == "unknown":
        reasons.append(
            "unknown_refund_status"
            if raw_status or malformed
            else "missing_refund_status"
        )

    # 只比较同一退款申请，不能用同单另一笔售后卡片补全或覆盖当前行。
    if refund_id and refund_id in cards:
        title, card_at = cards[refund_id]
        card_phase = _phase(title)
        if card_phase == "unknown":
            reasons.append("unknown_card_status")
        elif phase != "unknown" and card_phase != phase:
            if card_phase == "processing" and _older(card_at, order_at):
                reasons.append("stale_card")
            else:
                reasons.append("card_status_conflict")
    elif refund_id:
        reasons.append(card_order_issues.get(refund_id, "missing_card"))

    if count and quantity and count > quantity:
        reasons.append("refund_count_conflict")
    elif phase == "success":
        if not quantity:
            reasons.append("missing_quantity")
        if count is None:
            reasons.append("missing_refund_count")
        elif not count:
            reasons.append(
                "stale_detail"
                if _older(detail_at, order_at)
                else "refund_count_conflict"
            )
    elif row is not None and phase in {"none", "closed"} and count:
        reasons.append("refund_count_conflict")

    # 只有有证据的件数才能判定全退/部分退。缺卡和已被同号成功行取代的旧卡只作提示。
    if _CONFLICTS.intersection(reasons):
        status = "conflict"
    elif set(reasons) - _WARNINGS:
        status = "incomplete"
    elif phase == "success":
        status = "full_refund" if count == quantity else "partial_refund"
    elif phase == "processing":
        status = "processing"
    else:
        status = "no_refund"
    return {
        "entryId": entry_id,
        "quantity": quantity,
        "refundId": refund_id,
        "refundStatus": raw_status,
        "refundCount": count,
        "status": status,
        "reasons": reasons,
    }


def _overall(statuses: set[str]) -> str:
    for status in ("conflict", "incomplete", "processing", "partial_refund"):
        if status in statuses:
            return status
    if statuses == {"full_refund", "no_refund"}:
        return "partial_refund"
    return "full_refund" if "full_refund" in statuses else "no_refund"


def reconcile_order(
    *,
    order_entries: Any,
    order_captured_at: datetime | None,
    detail_payload: Any,
    detail_captured_at: datetime | None,
    cards: Iterable[tuple[str, str | None, datetime | None]],
    card_order_issues: dict[str, str] | None = None,
) -> dict:
    """调用方按 (account_id, order_id) 隔离三个来源。每个退款号可以关联多行。"""
    orders = order_entries if isinstance(order_entries, list) else []
    raw_details = obj(detail_payload).get("orderEntries")
    details = raw_details if isinstance(raw_details, list) else []
    card_map = {rid: (string(title), at) for rid, title, at in cards}
    by_order = [(_id(obj(row), "entryId"), obj(row)) for row in orders]
    by_detail = [(_id(obj(row), "id"), obj(row)) for row in details]
    order_counts = Counter(key for key, _ in by_order)
    detail_counts = Counter(key for key, _ in by_detail)
    # 不按位置配对，不把缺失/重复的行号当成同一行。
    matched: dict[str | None, dict] = {
        key: row
        for key, row in by_detail
        if key and detail_counts[key] == 1 and order_counts[key] == 1
    }
    # 孤立或重复的明细仍展示原件数，不将其分摊给订单行。
    pairs: list[tuple[str | None, dict | None, dict | None]] = [
        (key, row, matched.get(key)) for key, row in by_order
    ]
    pairs.extend((key, None, row) for key, row in by_detail if key not in matched)
    entries = [
        _entry(
            order,
            detail,
            key,
            bool(key and (order_counts[key] > 1 or detail_counts[key] > 1)),
            card_map,
            card_order_issues or {},
            order_captured_at,
            detail_captured_at,
        )
        for key, order, detail in pairs
    ]

    reasons: list[str] = []
    if not orders:
        reasons.append("missing_order_entries")
    if card_map.keys() - {entry["refundId"] for entry in entries}:
        reasons.append("unmatched_card")
    statuses = {entry["status"] for entry in entries}
    if reasons:
        statuses.add("incomplete")
    # 一笔退款可涉及多行，同一申请的状态应一致，退款件数则各自独立。
    phases: dict[str, set[str]] = {}
    for entry in entries:
        reasons.extend(entry["reasons"])
        phase = _phase(entry["refundStatus"])
        if entry["refundId"] and phase != "unknown":
            phases.setdefault(entry["refundId"], set()).add(phase)
    if any(len(values) > 1 for values in phases.values()):
        statuses.add("conflict")
        reasons.append("refund_status_conflict")
    return {
        "status": _overall(statuses),
        "reasons": list(dict.fromkeys(reasons)),
        "orderCapturedAt": stamp(order_captured_at),
        "detailCapturedAt": stamp(detail_captured_at),
        "entries": entries,
        "cards": [
            {"refundId": rid, "titleType": title, "capturedAt": stamp(at)}
            for rid, (title, at) in card_map.items()
        ],
    }
