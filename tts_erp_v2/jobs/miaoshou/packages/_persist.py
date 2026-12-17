"""miaoshou.* 落库：原始包快照、包裹／明细／赠品幂等写入、游标与问题记录。"""


from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import inspect, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.miaoshou import (
    MiaoshouPackage,
    MiaoshouPackageGiftItem,
    MiaoshouPackageItem,
    MiaoshouPackageRawRecord,
    MiaoshouSyncCursor,
    MiaoshouSyncIssue,
)

from ._constants import _CURSOR_OVERLAP, _MIAOSHOU_TZ, RESOURCE
from ._parse import _parse_datetime, _parse_package, _string, _to_decimal


def _schema_ready(session: Session) -> bool:
    """Allow code deployment before the human-operated production migration."""
    return inspect(session.get_bind()).has_table("packages", schema="miaoshou")


def _load_modified_cursor(session: Session, *, credential_id: int) -> str | None:
    value = session.execute(
        select(MiaoshouSyncCursor.cursor_value)
        .where(MiaoshouSyncCursor.credential_id == credential_id)
        .where(MiaoshouSyncCursor.resource == RESOURCE)
    ).scalar_one_or_none()
    parsed = _parse_datetime(value)
    if parsed is None:
        return value
    overlapped = parsed - _CURSOR_OVERLAP
    return overlapped.astimezone(_MIAOSHOU_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _save_modified_cursor(
    session: Session, *, credential_id: int, value: datetime
) -> None:
    local_value = value.astimezone(_MIAOSHOU_TZ).strftime("%Y-%m-%d %H:%M:%S")
    try:
        cursor_epoch_ms = int(value.timestamp() * 1000)
    except (OverflowError, ValueError):
        cursor_epoch_ms = None
    stmt = pg_insert(MiaoshouSyncCursor).values(
        credential_id=credential_id,
        resource=RESOURCE,
        cursor_value=local_value,
        cursor_epoch_ms=cursor_epoch_ms,
    )
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=["credential_id", "resource"],
            set_={
                "cursor_value": local_value,
                "cursor_epoch_ms": cursor_epoch_ms,
                "updated_at": datetime.now(UTC),
            },
        )
    )


def _record_issue(
    session: Session,
    *,
    credential_id: int,
    issue_type: str,
    external_id: str | None,
    details: dict[str, Any],
) -> MiaoshouSyncIssue:
    existing = (
        session.execute(
            select(MiaoshouSyncIssue)
            .where(MiaoshouSyncIssue.credential_id == credential_id)
            .where(MiaoshouSyncIssue.resource == RESOURCE)
            .where(MiaoshouSyncIssue.issue_type == issue_type)
            .where(MiaoshouSyncIssue.external_id == external_id)
            .where(MiaoshouSyncIssue.resolved_at.is_(None))
            .limit(1)
        )
        .scalars()
        .first()
    )
    if existing is not None:
        existing.detected_at = datetime.now(UTC)
        existing.details = details
        return existing
    row = MiaoshouSyncIssue(
        credential_id=credential_id,
        resource=RESOURCE,
        issue_type=issue_type,
        external_id=external_id,
        details=details,
        detected_at=datetime.now(UTC),
    )
    session.add(row)
    session.flush()
    return row


def _resolve_issues(session: Session, *, credential_id: int, external_id: str) -> None:
    rows = session.execute(
        select(MiaoshouSyncIssue)
        .where(MiaoshouSyncIssue.credential_id == credential_id)
        .where(MiaoshouSyncIssue.resource == RESOURCE)
        .where(MiaoshouSyncIssue.external_id == external_id)
        .where(MiaoshouSyncIssue.resolved_at.is_(None))
    ).scalars()
    resolved_at = datetime.now(UTC)
    for row in rows:
        row.resolved_at = resolved_at


def _record_raw_payload(
    session: Session,
    *,
    credential_id: int,
    package: dict[str, Any],
    endpoint: str,
) -> MiaoshouPackageRawRecord:
    canonical = json.dumps(package, ensure_ascii=False, sort_keys=True)
    row = MiaoshouPackageRawRecord(
        credential_id=credential_id,
        external_package_id=_string(package.get("opOrderPackageId")),
        endpoint=endpoint,
        payload=package,
        payload_hash=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        captured_at=datetime.now(UTC),
    )
    session.add(row)
    session.flush()
    return row


