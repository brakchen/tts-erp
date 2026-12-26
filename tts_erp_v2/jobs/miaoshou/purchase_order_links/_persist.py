"""采购订单关联落库：原始报文、链接／店铺／订单映射、游标与问题记录。"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import func, inspect, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.commerce import ChannelAccount, SalesOrder
from tts_erp_v2.db.models.miaoshou import (
    MiaoshouPackage,
    MiaoshouPackageItem,
    MiaoshouPurchaseOrderRawRecord,
    MiaoshouSyncCursor,
    MiaoshouSyncIssue,
    MiaoshouTiktokPurchaseOrderLink,
)
from tts_erp_v2.db.models.procurement import ProcurementAccount

from ._constants import (
    _CNY_PURCHASE_PLATFORMS,
    _MIAOSHOU_TZ,
    _REDACT_MARKERS,
    ENDPOINT,
    REDACTED_VALUE,
    RESOURCE,
)


def _schema_ready(session: Session) -> bool:
    """Allow code deployment before the migration is applied."""
    return inspect(session.get_bind()).has_table(
        "tiktok_purchase_order_links", schema="miaoshou"
    )


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text_value = str(value).strip()
    return text_value or None


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _latest_seen_at(*values: datetime | None) -> datetime | None:
    timestamps = [_as_utc(value) for value in values if value is not None]
    return max(timestamps) if timestamps else None


def _parse_purchase_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip().replace("T", " ").split(".")[0]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return (
                datetime.strptime(normalized, fmt)
                .replace(tzinfo=_MIAOSHOU_TZ)
                .astimezone(UTC)
            )
        except ValueError:
            continue
    return None


def _redact_secrets(value: Any) -> Any:
    if isinstance(value, dict):
        result: dict[Any, Any] = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if any(marker in lowered for marker in _REDACT_MARKERS):
                result[key] = REDACTED_VALUE
            else:
                result[key] = _redact_secrets(item)
        return result
    if isinstance(value, list):
        return [_redact_secrets(item) for item in value]
    return value


def _fingerprint(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


# ---- cursors -------------------------------------------------------


def _load_cursors(
    session: Session, *, credential_id: int, resources: tuple[str, ...]
) -> dict[str, str | None]:
    rows = session.execute(
        select(MiaoshouSyncCursor.resource, MiaoshouSyncCursor.cursor_value)
        .where(MiaoshouSyncCursor.credential_id == credential_id)
        .where(MiaoshouSyncCursor.resource.in_(resources))
    ).all()
    return {str(resource): value for resource, value in rows}


def _cursor_epoch_ms(value: str) -> int | None:
    raw = value.strip()
    try:
        if len(raw) == 10:
            day = date.fromisoformat(raw)
            parsed = datetime(day.year, day.month, day.day, tzinfo=_MIAOSHOU_TZ)
        else:
            parsed = _parse_purchase_time(raw)
            if parsed is None:
                return None
        return int(parsed.timestamp() * 1000)
    except (ValueError, OverflowError, OSError):
        return None


def _save_cursor(
    session: Session, *, credential_id: int, resource: str, value: str
) -> None:
    epoch_ms = _cursor_epoch_ms(value)
    stmt = pg_insert(MiaoshouSyncCursor).values(
        credential_id=credential_id,
        resource=resource,
        cursor_value=value,
        cursor_epoch_ms=epoch_ms,
    )
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=["credential_id", "resource"],
            set_={
                "cursor_value": value,
                "cursor_epoch_ms": epoch_ms,
                "updated_at": datetime.now(UTC),
            },
        )
    )


# ---- issues --------------------------------------------------------


def record_issue(
    session: Session,
    *,
    credential_id: int | None,
    issue_type: str,
    external_id: str | None,
    details: dict | None = None,
) -> MiaoshouSyncIssue | None:
    if credential_id is None:
        return None
    now = datetime.now(UTC)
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
        existing.detected_at = now
        if details is not None:
            existing.details = details
        return existing
    row = MiaoshouSyncIssue(
        credential_id=credential_id,
        resource=RESOURCE,
        issue_type=issue_type,
        external_id=external_id,
        details=details,
        detected_at=now,
    )
    session.add(row)
    return row


def _resolve_issues(session: Session, *, credential_id: int, external_id: str) -> int:
    rows = list(
        session.execute(
            select(MiaoshouSyncIssue)
            .where(MiaoshouSyncIssue.credential_id == credential_id)
            .where(MiaoshouSyncIssue.resource == RESOURCE)
            .where(MiaoshouSyncIssue.external_id == external_id)
            .where(MiaoshouSyncIssue.resolved_at.is_(None))
        )
        .scalars()
        .all()
    )
    resolved_at = datetime.now(UTC)
    for row in rows:
        row.resolved_at = resolved_at
    return len(rows)


# ---- raw records ---------------------------------------------------


def _ensure_raw_record(
    session: Session,
    *,
    order: dict[str, Any],
    order_sn: str,
    credential_id: int | None,
    captured_at: datetime,
    source_endpoint: str,
) -> tuple[int, str, datetime, bool]:
    safe_order = _redact_secrets(order)
    payload_hash = _fingerprint(safe_order)
    stmt = (
        pg_insert(MiaoshouPurchaseOrderRawRecord)
        .values(
            credential_id=credential_id,
            external_purchase_order_id=order_sn,
            endpoint=source_endpoint,
            payload=safe_order,
            payload_hash=payload_hash,
            captured_at=captured_at,
        )
        .on_conflict_do_nothing(
            index_elements=[
                "credential_id",
                "external_purchase_order_id",
                "payload_hash",
            ]
        )
        .returning(MiaoshouPurchaseOrderRawRecord.id)
    )
    inserted_id = session.execute(stmt).scalar_one_or_none()
    if inserted_id is not None:
        return int(inserted_id), payload_hash, captured_at, True
    credential_filter = (
        MiaoshouPurchaseOrderRawRecord.credential_id.is_(None)
        if credential_id is None
        else MiaoshouPurchaseOrderRawRecord.credential_id == credential_id
    )
    existing = session.execute(
        select(
            MiaoshouPurchaseOrderRawRecord.id,
            MiaoshouPurchaseOrderRawRecord.captured_at,
        )
        .where(credential_filter)
        .where(MiaoshouPurchaseOrderRawRecord.external_purchase_order_id == order_sn)
        .where(MiaoshouPurchaseOrderRawRecord.payload_hash == payload_hash)
    ).one_or_none()
    if existing is None:
        raise RuntimeError("Miaoshou purchase raw record could not be persisted")
    existing_captured = (
        _as_utc(existing.captured_at)
        if existing.captured_at is not None
        else captured_at
    )
    return int(existing.id), payload_hash, existing_captured, False


# ---- package / store / order mapping -------------------------------


def _extract_pairs(order: dict[str, Any]) -> dict[str, dict[str, Any]]:
    pairs: dict[str, dict[str, Any]] = {}
    packages = order.get("opOrderPackageList")
    if not isinstance(packages, list):
        return pairs
    for package in packages:
        if not isinstance(package, dict):
            continue
        platform = _clean_text(package.get("platform"))
        if platform is None or platform.lower() != "tiktok":
            continue
        platform_order_sn = _clean_text(package.get("platformOrderSn"))
        if platform_order_sn is None:
            continue
        relate_status = _clean_text(package.get("relateStatus"))
        is_active = relate_status == "normal"
        spu_ids: set[str] = set()
        items = package.get("purchaseItems")
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                spu_id = _clean_text(item.get("platformItemId"))
                if spu_id is not None:
                    spu_ids.add(spu_id)
        state = pairs.get(platform_order_sn)
        if state is None:
            pairs[platform_order_sn] = {
                "active": is_active,
                "relate_status": relate_status,
                "shop_name": _clean_text(package.get("shopName")),
                "spu_ids": spu_ids,
            }
        else:
            state["spu_ids"].update(spu_ids)
            if is_active and not state["active"]:
                state["active"] = True
                state["relate_status"] = relate_status
                state["shop_name"] = (
                    _clean_text(package.get("shopName")) or state["shop_name"]
                )
    return pairs


def _load_package_shops(
    session: Session,
    *,
    credential_id: int | None,
    refs: set[tuple[str, str]],
) -> dict[tuple[str, str], set[tuple[str | None, str | None]]]:
    if credential_id is None or not refs:
        return {}
    ordered = sorted(refs)
    shops: dict[tuple[str, str], set[tuple[str | None, str | None]]] = {}
    for offset in range(0, len(ordered), 500):
        chunk = ordered[offset : offset + 500]
        stmt = (
            select(
                MiaoshouPackage.platform_order_sn,
                MiaoshouPackageItem.platform_product_id,
                MiaoshouPackage.shop_id,
                MiaoshouPackage.shop_name,
            )
            .join(
                MiaoshouPackageItem,
                MiaoshouPackageItem.package_id == MiaoshouPackage.id,
            )
            .where(
                MiaoshouPackage.credential_id == credential_id,
                MiaoshouPackage.platform == "tiktok",
                MiaoshouPackageItem.active.is_(True),
                tuple_(
                    MiaoshouPackage.platform_order_sn,
                    MiaoshouPackageItem.platform_product_id,
                ).in_(chunk),
            )
        )
        for order_sn, spu_id, shop_id, shop_name in session.execute(stmt):
            if order_sn and spu_id:
                shops.setdefault((order_sn, spu_id), set()).add(
                    (_clean_text(shop_id), _clean_text(shop_name))
                )
    return shops


def _channel_accounts_by_name(session: Session, name: str) -> list[int]:
    return [
        int(shop_pk)
        for shop_pk in session.execute(
            select(ChannelAccount.id).where(
                ChannelAccount.platform == "tiktok",
                func.lower(ChannelAccount.account_name) == name.lower(),
            )
        )
        .scalars()
        .all()
    ]


def _resolve_pair_mapping(
    session: Session,
    *,
    credential_id: int | None,
    platform_order_sn: str,
    spu_ids: set[str],
    package_shops: dict[tuple[str, str], set[tuple[str | None, str | None]]],
    response_shop_name: str | None = None,
) -> tuple[int | None, int | None, str | None]:
    if credential_id is None:
        return None, None, "missing_credential"
    if not spu_ids:
        return None, None, "missing_package_spu"
    candidate_shop_ids: set[str] = set()
    package_shop_names: set[str] = set()
    for spu_id in sorted(spu_ids):
        found = package_shops.get((platform_order_sn, spu_id), set())
        if not found:
            return None, None, "missing_package_shop"
        shop_ids = {shop_id for shop_id, _ in found if shop_id}
        if len(shop_ids) > 1:
            return None, None, "ambiguous_package_shop"
        candidate_shop_ids.update(shop_ids)
        for _, shop_name in found:
            if shop_name:
                package_shop_names.add(shop_name)
    if len(candidate_shop_ids) > 1:
        return None, None, "ambiguous_package_shop"
    miaoshou_shop_id = next(iter(candidate_shop_ids), None)
    candidate_names: list[str] = []
    for shop_name in sorted(package_shop_names):
        if shop_name not in candidate_names:
            candidate_names.append(shop_name)
    if response_shop_name and response_shop_name not in candidate_names:
        candidate_names.append(response_shop_name)

    matched_shop_pks: set[int] = set()
    for name in candidate_names:
        matched_shop_pks.update(_channel_accounts_by_name(session, name))
    if len(matched_shop_pks) > 1:
        return None, None, "ambiguous_database_shop"
    shop_pk = next(iter(matched_shop_pks), None)
    if shop_pk is None:
        if miaoshou_shop_id is None:
            return None, None, "unmatched_miaoshou_shop"
        account = session.execute(
            select(ProcurementAccount)
            .where(ProcurementAccount.provider == "miaoshou")
            .where(ProcurementAccount.external_account_id == miaoshou_shop_id)
        ).scalar_one_or_none()
        if account is None:
            return None, None, "unmatched_miaoshou_shop"
        if not account.account_name:
            return None, None, "miaoshou_shop_missing_name"
        matched = _channel_accounts_by_name(session, account.account_name)
        if not matched:
            return None, None, "unmatched_database_shop"
        if len(matched) > 1:
            return None, None, "ambiguous_database_shop"
        shop_pk = matched[0]
    orders = (
        session.execute(
            select(SalesOrder.id).where(
                SalesOrder.shop_pk == shop_pk,
                SalesOrder.order_id == platform_order_sn,
            )
        )
        .scalars()
        .all()
    )
    if not orders:
        return None, None, "missing_sales_order"
    if len(orders) > 1:
        return None, None, "ambiguous_sales_order"
    return shop_pk, int(orders[0]), None


# ---- link persistence ----------------------------------------------


def _empty_counts() -> dict[str, int]:
    return {
        "raw_created": 0,
        "raw_reused": 0,
        "links": 0,
        "links_created": 0,
        "links_updated": 0,
        "links_skipped_stale": 0,
        "issues": 0,
        "issues_resolved": 0,
    }


def persist_order(
    session: Session,
    *,
    order: dict,
    credential_id: int | None,
    raw_record: MiaoshouPurchaseOrderRawRecord | None = None,
    captured_at: datetime | None = None,
    source_endpoint: str | None = None,
) -> dict[str, int]:
    """Persist one purchase order's raw payload and link pairs atomically.

    Callers own the surrounding short transaction. ``raw_record=None`` inserts a
    redacted raw payload idempotently; an existing raw record is reused without
    inserting a new row.
    """
    counts = _empty_counts()
    if not isinstance(order, dict):
        return counts
    purchase_platform = _clean_text(order.get("purchasePlatformName"))
    order_sn = _clean_text(order.get("purchaseOrderSn"))
    if order_sn is None:
        if purchase_platform in _CNY_PURCHASE_PLATFORMS:
            counts["issues"] += 1
            record_issue(
                session,
                credential_id=credential_id,
                issue_type="ORDER_LINK_PURCHASE_ID_MISSING",
                external_id=None,
                details={"reason": "missing_purchase_order_sn"},
            )
        return counts
    endpoint = source_endpoint or ENDPOINT
    fallback_captured = (
        _as_utc(captured_at) if captured_at is not None else datetime.now(UTC)
    )
    if raw_record is None:
        raw_id, payload_hash, _, created = _ensure_raw_record(
            session,
            order=order,
            order_sn=order_sn,
            credential_id=credential_id,
            captured_at=fallback_captured,
            source_endpoint=endpoint,
        )
        counts["raw_created"] = int(created)
        counts["raw_reused"] = int(not created)
    else:
        raw_id = int(raw_record.id)
        payload_hash = str(raw_record.payload_hash)

    if purchase_platform not in _CNY_PURCHASE_PLATFORMS:
        return counts
    purchase_order_status = _clean_text(order.get("purchaseOrderStatus"))
    packages = order.get("opOrderPackageList")
    platform_id_missing = False
    if isinstance(packages, list):
        for package in packages:
            if not isinstance(package, dict):
                continue
            platform = _clean_text(package.get("platform"))
            if platform is None or platform.lower() != "tiktok":
                continue
            if _clean_text(package.get("platformOrderSn")) is not None:
                continue
            platform_id_missing = True
            counts["issues"] += 1
            record_issue(
                session,
                credential_id=credential_id,
                issue_type="ORDER_LINK_PLATFORM_ID_MISSING",
                external_id=order_sn,
                details={
                    "purchase_order_sn": order_sn,
                    "reason": "missing_platform_order_sn",
                },
            )
    if not platform_id_missing and credential_id is not None:
        counts["issues_resolved"] += _resolve_issues(
            session, credential_id=credential_id, external_id=order_sn
        )
    source_purchase_at = _parse_purchase_time(order.get("gmtPurchaseOrderStart"))
    pairs = _extract_pairs(order)
    refs = {
        (platform_order_sn, spu_id)
        for platform_order_sn, state in pairs.items()
        for spu_id in state["spu_ids"]
    }
    package_shops = _load_package_shops(session, credential_id=credential_id, refs=refs)
    now = datetime.now(UTC)
    for platform_order_sn in sorted(pairs):
        state = pairs[platform_order_sn]
        lock_key = f"{RESOURCE}:{order_sn}:{platform_order_sn}"
        session.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(lock_key, 0)))
        )
        existing = session.execute(
            select(
                MiaoshouTiktokPurchaseOrderLink,
                MiaoshouPurchaseOrderRawRecord.captured_at,
            )
            .join(
                MiaoshouPurchaseOrderRawRecord,
                MiaoshouPurchaseOrderRawRecord.id
                == MiaoshouTiktokPurchaseOrderLink.raw_record_id,
            )
            .where(MiaoshouTiktokPurchaseOrderLink.purchase_order_sn == order_sn)
            .where(
                MiaoshouTiktokPurchaseOrderLink.platform_order_sn == platform_order_sn
            )
        ).first()
        if existing is not None:
            existing_link, existing_captured = existing
            existing_freshness = _latest_seen_at(
                existing_captured,
                existing_link.last_seen_at,
                existing_link.removed_at,
            )
            if (
                existing_freshness is not None
                and existing_freshness > fallback_captured
            ):
                counts["links_skipped_stale"] += 1
                continue
        else:
            existing_link = None

        shop_pk, order_pk, failure = _resolve_pair_mapping(
            session,
            credential_id=credential_id,
            platform_order_sn=platform_order_sn,
            spu_ids=set(state["spu_ids"]),
            package_shops=package_shops,
            response_shop_name=state["shop_name"],
        )
        external_id = f"{order_sn}:{platform_order_sn}"
        if failure is not None:
            counts["issues"] += 1
            record_issue(
                session,
                credential_id=credential_id,
                issue_type="ORDER_LINK_MAPPING_UNRESOLVED",
                external_id=external_id,
                details={
                    "purchase_order_sn": order_sn,
                    "platform_order_sn": platform_order_sn,
                    "reason": failure,
                    "spu_ids": sorted(state["spu_ids"]),
                },
            )
            if existing_link is not None:
                shop_pk = shop_pk if shop_pk is not None else existing_link.shop_pk
                order_pk = order_pk if order_pk is not None else existing_link.order_pk
        elif credential_id is not None:
            counts["issues_resolved"] += _resolve_issues(
                session, credential_id=credential_id, external_id=external_id
            )

        active = bool(state["active"])
        if (
            not active
            and existing_link is not None
            and not existing_link.active
            and existing_link.removed_at is not None
        ):
            removed_at = _as_utc(existing_link.removed_at)
        else:
            removed_at = None if active else fallback_captured
        values = {
            "credential_id": credential_id,
            "raw_record_id": raw_id,
            "purchase_order_sn": order_sn,
            "platform_order_sn": platform_order_sn,
            "order_pk": order_pk,
            "shop_pk": shop_pk,
            "purchase_platform": purchase_platform,
            "purchase_order_status": purchase_order_status,
            "relate_status": state["relate_status"],
            "shop_name": state["shop_name"],
            "source_purchase_at": source_purchase_at,
            "source_endpoint": endpoint,
            "payload_hash": payload_hash,
            "active": active,
            "removed_at": removed_at,
            "first_seen_at": fallback_captured,
            "last_seen_at": fallback_captured,
            "synced_at": now,
        }
        insert_stmt = pg_insert(MiaoshouTiktokPurchaseOrderLink).values(**values)
        update_columns = (
            "credential_id",
            "raw_record_id",
            "order_pk",
            "shop_pk",
            "purchase_platform",
            "purchase_order_status",
            "relate_status",
            "shop_name",
            "source_purchase_at",
            "source_endpoint",
            "payload_hash",
            "active",
            "removed_at",
            "last_seen_at",
            "synced_at",
        )
        session.execute(
            insert_stmt.on_conflict_do_update(
                index_elements=["purchase_order_sn", "platform_order_sn"],
                set_={
                    column: insert_stmt.excluded[column] for column in update_columns
                },
            )
        )
        counts["links"] += 1
        if existing_link is None:
            counts["links_created"] += 1
        else:
            counts["links_updated"] += 1
    return counts


def reconcile_order_links(
    session: Session,
    *,
    purchase_order_sn: str,
    current_platform_order_sns: set[str],
    observed_at: datetime | None = None,
) -> int:
    """Soft-deactivate stale pairs that disappeared from a returned purchase order."""
    observed = _as_utc(observed_at) if observed_at is not None else datetime.now(UTC)
    now = datetime.now(UTC)
    candidate_stmt = select(MiaoshouTiktokPurchaseOrderLink.platform_order_sn).where(
        MiaoshouTiktokPurchaseOrderLink.purchase_order_sn == purchase_order_sn,
        MiaoshouTiktokPurchaseOrderLink.active.is_(True),
    )
    if current_platform_order_sns:
        candidate_stmt = candidate_stmt.where(
            MiaoshouTiktokPurchaseOrderLink.platform_order_sn.not_in(
                current_platform_order_sns
            )
        )
    candidate_sns = sorted(session.execute(candidate_stmt).scalars().all())
    deactivated = 0
    for platform_order_sn in candidate_sns:
        lock_key = f"{RESOURCE}:{purchase_order_sn}:{platform_order_sn}"
        session.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(lock_key, 0)))
        )
        found = session.execute(
            select(
                MiaoshouTiktokPurchaseOrderLink,
                MiaoshouPurchaseOrderRawRecord.captured_at,
            )
            .join(
                MiaoshouPurchaseOrderRawRecord,
                MiaoshouPurchaseOrderRawRecord.id
                == MiaoshouTiktokPurchaseOrderLink.raw_record_id,
            )
            .where(
                MiaoshouTiktokPurchaseOrderLink.purchase_order_sn == purchase_order_sn
            )
            .where(
                MiaoshouTiktokPurchaseOrderLink.platform_order_sn == platform_order_sn
            )
        ).first()
        if found is None:
            continue
        link, captured_at = found
        if not link.active:
            continue
        link_freshness = _latest_seen_at(
            captured_at,
            link.last_seen_at,
            link.removed_at,
        )
        if link_freshness is not None and link_freshness > observed:
            continue
        link.active = False
        link.removed_at = observed
        link.last_seen_at = observed
        link.synced_at = now
        deactivated += 1
    if deactivated:
        session.flush()
    return deactivated


__all__ = [
    "_schema_ready",
    "persist_order",
    "reconcile_order_links",
    "record_issue",
]
