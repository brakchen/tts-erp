"""buy-assistant 插件「退款管理」台账的持久化。

记录归属调用方 API key（owner_key_hash），同一团队共用一把 key 即共享
同一份列表。所有函数不 commit，由 HTTP 层控制事务边界。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import NamedTuple

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.plugin import BuyAssistantRefund

MAX_ORDER_NO_LEN = 64


class RefundRecordIn(NamedTuple):
    order_no: str
    returned: bool = False
    source: str = "manual"
    created_at: datetime | None = None


class RefundAddResult(NamedTuple):
    added: list[str]
    existing: list[str]


def list_refunds(
    session: Session, *, owner_key_hash: str, limit: int = 1000
) -> list[BuyAssistantRefund]:
    """按创建时间倒序返回该 key 下的退款记录。"""
    stmt = (
        select(BuyAssistantRefund)
        .where(BuyAssistantRefund.owner_key_hash == owner_key_hash)
        .order_by(BuyAssistantRefund.created_at.desc(), BuyAssistantRefund.id.desc())
        .limit(limit)
    )
    return list(session.execute(stmt).scalars())


def add_refunds(
    session: Session,
    *,
    owner_key_hash: str,
    records: list[RefundRecordIn],
) -> RefundAddResult:
    """按 (owner_key_hash, order_no) 幂等 upsert；重复单号不覆盖已有状态。"""
    now = datetime.now(UTC)
    added: list[str] = []
    existing: list[str] = []
    seen: set[str] = set()
    deduped: list[RefundRecordIn] = []
    for rec in records:
        if rec.order_no in seen:
            existing.append(rec.order_no)
            continue
        seen.add(rec.order_no)
        deduped.append(rec)
    if not deduped:
        return RefundAddResult(added=added, existing=existing)

    stmt = pg_insert(BuyAssistantRefund).values(
        [
            {
                "owner_key_hash": owner_key_hash,
                "order_no": rec.order_no,
                "returned": rec.returned,
                "source": rec.source,
                "created_at": rec.created_at or now,
                "updated_at": now,
            }
            for rec in deduped
        ]
    )
    stmt = stmt.on_conflict_do_nothing(
        constraint="uq_buy_assistant_refunds_owner_order"
    ).returning(BuyAssistantRefund.order_no)
    inserted = set(session.execute(stmt).scalars())
    for rec in deduped:
        (added if rec.order_no in inserted else existing).append(rec.order_no)
    return RefundAddResult(added=added, existing=existing)


def set_returned(
    session: Session, *, owner_key_hash: str, order_no: str, returned: bool
) -> BuyAssistantRefund | None:
    """勾选/取消「已退货」；记录不存在返回 None。"""
    stmt = (
        select(BuyAssistantRefund)
        .where(BuyAssistantRefund.owner_key_hash == owner_key_hash)
        .where(BuyAssistantRefund.order_no == order_no)
    )
    row = session.execute(stmt).scalar_one_or_none()
    if row is None:
        return None
    row.returned = returned
    session.flush()
    return row


def delete_refund(
    session: Session, *, owner_key_hash: str, order_no: str
) -> bool:
    """删除一条记录；不存在返回 False。"""
    stmt = (
        delete(BuyAssistantRefund)
        .where(BuyAssistantRefund.owner_key_hash == owner_key_hash)
        .where(BuyAssistantRefund.order_no == order_no)
    )
    result = session.execute(stmt)
    return result.rowcount > 0  # type: ignore[union-attr]
