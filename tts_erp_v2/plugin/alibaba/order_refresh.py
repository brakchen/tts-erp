"""处理被严格覆盖条件拦下、仅缺少退款快照的完整订单行。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .refund_reconciliation import _id, _quantity
from .refund_values import obj, string

CARRIED_AT = "_erpCarriedRefundAt"
REFUND_FIELDS = (
    ("regular", "refundId", "refundStatus"),
    ("afterSale", "refundIdForAs", "refundStatusForAs"),
)


@dataclass
class OrderWriteReport:
    """单页诊断只记录数量。复查单号只回传给提交本页的插件。"""

    received: int = 0
    parsed: int = 0
    duplicates: int = 0
    stale: int = 0
    skipped: int = 0
    carried: int = 0
    recheck: set[str] = field(default_factory=set)

    def counts(self) -> dict[str, int]:
        return {
            "orders_received": self.received,
            "orders_parsed": self.parsed,
            "orders_duplicate": self.duplicates,
            "orders_stale": self.stale,
            "orders_incomplete": self.skipped,
            "orders_carried": self.carried,
            "orders_recheck": len(self.recheck),
        }


def source_entries(entries: list | None) -> list | None:
    """只允许服务端标记沿用的证据，raw_payload 仍完整保留上游报文。"""
    if entries is None:
        return None
    return [
        {k: v for k, v in row.items() if k != CARRIED_AT}
        if isinstance(row, dict) and CARRIED_AT in row
        else row
        for row in entries
    ]


def _restore_line(
    previous: dict, incoming: dict, at: str | None, *, changed: bool
) -> dict | None:
    """退款号和状态按渠道整组沿用，绝不替另一申请填状态。"""
    old = obj(previous.get("entryExtension"))
    ext = incoming.get("entryExtension")
    if ext is not None and not isinstance(ext, dict):
        return None
    current = obj(ext).copy()
    timestamps = {}
    prior = obj(previous.get(CARRIED_AT))
    for channel, rid, phase in REFUND_FIELDS:
        old_id, old_phase = _id(old, rid), string(old.get(phase))
        new_id, new_phase = _id(current, rid), string(current.get(phase))
        if new_id and new_phase:
            continue
        if not old_id and not old_phase:
            if new_id or new_phase:
                return None
            continue
        # 残缺新申请、缺号的状态均不能借用旧申请字段。
        if not old_id or not old_phase or new_phase or new_id not in (None, old_id):
            return None
        if (
            any(current.get(k) not in (None, "") for k in (rid, rid + "Str"))
            and not new_id
        ):
            return None
        if current.get(phase) not in (None, ""):
            return None
        # 同号换渠道已在原子更新时检查；未通过说明新状态残缺或有冲突，
        # 不能再复制旧字段，制造两笔同号记录。
        if any(
            _id(current, other) == old_id
            for _, other, _ in REFUND_FIELDS
            if other != rid
        ):
            return None
        # 成功或关闭的退款凭据消失，又没有新的主状态时仍保留旧快照。
        if not changed and old_phase != "waitselleragree":
            return None
        for key in (rid, rid + "Str", phase):
            current.pop(key, None)
            if key in old:
                current[key] = old[key]
        timestamps[channel] = prior.get(channel, at)
    if timestamps:
        return {**incoming, "entryExtension": current, CARRIED_AT: timestamps}
    return incoming


def preserve_refunds(
    previous: list | None,
    incoming: Any,
    *,
    previous_at: datetime | None,
    status: str | None,
    previous_status: str | None,
) -> list[dict] | None:
    """仅对逐行唯一匹配、有效订单状态且件数未变的快照尝试补全。"""
    if not status or not isinstance(previous, list) or not isinstance(incoming, list):
        return None
    by_id = {_id(obj(row), "entryId"): row for row in previous}
    if None in by_id or len(by_id) != len(previous) or len(incoming) != len(previous):
        return None
    at = previous_at.astimezone(UTC).isoformat() if previous_at else None
    merged = []
    for row in incoming:
        old = by_id.pop(_id(obj(row), "entryId"), None)
        if not old:
            return None
        quantity = _quantity(row.get("quantity"))
        if not quantity or quantity != _quantity(old.get("quantity")):
            return None
        updated = _restore_line(old, row, at, changed=status != previous_status)
        if updated is None:
            return None
        merged.append(updated)
    return merged if any(CARRIED_AT in row for row in merged) else None
