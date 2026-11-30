"""buy-assistant 插件「退款管理」台账的持久化。

全站共享一份列表：ERP 数据查看页（cookie 会话）与插件（API key）读写
同一份台账，created_by 仅记录创建者用于展示溯源。
所有函数不 commit，由 HTTP 层控制事务边界。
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


def list_refunds(session: Session, *, limit: int = 1000) -> list[BuyAssistantRefund]:
    """按创建时间倒序返回退款记录（全站共享列表）。"""
    stmt = (
        select(BuyAssistantRefund)
        .order_by(BuyAssistantRefund.created_at.desc(), BuyAssistantRefund.id.desc())
        .limit(limit)
    )
    return list(session.execute(stmt).scalars())


def add_refunds(
    session: Session,
    *,
    created_by: str,
    records: list[RefundRecordIn],
) -> RefundAddResult:
    """按 order_no 幂等 upsert；重复单号不覆盖已有状态。"""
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
                "order_no": rec.order_no,
                "returned": rec.returned,
                "source": rec.source,
                "created_by": created_by,
                "created_at": rec.created_at or now,
                "updated_at": now,
            }
            for rec in deduped
        ]
    )
    stmt = stmt.on_conflict_do_nothing(
        constraint="uq_buy_assistant_refunds_order_no"
    ).returning(BuyAssistantRefund.order_no)
    inserted = set(session.execute(stmt).scalars())
    for rec in deduped:
        (added if rec.order_no in inserted else existing).append(rec.order_no)
    return RefundAddResult(added=added, existing=existing)


def set_returned(
    session: Session, *, order_no: str, returned: bool
) -> BuyAssistantRefund | None:
    """勾选/取消「已退货」；记录不存在返回 None。"""
    stmt = select(BuyAssistantRefund).where(BuyAssistantRefund.order_no == order_no)
    row = session.execute(stmt).scalar_one_or_none()
    if row is None:
        return None
    row.returned = returned
    session.flush()
    # updated_at 由 fn_touch_updated_at 触发器在库内刷新，回读让响应拿到新值
    session.refresh(row, attribute_names=["updated_at"])
    return row


def delete_refund(session: Session, *, order_no: str) -> bool:
    """删除一条记录；不存在返回 False。"""
    stmt = delete(BuyAssistantRefund).where(BuyAssistantRefund.order_no == order_no)
    result = session.execute(stmt)
    return result.rowcount > 0  # type: ignore[union-attr]
