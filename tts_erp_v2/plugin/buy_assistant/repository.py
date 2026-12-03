"""buy-assistant 插件台账的持久化。

退款管理：全站共享一份列表，created_by 仅记录创建者用于展示溯源。
供应商支揽率：插件在 1688 图搜页查询/上报详情页 shopcard 数据，
seller_user_id 唯一；zhil_rate / shop_name / shop_data 变化时写日志。
所有函数不 commit，由 HTTP 层控制事务边界。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, NamedTuple

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.plugin import (
    BuyAssistantRefund,
    BuyAssistantSupplier,
    BuyAssistantSupplierLog,
)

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

MAX_SUPPLIER_NAMES_PER_QUERY = 200


class SupplierRecordIn(NamedTuple):
    seller_user_id: str
    shop_name: str
    zhil_rate: str
    seller_member_id: str | None = None
    offer_id: str | None = None
    shop_data: list[dict[str, Any]] | None = None


class SupplierUpsertResult(NamedTuple):
    created: list[str]
    updated: list[str]
    unchanged: list[str]
    logged: int


def _supplier_snapshot(row: BuyAssistantSupplier) -> dict[str, Any]:
    return {
        "zhilRate": row.zhil_rate,
        "shopName": row.shop_name,
        "sellerMemberId": row.seller_member_id,
        "lastOfferId": row.last_offer_id,
        "shopData": row.shop_data,
    }


def list_suppliers_by_names(
    session: Session, *, names: list[str]
) -> list[BuyAssistantSupplier]:
    """按店铺名批量查询供应商记录（全站共享台账）。"""
    if not names:
        return []
    stmt = select(BuyAssistantSupplier).where(
        BuyAssistantSupplier.shop_name.in_(names)
    )
    return list(session.execute(stmt).scalars())


def upsert_suppliers(
    session: Session,
    *,
    created_by: str,
    records: list[SupplierRecordIn],
) -> SupplierUpsertResult:
    """按 seller_user_id upsert；zhil_rate / shop_name / shop_data 变化时写日志。"""
    now = datetime.now(UTC)
    created: list[str] = []
    updated: list[str] = []
    unchanged: list[str] = []
    logged = 0

    # 同一批次重复 seller_user_id 去重，后者覆盖前者
    deduped: dict[str, SupplierRecordIn] = {}
    for rec in records:
        deduped[rec.seller_user_id] = rec
    if not deduped:
        return SupplierUpsertResult(created=created, updated=updated,
                                    unchanged=unchanged, logged=logged)

    stmt = select(BuyAssistantSupplier).where(
        BuyAssistantSupplier.seller_user_id.in_(list(deduped))
    )
    existing = {
        row.seller_user_id: row for row in session.execute(stmt).scalars()
    }

    for uid, rec in deduped.items():
        row = existing.get(uid)
        if row is None:
            session.add(
                BuyAssistantSupplier(
                    seller_user_id=uid,
                    seller_member_id=rec.seller_member_id,
                    shop_name=rec.shop_name,
                    last_offer_id=rec.offer_id,
                    zhil_rate=rec.zhil_rate,
                    shop_data=rec.shop_data,
                    created_by=created_by,
                )
            )
            created.append(uid)
            continue

        before = _supplier_snapshot(row)
        changed = (
            row.zhil_rate != rec.zhil_rate
            or row.shop_name != rec.shop_name
            or row.shop_data != rec.shop_data
        )
        # 相同值不赋值，避免无变化也触发 UPDATE 从而刷新 updated_at
        if row.zhil_rate != rec.zhil_rate:
            row.zhil_rate = rec.zhil_rate
        if row.shop_name != rec.shop_name:
            row.shop_name = rec.shop_name
        if row.shop_data != rec.shop_data:
            row.shop_data = rec.shop_data
        if row.seller_member_id != rec.seller_member_id:
            row.seller_member_id = rec.seller_member_id
        if row.last_offer_id != rec.offer_id:
            row.last_offer_id = rec.offer_id
        session.flush()
        if changed:
            session.add(
                BuyAssistantSupplierLog(
                    supplier_id=row.id,
                    before_data=before,
                    after_data=_supplier_snapshot(row),
                    changed_by=created_by,
                    created_at=now,
                )
            )
            logged += 1
            updated.append(uid)
        else:
            unchanged.append(uid)

    return SupplierUpsertResult(created=created, updated=updated,
                                unchanged=unchanged, logged=logged)
