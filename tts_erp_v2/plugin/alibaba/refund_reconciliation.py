"""同一采购账号、同一订单的 1688 退款证据。只核对件数，不推断到账。"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from datetime import datetime
from typing import Any, NamedTuple

from .refund_values import number, obj, stamp, string

_CONFLICTS = {
    "duplicate_entry_id",
    "quantity_conflict",
    "card_status_conflict",
    "card_order_conflict",
    "refund_count_conflict",
    "refund_status_conflict",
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
        for claim in _claims(obj(row))
        if (rid := claim.refund_id)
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
    if value in {"refundclosed", "refundclose", "退款关闭"}:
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


class _Claim(NamedTuple):
    source: str
    refund_id: str | None
    status: str | None
    phase: str
    carried: bool


def _claims(row: dict) -> list[_Claim]:
    """常规与售后退款独立取值，禁止把某笔申请的编号与另一笔的状态拼在一起。"""
    extension = row.get("entryExtension")
    ext = obj(extension)
    carried = obj(row.get("_erpCarriedRefundAt"))
    if extension is not None and not isinstance(extension, dict):
        return [_Claim("regular", None, None, "unknown", False)]
    complaint = (
        ext.get("afterSaleComplaintDoing") is True
        or ext.get("refundComplaintDoing") is True
    )
    claims = []
    for source, suffix in (("regular", ""), ("afterSale", "ForAs")):
        rid = _id(ext, "refundId" + suffix)
        raw = ext.get("refundStatus" + suffix)
        status = string(raw)
        malformed = raw is not None and not isinstance(raw, str)
        if not (rid or status or malformed):
            continue
        phase = _phase(status)
        if not status and not malformed:
            phase = "processing" if complaint else "missing"
        claims.append(_Claim(source, rid, status, phase, source in carried))
    if not claims and complaint:
        claims.append(_Claim("regular", None, None, "processing", False))
    return claims


def _conflicting_claims(claims: Iterable[_Claim]) -> bool:
    phases: dict[str, str] = {}
    for claim in claims:
        if (
            claim.carried
            or not claim.refund_id
            or claim.phase in {"unknown", "missing"}
        ):
            continue
        if phases.setdefault(claim.refund_id, claim.phase) != claim.phase:
            return True
    return False


def _card_reason(
    claim: _Claim,
    cards: dict[str, tuple[str | None, datetime | None]],
    issues: dict[str, str],
    order_at: datetime | None,
) -> str | None:
    rid = claim.refund_id
    if not rid:
        return None
    if rid not in cards:
        return issues.get(rid, "missing_card")
    title, card_at = cards[rid]
    phase = _phase(title)
    if phase == "unknown":
        return "unknown_card_status"
    if claim.phase in {"unknown", "missing", phase}:
        return None
    if phase == "processing" and _older(card_at, order_at):
        return "stale_card"
    return "card_status_conflict"


def _entry(
    row: dict | None,
    detail: dict | None,
    entry_id: str | None,
    duplicate: bool,
    claims: list[_Claim],
    cards: dict[str, tuple[str | None, datetime | None]],
    card_order_issues: dict[str, str],
    order_at: datetime | None,
    detail_at: datetime | None,
) -> dict:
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
    # 沿用的旧证据仅供查看，不用于判定新状态或比较卡片时间。
    carried = obj(obj(row).get("_erpCarriedRefundAt"))
    if carried:
        reasons.append("stale_refund_evidence")
    phases = set()
    for claim in claims:
        if claim.carried:
            continue
        phases.add(claim.phase)
        if claim.phase in {"missing", "unknown"}:
            reasons.append(f"{claim.phase}_refund_status")
        if reason := _card_reason(claim, cards, card_order_issues, order_at):
            reasons.append(reason)
    if _conflicting_claims(claims):
        reasons.append("refund_status_conflict")

    # refundCount 是商品行合计。两笔申请涉及同一行时，只核对一次件数。
    if count and quantity and count > quantity:
        reasons.append("refund_count_conflict")
    elif "success" in phases:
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
    elif row is not None and not carried and phases <= {"closed"} and count:
        reasons.append("refund_count_conflict")

    # 只有有证据的件数才能判定全退/部分退。缺卡和已被同号成功行取代的旧卡只作提示。
    if _CONFLICTS.intersection(reasons):
        status = "conflict"
    elif set(reasons) - _WARNINGS:
        status = "incomplete"
    elif "processing" in phases:
        status = "processing"
    elif "success" in phases:
        status = "full_refund" if count == quantity else "partial_refund"
    else:
        status = "no_refund"
    # 旧接口优先返回常规申请；仅售后时，整对回填以兼容现有调用方。
    primary = claims[0] if claims else None
    entry = {
        "entryId": entry_id,
        "quantity": quantity,
        "refundId": primary.refund_id if primary else None,
        "refundStatus": primary.status if primary else None,
        "refundCount": count,
        "status": status,
        "reasons": list(dict.fromkeys(reasons)),
    }
    if claims and claims[-1].source == "afterSale":
        entry["refundIdForAs"] = claims[-1].refund_id
        entry["refundStatusForAs"] = claims[-1].status
    return entry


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
    refunds = [_claims(obj(order)) for _, order, _ in pairs]
    entries = [
        _entry(
            order,
            detail,
            key,
            bool(key and (order_counts[key] > 1 or detail_counts[key] > 1)),
            claims,
            card_map,
            card_order_issues or {},
            order_captured_at,
            detail_captured_at,
        )
        for (key, order, detail), claims in zip(pairs, refunds, strict=True)
    ]

    reasons: list[str] = []
    if not orders:
        reasons.append("missing_order_entries")
    all_claims = [claim for group in refunds for claim in group]
    if card_map.keys() - {claim.refund_id for claim in all_claims}:
        reasons.append("unmatched_card")
    statuses = {entry["status"] for entry in entries}
    if reasons:
        statuses.add("incomplete")
    # 一笔退款可涉及多行，同一申请的状态应一致，退款件数则各自独立。
    for entry in entries:
        reasons.extend(entry["reasons"])
    if _conflicting_claims(all_claims):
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