def _upsert_package(
    session: Session,
    *,
    credential_id: int,
    raw_record_id: int,
    parsed: dict[str, Any],
) -> MiaoshouPackage:
    excluded = {
        "provided_fields",
        "items_present",
        "items_invalid",
        "items",
        "gifts_present",
        "gifts_invalid",
        "gifts",
    }
    values = {
        "credential_id": credential_id,
        "raw_record_id": raw_record_id,
        **{key: value for key, value in parsed.items() if key not in excluded},
        "synced_at": datetime.now(UTC),
    }
    update_values = {
        "raw_record_id": raw_record_id,
        "source_endpoint": parsed["source_endpoint"],
        "raw_payload": parsed["raw_payload"],
        "synced_at": values["synced_at"],
    }
    update_values.update(
        {key: values[key] for key in parsed["provided_fields"] if key in values}
    )
    stmt = pg_insert(MiaoshouPackage).values(**values)
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=["credential_id", "external_package_id"],
            set_=update_values,
        )
    )
    return session.execute(
        select(MiaoshouPackage)
        .where(MiaoshouPackage.credential_id == credential_id)
        .where(MiaoshouPackage.external_package_id == parsed["external_package_id"])
    ).scalar_one()


def _upsert_items(
    session: Session,
    *,
    package_id: int,
    external_package_id: str,
    items: list[Any],
    credential_id: int,
) -> tuple[int, int]:
    written = 0
    issues = 0
    active_ids: list[str] = []
    # The whole item list is written with ONE multi-values INSERT (see
    # below). Keyed by the external item id, so a repeated id keeps its
    # last occurrence - exactly what the sequential upserts produced.
    pending: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            issues += 1
            _record_issue(
                session,
                credential_id=credential_id,
                issue_type="PACKAGE_ITEM_PARSE_FAILED",
                external_id=external_package_id,
                details={"item": repr(item)[:300]},
            )
            continue
        external_id = _string(item.get("opOrderPackageItemId"))
        if external_id is None:
            issues += 1
            _record_issue(
                session,
                credential_id=credential_id,
                issue_type="PACKAGE_ITEM_MISSING_ID",
                external_id=external_package_id,
                details={"item_keys": list(item.keys())[:30]},
            )
            continue
        active_ids.append(external_id)
        values = {
            "package_id": package_id,
            "external_package_item_id": external_id,
            "external_order_item_id": _string(item.get("opOrderItemId")),
            "platform_order_item_index": _string(item.get("platformOrderItemIndex")),
            "platform_product_id": _string(item.get("platformItemId")),
            "platform_sku_id": _string(item.get("platformSkuId")),
            "platform_item_num": _string(item.get("platformItemNum")),
            "platform_outer_sku_id": _string(item.get("platformOuterSkuId")),
            "title": _string(item.get("title")),
            "sku_name": _string(item.get("skuSubName")),
            "quantity": _to_decimal(item.get("quantity")),
            "original_price": _to_decimal(item.get("originalPrice")),
            "discounted_price": _to_decimal(item.get("discountedPrice")),
            "image_url": _string(item.get("picUrl")),
            "original_image_url": _string(item.get("originalPicUrl")),
            "raw_payload": item,
            "active": True,
            "removed_at": None,
            "synced_at": datetime.now(UTC),
        }
        pending[external_id] = values
        written += 1
    if pending:
        # One multi-values INSERT instead of one statement per item. The
        # conflict target (package_id, external_package_item_id) is
        # overwritten with every other column, so the last occurrence of a
        # repeated id wins - the same outcome the sequential upserts had.
        insert_stmt = pg_insert(MiaoshouPackageItem).values(list(pending.values()))
        update_columns = [
            key
            for key in next(iter(pending.values()))
            if key not in ("package_id", "external_package_item_id")
        ]
        session.execute(
            insert_stmt.on_conflict_do_update(
                index_elements=["package_id", "external_package_item_id"],
                set_={key: insert_stmt.excluded[key] for key in update_columns},
            )
        )
    stale = update(MiaoshouPackageItem).where(
        MiaoshouPackageItem.package_id == package_id,
        MiaoshouPackageItem.active.is_(True),
    )
    if active_ids:
        stale = stale.where(
            MiaoshouPackageItem.external_package_item_id.not_in(active_ids)
        )
    session.execute(stale.values(active=False, removed_at=datetime.now(UTC)))
    return written, issues


