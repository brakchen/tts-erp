"""buy-assistant 插件台账的持久化。

退款管理：全站共享一份列表，created_by 仅记录创建者用于展示溯源。
供应商支揽率：插件在 1688 图搜页查询/上报详情页 shopcard 数据，
seller_identity（有数字 userId 用 user:<userId>，否则 member:<登录名>）唯一；
seller_user_id 可空，seller_member_id 为上报原始串（b2b 后缀可能变化）。
zhil_rate / shop_name / shop_data 变化时写日志。
支揽率数据 7 天有效：updated_at 超过 SUPPLIER_RETENTION_DAYS 未刷新的行由
定时任务软删（deleted_at），插件重新上报同一身份时自动复活。
所有函数不 commit，由 HTTP 层控制事务边界。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple

from sqlalchemy import (
    BigInteger,
    any_,
    bindparam,
    delete,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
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

# 支揽率数据有效期：超过 7 天未刷新（updated_at）的记录由定时任务软删
SUPPLIER_RETENTION_DAYS = 7


class SupplierRecordIn(NamedTuple):
    shop_name: str
    zhil_rate: str
    seller_member_id: str
    seller_user_id: str | None = None
    offer_id: str | None = None
    shop_data: list[dict[str, Any]] | None = None


class SupplierUpsertResult(NamedTuple):
    created: list[str]
    updated: list[str]
    unchanged: list[str]
    logged: int


def _supplier_label(user_id: str | None, member_id: str) -> str:
    """结果列表元素：有数字 userId 用 userId，登录名身份回退 memberId。"""
    return user_id or member_id


def _supplier_identity(rec: SupplierRecordIn) -> str:
    """稳定身份：广告位卡用数字 userId（memberId 后缀可能漂移），否则用登录名。"""
    if rec.seller_user_id:
        return f"user:{rec.seller_user_id}"
    return f"member:{rec.seller_member_id}"


def _supplier_snapshot(row: BuyAssistantSupplier) -> dict[str, Any]:
    return {
        "zhilRate": row.zhil_rate,
        "shopName": row.shop_name,
        "sellerUserId": row.seller_user_id,
        "sellerMemberId": row.seller_member_id,
        "lastOfferId": row.last_offer_id,
        "shopData": row.shop_data,
    }


def list_suppliers_by_names(
    session: Session, *, names: list[str]
) -> list[BuyAssistantSupplier]:
    """按店铺名批量查询；同一店铺名有多行（登录名 / b2b-...）时返回最新一行。

    只返回有效记录（deleted_at IS NULL 且 updated_at 在保留期内）：
    清扫任务每小时跑一次，查询时同样按保留期过滤，清扫间隙内
    已过期但未清扫的行也不会返回给插件。
    """
    if not names:
        return []
    cutoff = datetime.now(UTC) - timedelta(days=SUPPLIER_RETENTION_DAYS)
    stmt = (
        select(BuyAssistantSupplier)
        .where(BuyAssistantSupplier.shop_name.in_(names))
        .where(BuyAssistantSupplier.deleted_at.is_(None))
        .where(BuyAssistantSupplier.updated_at >= cutoff)
        .order_by(
            BuyAssistantSupplier.updated_at.desc(),
            BuyAssistantSupplier.id.desc(),
        )
    )
    latest: dict[str, BuyAssistantSupplier] = {}
    for row in session.execute(stmt).scalars():
        latest.setdefault(row.shop_name, row)
    return [latest[name] for name in names if name in latest]


def soft_delete_stale_suppliers(
    session: Session,
    *,
    retention_days: int = SUPPLIER_RETENTION_DAYS,
    now: datetime | None = None,
) -> int:
    """把 retention_days 天前未刷新的有效行标记 deleted_at（软删），返回条数。

    已软删的行不重复触碰（保留原删除时间）。软删 UPDATE 会经
    fn_touch_updated_at 触发器把 updated_at 刷成删除时间，属预期行为。

    先按主键升序 SELECT FOR UPDATE 锁定过期行再 UPDATE：加锁顺序与
    upsert_suppliers 一致，避免批量上报与清扫各自持锁顺序相反而死锁；
    并发上报持锁的行会等其提交后按最新行重评估过期条件，已被上报
    刷新续期的行跳过不删。
    """
    deleted_at = now or datetime.now(UTC)
    cutoff = deleted_at - timedelta(days=retention_days)
    ids = (
        session.execute(
            select(BuyAssistantSupplier.id)
            .where(BuyAssistantSupplier.deleted_at.is_(None))
            .where(BuyAssistantSupplier.updated_at < cutoff)
            .order_by(BuyAssistantSupplier.id)
            .with_for_update()
        )
        .scalars()
        .all()
    )
    if not ids:
        return 0
    # ANY(BIGINT[]) 整体绑定：IN 列表会展开为每行一个参数，积压超过
    # PostgreSQL 65535 参数上限时清扫会持续失败
    result = session.execute(
        update(BuyAssistantSupplier)
        .where(
            BuyAssistantSupplier.id
            == any_(bindparam("stale_ids", ids, type_=ARRAY(BigInteger)))
        )
        .values(deleted_at=deleted_at)
    )
    return result.rowcount  # type: ignore[union-attr]


def upsert_suppliers(
    session: Session,
    *,
    created_by: str,
    records: list[SupplierRecordIn],
) -> SupplierUpsertResult:
    """按稳定身份 upsert；zhil_rate / shop_name / shop_data 变化时写日志。

    身份有数字 userId 时用 ``user:<userId>``（b2b memberId 后缀漂移不换行），
    登录名身份用 ``member:<login>``。上报的 seller_member_id 原串静默跟随。
    过期软删（deleted_at）的记录由上报复活并重新开始 7 天有效期，
    复活计入 updated；值未变化时不写日志，但同样刷新 updated_at 续期。
    """
    now = datetime.now(UTC)
    created: list[str] = []
    updated: list[str] = []
    unchanged: list[str] = []
    logged = 0

    # 同一批次重复身份去重，后者覆盖前者
    deduped: dict[str, SupplierRecordIn] = {}
    for rec in records:
        deduped[_supplier_identity(rec)] = rec
    if not deduped:
        return SupplierUpsertResult(created=created, updated=updated,
                                    unchanged=unchanged, logged=logged)

    # 行锁与 retention 清扫序列化：清扫先软删时，FOR UPDATE 等其提交后
    # 重读到 deleted_at（本事务随后复活）；反过来清扫的 UPDATE 被本锁阻塞，
    # 等本事务提交后重评估 updated_at —— 已刷新，跳过该行。按主键顺序
    # 加锁，避免多行批量上报与并发批量上报之间死锁。
    stmt = (
        select(BuyAssistantSupplier)
        .where(BuyAssistantSupplier.seller_identity.in_(list(deduped)))
        .order_by(BuyAssistantSupplier.id)
        .with_for_update()
    )
    existing = {
        row.seller_identity: row for row in session.execute(stmt).scalars()
    }

    for identity, rec in deduped.items():
        label = _supplier_label(rec.seller_user_id, rec.seller_member_id)
        row = existing.get(identity)
        if row is None:
            session.add(
                BuyAssistantSupplier(
                    seller_user_id=rec.seller_user_id,
                    seller_member_id=rec.seller_member_id,
                    shop_name=rec.shop_name,
                    last_offer_id=rec.offer_id,
                    zhil_rate=rec.zhil_rate,
                    shop_data=rec.shop_data,
                    created_by=created_by,
                )
            )
            created.append(label)
            continue

        # 过期软删的记录由上报复活；触发器刷新 updated_at，有效期重新开始
        resurrected = row.deleted_at is not None
        if resurrected:
            row.deleted_at = None

        before = _supplier_snapshot(row)
        changed = (
            row.zhil_rate != rec.zhil_rate
            or row.shop_name != rec.shop_name
            or row.shop_data != rec.shop_data
        )
        # 相同值不赋值，未变化的字段不进 UPDATE
        if row.zhil_rate != rec.zhil_rate:
            row.zhil_rate = rec.zhil_rate
        if row.shop_name != rec.shop_name:
            row.shop_name = rec.shop_name
        if row.shop_data != rec.shop_data:
            row.shop_data = rec.shop_data
        # 原始 memberId 可能带新的随机后缀，跟随更新但不参与身份
        if row.seller_member_id != rec.seller_member_id:
            row.seller_member_id = rec.seller_member_id
        if row.last_offer_id != rec.offer_id:
            row.last_offer_id = rec.offer_id
        # 每次接受的上报都刷新时间戳：updated_at 即最近一次变化/上报时间，
        # 7 天保留期与 GET 过滤都以它为准；同值上报仍计 unchanged、不写日志
        row.updated_at = now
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
            updated.append(label)
        elif resurrected:
            # 值没变化不写日志，但复活本身是状态更新
            updated.append(label)
        else:
            unchanged.append(label)

    return SupplierUpsertResult(created=created, updated=updated,
                                unchanged=unchanged, logged=logged)
