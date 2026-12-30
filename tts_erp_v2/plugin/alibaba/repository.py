"""alibaba-collector 数据的持久化：幂等 upsert + 覆盖查询。

所有函数不 commit，由 HTTP/intake 层控制事务边界。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import and_, case, cast, column, func, null, or_, select, text
from sqlalchemy.dialects.postgresql import JSONB, Insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.plugin import (
    AlibabaOrder,
    AlibabaOrderDetail,
    AlibabaRefund,
)
from tts_erp_v2.plugin.alibaba.order_refresh import (
    REFUND_FIELDS,
    OrderWriteReport,
    preserve_refunds,
    source_entries,
)
from tts_erp_v2.plugin.alibaba.parser import (
    ParsedOrder,
    ParsedOrderDetail,
    ParsedRefund,
)


class HasDataDomain(StrEnum):
    ORDERS = "orders"
    ORDER_DETAILS = "order_details"
    REFUNDS = "refunds"


_DOMAIN_ID_COLUMNS = {
    HasDataDomain.ORDERS: (AlibabaOrder, AlibabaOrder.order_id),
    HasDataDomain.ORDER_DETAILS: (AlibabaOrderDetail, AlibabaOrderDetail.order_id),
    HasDataDomain.REFUNDS: (AlibabaRefund, AlibabaRefund.refund_id),
}


def has_data_bulk(
    session: Session,
    *,
    account_id: str,
    domain: str,
    ids: list[str],
) -> dict[str, bool]:
    """批量查业务表存在性：id → bool，插件只对缺口发请求。"""
    model, id_column = _DOMAIN_ID_COLUMNS[HasDataDomain(domain)]
    stmt = select(id_column).where(
        model.account_id == account_id,
        id_column.in_(ids),
    )
    covered = set(session.execute(stmt).scalars())
    return {order_id: order_id in covered for order_id in ids}


def _page_batches(values: list[dict[str, Any]], key: str) -> list[list[dict[str, Any]]]:
    """同页重复的键分批按原顺序补正，避免单次 INSERT 更新同一行两次。"""
    batches: list[list[dict[str, Any]]] = []
    seen: dict[str, int] = {}
    for row in sorted(values, key=lambda row: row[key]):
        n = seen.get(row[key], 0)
        if n == len(batches):
            batches.append([])
        batches[n].append(row)
        seen[row[key]] = n + 1

    return batches


def _write_order_page(
    session: Session,
    stmt: Insert,
    values: list[dict[str, Any]],
    report: OrderWriteReport,
) -> int:
    """先严格覆盖。只有未通过保护的行才需要额外读取和逐行合并。"""
    written: set[str] = set()
    batches = _page_batches(values, "order_id")
    report.parsed = len(values)
    report.duplicates = len(values) - len(batches[0])
    for batch in batches:
        applied = set(session.scalars(stmt.values(batch)))
        written.update(applied)
        report.recheck.difference_update(applied)
        if len(applied) == len(batch):
            continue
        skipped = {v["order_id"]: v for v in batch if v["order_id"] not in applied}
        # ON CONFLICT ... DO UPDATE WHERE 即使因条件不符未写入，也已锁住对应行。
        # 在同一事务内读取冲突行，补全后再走相同时间和完整性检查。
        old = session.execute(
            select(
                AlibabaOrder.order_id,
                AlibabaOrder.status,
                AlibabaOrder.order_entries,
                AlibabaOrder.captured_at,
            ).where(
                AlibabaOrder.account_id == batch[0]["account_id"],
                AlibabaOrder.order_id.in_(skipped.keys()),
            )
        )
        repairs = []
        for oid, status, entries, at in old:
            row = skipped[oid]
            if at and at > row["captured_at"]:
                report.stale += 1
                continue
            report.recheck.add(oid)
            merged = preserve_refunds(
                entries,
                row["order_entries"],
                previous_at=at,
                status=row["status"],
                previous_status=status,
            )
            if merged is not None:
                repairs.append({**row, "order_entries": merged})
        if repairs:
            repaired = set(session.scalars(stmt.values(repairs)))
            written.update(repaired)
            report.carried += len(repaired)
    report.skipped = len(report.recheck - written)
    return len(written)


def _current_or_newer(previous: Any, incoming: Any) -> Any:
    return or_(previous.is_(None), incoming >= previous)


def _keeps_entries(previous: Any, incoming: Any, *, detail: bool) -> Any:
    """订单行和采集时间是一份证据。只要旧行的关键信息有缺失，就不推进整份快照。"""

    def array(value: Any) -> Any:
        # 历史 JSONB 列可能为 SQL NULL、JSON null 或非数组。
        return case((func.jsonb_typeof(value) == "array", value), else_=cast([], JSONB))

    def field(entry: Any, *path: str) -> Any:
        return func.nullif(func.btrim(func.jsonb_extract_path_text(entry, *path)), "")

    def identifier(entry: Any, *path: str) -> Any:
        return func.coalesce(
            field(entry, *path[:-1], path[-1] + "Str"), field(entry, *path)
        )

    def keeps(old: Any, new: Any) -> Any:
        return or_(old.is_(None), new.is_not(None))

    def quantity(entry: Any) -> Any:
        value = func.coalesce(
            field(entry, "quantity", "realAmountStr"),
            field(entry, "quantity", "realAmount"),
            field(entry, "quantity"),
        )
        # 文本、数字或列表中的数量对象；空对象和非整件都不能代替原有整件数。
        return func.substring(value, r"^0*[1-9][0-9]*(?:[.]0+)?$")

    def refund_evidence(entry: Any, rid: str, phase: str) -> tuple[Any, Any]:
        # JSON false、对象等转为文本后也是非空字符串，不能用来替换既有凭据。
        def typed(key: str, *types: str) -> Any:
            path = ("entryExtension", key)
            kind = func.jsonb_typeof(func.jsonb_extract_path(entry, *path))
            return case((kind.in_(types), field(entry, *path)))

        return (
            func.coalesce(typed(rid + "Str", "string"), typed(rid, "string", "number")),
            typed(phase, "string"),
        )

    def evidence(entry: Any) -> tuple[Any, ...]:
        if detail:
            return quantity(entry), func.substring(
                field(entry, "refundCount"), r"^[0-9]{1,16}$"
            )
        return (
            quantity(entry),
            *(
                value
                for _, rid, phase in REFUND_FIELDS
                for value in refund_evidence(entry, rid, phase)
            ),
        )

    old = func.jsonb_array_elements(array(previous)).table_valued(
        column("value", JSONB)
    )
    new = func.jsonb_array_elements(array(incoming)).table_valued(
        column("value", JSONB)
    )
    a, b = old.c.value, new.c.value
    key = "id" if detail else "entryId"
    old_id, new_id = identifier(a, key), identifier(b, key)
    before, after = evidence(a), evidence(b)
    # 忽略历史空行，旧版无 ID 但有件数或退款证据的商品行仍逐条保留。
    required = or_(old_id.is_not(None), *(value.is_not(None) for value in before))
    observed = or_(new_id.is_not(None), *(value.is_not(None) for value in after))
    # 旧快照中的重复 ID 只算一行，允许后续完整快照纠正；新快照不能新增重复 ID。
    minimum = (
        select(
            func.count(old_id.distinct())
            + func.count().filter(old_id.is_(None), required)
        )
        .select_from(old)
        .scalar_subquery()
    )
    valid_count = (
        select(
            and_(
                func.count(new_id) == func.count(new_id.distinct()),
                func.count().filter(observed) >= minimum,
            )
        )
        .select_from(new)
        .scalar_subquery()
    )

    # 按商品行 ID 验证，不依赖数组顺序。重复的旧行各自已有的证据都不能缺失。
    match = and_(
        or_(old_id.is_(None), new_id == old_id),
        *(keeps(x, y) for x, y in zip(before, after, strict=True)),
    )
    if not detail:
        # 同笔申请可从普通退款移到售后或反向移动。仅同一行、同号且另一侧
        # 完全为空时接受新渠道，不能覆盖另一笔申请或拼接残缺状态。
        def empty_channel(entry: Any, channel: tuple[str, str, str]) -> Any:
            _, rid, phase = channel
            return and_(
                identifier(entry, "entryExtension", rid).is_(None),
                field(entry, "entryExtension", phase).is_(None),
            )

        old_claims = (before[1:3], before[3:])
        new_claims = (after[1:3], after[3:])

        def moved(source: int, target: int) -> Any:
            old_refund, old_phase = old_claims[source]
            new_refund, new_phase = new_claims[target]
            return and_(
                empty_channel(a, REFUND_FIELDS[target]),
                empty_channel(b, REFUND_FIELDS[source]),
                old_refund == new_refund,
                old_phase.is_not(None),
                func.lower(new_phase).in_(
                    (
                        "refundsuccess",
                        "refundclose",
                        "refundclosed",
                        "waitselleragree",
                        "退款成功",
                        "已退款",
                        "退款关闭",
                        "商家拒绝退款待修改",
                        "待寄回退货",
                        "待买家退货",
                        "退款处理中",
                    )
                ),
            )

        match = or_(
            match,
            and_(
                old_id == new_id, before[0] == after[0], or_(moved(0, 1), moved(1, 0))
            ),
        )
    missing = (
        select(1).select_from(old.outerjoin(new, match)).where(required, b.is_(None))
    )
    return and_(valid_count, ~missing.exists())


def upsert_orders(
    session: Session,
    *,
    account_id: str,
    trade_status: str | None,
    orders: list[ParsedOrder],
    captured_at: datetime,
    report: OrderWriteReport | None = None,
) -> int:
    """订单头幂等 upsert；返回写入行数。重复上报刷新可变字段。"""
    if not orders:
        return 0
    now = datetime.now(UTC)
    values = [
        {
            "account_id": account_id,
            "order_id": order.order_id,
            "status": order.status,
            "status_label": order.status_label,
            "trade_status": trade_status,
            "gmt_create": order.gmt_create,
            "gmt_payment": order.gmt_payment,
            "sum_payment_cents": order.sum_payment_cents,
            "sum_product_payment_cents": order.sum_product_payment_cents,
            "carriage_cents": order.carriage_cents,
            "seller_info": order.seller_info or null(),
            "buyer_info": order.buyer_info or null(),
            "order_entries": source_entries(order.order_entries)
            if order.order_entries is not None
            else null(),
            "raw_payload": order.raw_payload,
            "captured_at": captured_at,
            "updated_at": now,
        }
        for order in orders
    ]
    stmt = pg_insert(AlibabaOrder)
    stmt = stmt.on_conflict_do_update(
        constraint="uq_alibaba_orders_account_order",
        where=and_(
            _current_or_newer(AlibabaOrder.captured_at, stmt.excluded.captured_at),
            or_(AlibabaOrder.status.is_(None), stmt.excluded.status.is_not(None)),
            _keeps_entries(
                AlibabaOrder.order_entries, stmt.excluded.order_entries, detail=False
            ),
        ),
        set_={
            "gmt_create": func.coalesce(
                AlibabaOrder.gmt_create, stmt.excluded.gmt_create
            ),
            "status": stmt.excluded.status,
            "status_label": case(
                (
                    stmt.excluded.status == AlibabaOrder.status,
                    func.coalesce(
                        stmt.excluded.status_label, AlibabaOrder.status_label
                    ),
                ),
                else_=stmt.excluded.status_label,
            ),
            "trade_status": stmt.excluded.trade_status,
            "gmt_payment": func.coalesce(
                stmt.excluded.gmt_payment, AlibabaOrder.gmt_payment
            ),
            "sum_payment_cents": func.coalesce(
                stmt.excluded.sum_payment_cents, AlibabaOrder.sum_payment_cents
            ),
            "sum_product_payment_cents": func.coalesce(
                stmt.excluded.sum_product_payment_cents,
                AlibabaOrder.sum_product_payment_cents,
            ),
            "carriage_cents": func.coalesce(
                stmt.excluded.carriage_cents, AlibabaOrder.carriage_cents
            ),
            "seller_info": func.coalesce(
                stmt.excluded.seller_info, AlibabaOrder.seller_info
            ),
            "buyer_info": func.coalesce(
                stmt.excluded.buyer_info, AlibabaOrder.buyer_info
            ),
            "order_entries": stmt.excluded.order_entries,
            "raw_payload": stmt.excluded.raw_payload,
            "captured_at": stmt.excluded.captured_at,
            "updated_at": stmt.excluded.updated_at,
        },
    )
    return _write_order_page(
        session,
        stmt.returning(AlibabaOrder.order_id),
        values,
        report or OrderWriteReport(),
    )


def upsert_order_detail(
    session: Session,
    *,
    account_id: str,
    detail: ParsedOrderDetail,
    captured_at: datetime,
) -> int:
    """订单详情幂等 upsert（按 account_id+order_id）；返回写入行数。"""
    now = datetime.now(UTC)
    values = {
        "account_id": account_id,
        "order_id": detail.order_id,
        "gmt_create": detail.gmt_create,
        "gmt_payment": detail.gmt_payment,
        "gmt_goods_send": detail.gmt_goods_send,
        "carriage_cents": detail.carriage_cents,
        "to_area": detail.to_area,
        "logistics_bill_no": detail.logistics_bill_no,
        "logistics_company": detail.logistics_company,
        "out_trade_value": detail.out_trade_value,
        "buyer_login_id": detail.buyer_login_id,
        "seller_info": detail.seller_info or null(),
        "raw_payload": detail.raw_payload,
        "captured_at": captured_at,
        "updated_at": now,
    }
    stmt = pg_insert(AlibabaOrderDetail).values([values])
    stmt = stmt.on_conflict_do_update(
        constraint="uq_alibaba_order_details_account_order",
        where=and_(
            _current_or_newer(
                AlibabaOrderDetail.captured_at, stmt.excluded.captured_at
            ),
            _keeps_entries(
                AlibabaOrderDetail.raw_payload["orderEntries"],
                stmt.excluded.raw_payload["orderEntries"],
                detail=True,
            ),
        ),
        set_={
            "gmt_create": func.coalesce(
                stmt.excluded.gmt_create, AlibabaOrderDetail.gmt_create
            ),
            "gmt_payment": func.coalesce(
                stmt.excluded.gmt_payment, AlibabaOrderDetail.gmt_payment
            ),
            "gmt_goods_send": func.coalesce(
                stmt.excluded.gmt_goods_send, AlibabaOrderDetail.gmt_goods_send
            ),
            "carriage_cents": func.coalesce(
                stmt.excluded.carriage_cents, AlibabaOrderDetail.carriage_cents
            ),
            "to_area": func.coalesce(stmt.excluded.to_area, AlibabaOrderDetail.to_area),
            "logistics_bill_no": func.coalesce(
                stmt.excluded.logistics_bill_no, AlibabaOrderDetail.logistics_bill_no
            ),
            "logistics_company": func.coalesce(
                stmt.excluded.logistics_company, AlibabaOrderDetail.logistics_company
            ),
            "out_trade_value": func.coalesce(
                stmt.excluded.out_trade_value, AlibabaOrderDetail.out_trade_value
            ),
            "buyer_login_id": func.coalesce(
                stmt.excluded.buyer_login_id, AlibabaOrderDetail.buyer_login_id
            ),
            "seller_info": func.coalesce(
                stmt.excluded.seller_info, AlibabaOrderDetail.seller_info
            ),
            "raw_payload": stmt.excluded.raw_payload,
            "captured_at": stmt.excluded.captured_at,
            "updated_at": stmt.excluded.updated_at,
        },
    )
    return len(session.scalars(stmt.returning(AlibabaOrderDetail.id)).all())


def upsert_refunds(
    session: Session,
    *,
    account_id: str,
    refunds: list[ParsedRefund],
    captured_at: datetime,
) -> int:
    """退款单幂等 upsert；返回写入行数。"""
    if not refunds:
        return 0
    now = datetime.now(UTC)
    values = [
        {
            "account_id": account_id,
            "refund_id": refund.refund_id,
            "order_id": refund.order_id,
            "dispute_type": refund.dispute_type,
            "title_type": refund.title_type,
            "detail_url": refund.detail_url,
            "raw_payload": refund.raw_payload,
            "captured_at": captured_at,
            "updated_at": now,
        }
        for refund in refunds
    ]
    stmt = pg_insert(AlibabaRefund)
    stmt = stmt.on_conflict_do_update(
        constraint="uq_alibaba_refunds_account_refund",
        where=and_(
            _current_or_newer(AlibabaRefund.captured_at, stmt.excluded.captured_at),
            or_(
                AlibabaRefund.title_type.is_(None),
                stmt.excluded.title_type.is_not(None),
            ),
        ),
        set_={
            "order_id": func.coalesce(stmt.excluded.order_id, AlibabaRefund.order_id),
            "dispute_type": func.coalesce(
                stmt.excluded.dispute_type, AlibabaRefund.dispute_type
            ),
            "title_type": stmt.excluded.title_type,
            "detail_url": func.coalesce(
                stmt.excluded.detail_url, AlibabaRefund.detail_url
            ),
            "raw_payload": stmt.excluded.raw_payload,
            "captured_at": stmt.excluded.captured_at,
            "updated_at": stmt.excluded.updated_at,
        },
    )
    written: set[int] = set()
    for batch in _page_batches(values, "refund_id"):
        written.update(session.scalars(stmt.values(batch).returning(AlibabaRefund.id)))
    return len(written)


# ── record_dump_health ──────────────────────────────────────────────
# 与 plugin.orders.repository.record_dump_health 同构，但归因到
# alibaba-sync，避免健康日志混进 order-sync 的统计。

_SQL_INSERT_DUMP_HEALTH = """
INSERT INTO plugin.plugin_logs (
    seller_id,
    advertiser_id,
    plugin_version,
    plugin_name,
    level,
    message,
    context,
    occurred_at
) VALUES (
    :seller_id,
    :advertiser_id,
    :plugin_version,
    :plugin_name,
    :level,
    :message,
    :context,
    :occurred_at
)
"""


def record_dump_health(
    sess: Session,
    *,
    shop_id: str,
    domain: str,
    endpoint: str,
    rows_written: int,
    parse_error_class: str | None,
    captured_at: datetime,
    report: OrderWriteReport | None = None,
    collector: dict[str, str] | None = None,
) -> None:
    """Write per-domain dump health metric to plugin.plugin_logs.

    Called as part of the dump transaction (before sess.commit).
    """
    level = "info" if rows_written > 0 and not parse_error_class else "warn"
    context = {
        "domain": domain,
        "shop_id": shop_id,
        "endpoint": endpoint,
        "rows_written": rows_written,
        "parse_error_class": parse_error_class,
        "captured_at": captured_at.isoformat(),
        "server_received_at": datetime.now(UTC).isoformat(),
    }
    if collector:
        context["collector"] = collector
    if report and not parse_error_class:
        context.update(report.counts())
        if report.recheck or report.received > report.parsed:
            level = "warn"
    message = f"dump_processed domain={domain} rows={rows_written}" + (
        f" parse_error={parse_error_class}" if parse_error_class else ""
    )
    sess.execute(
        text(_SQL_INSERT_DUMP_HEALTH),
        {
            "seller_id": shop_id,
            "advertiser_id": "",
            "plugin_version": "alibaba-sync-v1",
            "plugin_name": "alibaba-sync",
            "level": level,
            "message": message,
            "context": json.dumps(context, ensure_ascii=False),
            "occurred_at": captured_at,
        },
    )