def _upsert_gifts(
    session: Session,
    *,
    package_id: int,
    external_package_id: str,
    gifts: list[Any],
    credential_id: int,
) -> tuple[int, int]:
    written = 0
    issues = 0
    active_ids: list[str] = []
    # The whole gift list is written with ONE multi-values INSERT (see
    # below). Keyed by the external gift id, so a repeated id keeps its
    # last occurrence - exactly what the sequential upserts produced.
    pending: dict[str, dict[str, Any]] = {}
    for gift in gifts:
        if not isinstance(gift, dict):
            issues += 1
            continue
        external_id = _string(gift.get("opOrderPackageGiftId"))
        if external_id is None:
            issues += 1
            _record_issue(
                session,
                credential_id=credential_id,
                issue_type="PACKAGE_GIFT_MISSING_ID",
                external_id=external_package_id,
                details={"gift_keys": list(gift.keys())[:30]},
            )
            continue
        active_ids.append(external_id)
        values = {
            "package_id": package_id,
            "external_gift_item_id": external_id,
            "goods_id": _string(gift.get("goodsId")),
            "goods_sku_id": _string(gift.get("goodsSkuId")),
            "goods_name": _string(gift.get("goodsName")),
            "item_num": _string(gift.get("itemNum")),
            "sku_name": _string(gift.get("goodsSkuSubName")),
            "goods_sku_outer_id": _string(gift.get("goodsSkuOuterId")),
            "quantity": _to_decimal(gift.get("quantity")),
            "original_price": _to_decimal(gift.get("originalPrice")),
            "discounted_price": _to_decimal(gift.get("discountedPrice")),
            "image_url": _string(gift.get("picUrl")),
            "raw_payload": gift,
            "active": True,
            "removed_at": None,
            "synced_at": datetime.now(UTC),
        }
        pending[external_id] = values
        written += 1
    if pending:
        # One multi-values INSERT instead of one statement per gift. The
        # conflict target (package_id, external_gift_item_id) is
        # overwritten with every other column, so the last occurrence of a
        # repeated id wins - the same outcome the sequential upserts had.
        insert_stmt = pg_insert(MiaoshouPackageGiftItem).values(list(pending.values()))
        update_columns = [
            key
            for key in next(iter(pending.values()))
            if key not in ("package_id", "external_gift_item_id")
        ]
        session.execute(
            insert_stmt.on_conflict_do_update(
                index_elements=["package_id", "external_gift_item_id"],
                set_={key: insert_stmt.excluded[key] for key in update_columns},
            )
        )
    stale = update(MiaoshouPackageGiftItem).where(
        MiaoshouPackageGiftItem.package_id == package_id,
        MiaoshouPackageGiftItem.active.is_(True),
    )
    if active_ids:
        stale = stale.where(
            MiaoshouPackageGiftItem.external_gift_item_id.not_in(active_ids)
        )
    session.execute(stale.values(active=False, removed_at=datetime.now(UTC)))
    return written, issues


def _persist_package(
    session: Session,
    *,
    package: dict[str, Any],
    credential_id: int,
    source_endpoint: str,
) -> tuple[int, int, int, int]:
    raw = _record_raw_payload(
        session,
        credential_id=credential_id,
        package=package,
        endpoint=source_endpoint,
    )
    parsed = _parse_package(package, source_endpoint=source_endpoint)
    if parsed is None:
        _record_issue(
            session,
            credential_id=credential_id,
            issue_type="PACKAGE_MISSING_ID",
            external_id=None,
            details={"package_keys": list(package.keys())[:30]},
        )
        return 0, 0, 0, 1
    row = _upsert_package(
        session,
        credential_id=credential_id,
        raw_record_id=raw.id,
        parsed=parsed,
    )
    items_written = 0
    gifts_written = 0
    issues = 0
    if parsed["items_invalid"]:
        _record_issue(
            session,
            credential_id=credential_id,
            issue_type="PACKAGE_ITEMS_INVALID",
            external_id=parsed["external_package_id"],
            details={"value_type": type(package.get("items")).__name__},
        )
        issues += 1
    elif parsed["items_present"]:
        items_written, item_issues = _upsert_items(
            session,
            package_id=row.id,
            external_package_id=parsed["external_package_id"],
            items=parsed["items"],
            credential_id=credential_id,
        )
        issues += item_issues
    if parsed["gifts_invalid"]:
        _record_issue(
            session,
            credential_id=credential_id,
            issue_type="PACKAGE_GIFTS_INVALID",
            external_id=parsed["external_package_id"],
            details={"value_type": type(package.get("giftItems")).__name__},
        )
        issues += 1
    elif parsed["gifts_present"]:
        gifts_written, gift_issues = _upsert_gifts(
            session,
            package_id=row.id,
            external_package_id=parsed["external_package_id"],
            gifts=parsed["gifts"],
            credential_id=credential_id,
        )
        issues += gift_issues
    if issues == 0:
        _resolve_issues(
            session,
            credential_id=credential_id,
            external_id=parsed["external_package_id"],
        )
    return 1, items_written, gifts_written, issues
