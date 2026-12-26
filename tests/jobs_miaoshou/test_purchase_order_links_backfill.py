"""Backfill coverage for historical Miaoshou purchase-order links.

Only the public ``backfill_purchase_order_links`` entry point and the existing
raw/link tables are used; the job module is imported at test runtime so a
missing implementation reports as a test failure instead of a collection error.
"""

from __future__ import annotations

import importlib
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests._job_invocation import invoke_seeded_job
from tts_erp_v2.db.models.miaoshou import MiaoshouPurchaseOrderRawRecord
from tts_erp_v2.storage.raw_archive import (
    ARCHIVE_TABLES,
    build_archive_document,
    build_object_key,
    canonical_json,
    gzip_bytes,
    payload_column_hash,
    sha256_hex,
)

pytestmark = [pytest.mark.domain_miaoshou, pytest.mark.layer_integration]

MODULE_PATH = "tts_erp_v2.jobs.miaoshou.purchase_order_links"
LINK_TABLE_SQL = (
    "SELECT id, credential_id, raw_record_id, purchase_order_sn, platform_order_sn, "
    "source_endpoint, first_seen_at, last_seen_at, active, removed_at "
    "FROM miaoshou.tiktok_purchase_order_links "
    "ORDER BY purchase_order_sn, platform_order_sn"
)
CAPTURE_TIME = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


def _job_module() -> Any:
    return importlib.import_module(MODULE_PATH)


def _package(
    platform_order_sn: str | None,
    *,
    platform: str | None = "tiktok",
    relate_status: str | None = "normal",
) -> dict[str, Any]:
    package: dict[str, Any] = {
        "shopName": "TEST backfill store",
        "purchaseItems": [{"platformItemId": "TEST_BACKFILL_SPU"}],
    }
    if platform is not None:
        package["platform"] = platform
    if relate_status is not None:
        package["relateStatus"] = relate_status
    if platform_order_sn is not None:
        package["platformOrderSn"] = platform_order_sn
    return package


def _purchase_order(
    *,
    purchase_order_sn: str | None = "TEST_BACKFILL_PO_1",
    platform_name: str | None = "1688",
    packages: list[dict[str, Any]] | None = None,
    timestamp: str = "2026-12-01 10:00:00",
) -> dict[str, Any]:
    order: dict[str, Any] = {
        "purchaseOrderStatus": "finished",
        "purchasePlatformName": platform_name,
        "purchaseOrderPayment": "102.00",
        "gmtPurchaseOrderStart": timestamp,
        "gmtPurchaseOrderModify": timestamp,
        "gmtModified": timestamp,
        "purchaseItems": [
            {
                "sourceTitle": "TEST BACKFILL OFFER",
                "sourceSkuSubName": "TEST BACKFILL SKU",
                "sourceQuantity": "1",
                "sourceUnitPrice": "26.00",
            }
        ],
        "opOrderPackageList": (
            packages if packages is not None else [_package("TEST_BACKFILL_TK_1")]
        ),
    }
    if purchase_order_sn is not None:
        order["purchaseOrderSn"] = purchase_order_sn
    if platform_name is None:
        order.pop("purchasePlatformName", None)
    return order


class FakeRawArchiveStore:
    """Minimal ``RawArchiveStore`` covering ``get_bytes``/``stat`` reads."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, dict[str, str], str]] = {}
        self.get_keys: list[str] = []

    def bucket(self) -> str:
        return "tts-erp-raw-archive"

    def put(self, object_key: str, blob: bytes, metadata: dict[str, str]) -> str:
        etag = sha256_hex(blob)[:16]
        self.objects[object_key] = (blob, dict(metadata), etag)
        return etag

    def get_bytes(self, object_key: str) -> bytes:
        self.get_keys.append(object_key)
        return self.objects[object_key][0]

    def stat(self, object_key: str) -> dict[str, Any]:
        blob, metadata, etag = self.objects[object_key]
        return {
            "size": len(blob),
            "etag": etag,
            "content_type": "application/gzip",
            "metadata": dict(metadata),
        }


def _seed_raw(
    session: Session,
    *,
    credential_id: int,
    payload: dict[str, Any] | None,
    external_purchase_order_id: str | None = None,
    payload_hash: str | None = None,
    captured_at: datetime = CAPTURE_TIME,
    cold_object_key: str | None = None,
) -> int:
    order_sn = (
        external_purchase_order_id
        or str((payload or {}).get("purchaseOrderSn") or "TEST_BACKFILL_RAW_ORDER")
    )
    row = MiaoshouPurchaseOrderRawRecord(
        credential_id=credential_id,
        external_purchase_order_id=order_sn,
        endpoint="TEST_miaoshou.purchase_record.search_list",
        payload=payload,
        payload_hash=(
            payload_hash
            if payload_hash is not None
            else (
                payload_column_hash(payload)
                if payload is not None
                else "TEST_BACKFILL_EMPTY_HASH"
            )
        ),
        captured_at=captured_at,
        cold_object_key=cold_object_key,
    )
    session.add(row)
    session.flush()
    return int(row.id)


def _seed_cold_raw(
    session: Session,
    store: FakeRawArchiveStore,
    *,
    credential_id: int,
    payload: dict[str, Any] | None,
    document: dict[str, Any] | None = None,
    row_payload_hash: str | None = None,
    external_purchase_order_id: str | None = None,
    captured_at: datetime = CAPTURE_TIME,
) -> tuple[int, str]:
    raw_id = _seed_raw(
        session,
        credential_id=credential_id,
        payload=None,
        external_purchase_order_id=external_purchase_order_id
        or str((payload or {}).get("purchaseOrderSn") or "TEST_BACKFILL_COLD_ORDER"),
        payload_hash=row_payload_hash
        or (payload_column_hash(payload) if payload is not None else "TEST_BACKFILL_COLD_HASH"),
        captured_at=captured_at,
        cold_object_key="TEST_BACKFILL_PENDING_KEY",
    )
    table = ARCHIVE_TABLES["purchase_order_raw_records"]
    key = build_object_key(
        table.key, raw_id, captured_at.astimezone(UTC).date()
    )
    if document is None:
        body, declared_hash = build_archive_document(
            table, raw_id, {"payload": payload}
        )
    else:
        doc = dict(document)
        doc["v"] = 1
        doc["schema"] = table.schema
        doc["table"] = table.table
        doc["id"] = raw_id
        body = canonical_json(doc)
        declared_hash = str(doc.get("fields_sha256") or "")
    blob = gzip_bytes(body)
    etag = store.put(
        key,
        blob,
        {
            "fields-sha256": declared_hash,
            "archive-table": table.key,
            "archive-id": str(raw_id),
        },
    )
    session.execute(
        text(
            "UPDATE miaoshou.purchase_order_raw_records "
            "SET cold_object_key = :key, cold_etag = :etag, cold_bytes = :nbytes, "
            "cold_uploaded_at = :uploaded_at "
            "WHERE id = :id"
        ),
        {
            "key": key,
            "etag": etag,
            "nbytes": len(blob),
            "uploaded_at": captured_at,
            "id": raw_id,
        },
    )
    return raw_id, key


def _seed_link(
    session: Session,
    *,
    credential_id: int,
    raw_record_id: int,
    purchase_order_sn: str,
    platform_order_sn: str,
    active: bool = True,
    removed_at: datetime | None = None,
) -> int:
    return session.execute(
        text(
            "INSERT INTO miaoshou.tiktok_purchase_order_links "
            "(credential_id, raw_record_id, purchase_order_sn, platform_order_sn, "
            "active, removed_at) "
            "VALUES (:credential_id, :raw_record_id, :purchase_order_sn, "
            ":platform_order_sn, :active, :removed_at) "
            "RETURNING id"
        ),
        {
            "credential_id": credential_id,
            "raw_record_id": raw_record_id,
            "purchase_order_sn": purchase_order_sn,
            "platform_order_sn": platform_order_sn,
            "active": active,
            "removed_at": removed_at,
        },
    ).scalar_one()


def _run_backfill(session: Session, **kwargs: Any) -> Any:
    module = _job_module()
    return invoke_seeded_job(
        module.backfill_purchase_order_links,
        session,
        **kwargs,
    )


def _link_rows(session: Session) -> list[Any]:
    return list(session.execute(text(LINK_TABLE_SQL)).mappings().all())


def test_backfill_links_from_hot_payload(
    db_session: Session, miaoshou_credentials_row: Any
) -> None:
    _job_module()
    payload = _purchase_order(
        purchase_order_sn="TEST_BACKFILL_HOT_PO",
        packages=[
            _package("TEST_BACKFILL_HOT_TK_1"),
            _package("TEST_BACKFILL_HOT_TK_2"),
        ],
    )
    raw_id = _seed_raw(
        db_session,
        credential_id=miaoshou_credentials_row.id,
        payload=payload,
    )

    _run_backfill(db_session)

    rows = _link_rows(db_session)
    assert {
        (row["purchase_order_sn"], row["platform_order_sn"]) for row in rows
    } == {
        ("TEST_BACKFILL_HOT_PO", "TEST_BACKFILL_HOT_TK_1"),
        ("TEST_BACKFILL_HOT_PO", "TEST_BACKFILL_HOT_TK_2"),
    }
    assert len(rows) == 2
    for row in rows:
        assert row["credential_id"] == miaoshou_credentials_row.id
        assert row["raw_record_id"] == raw_id
        assert row["source_endpoint"] == "TEST_miaoshou.purchase_record.search_list"
        assert row["first_seen_at"] == CAPTURE_TIME
        assert row["last_seen_at"] == CAPTURE_TIME
        assert row["active"] is True
        assert row["removed_at"] is None


def test_backfill_links_from_cold_archive_payload(
    db_session: Session, miaoshou_credentials_row: Any
) -> None:
    _job_module()
    store = FakeRawArchiveStore()
    payload = _purchase_order(
        purchase_order_sn="TEST_BACKFILL_COLD_PO",
        packages=[_package("TEST_BACKFILL_COLD_TK")],
    )
    raw_id, key = _seed_cold_raw(
        db_session,
        store,
        credential_id=miaoshou_credentials_row.id,
        payload=payload,
    )

    _run_backfill(db_session, archive_store=store)

    rows = _link_rows(db_session)
    assert len(rows) == 1
    assert rows[0]["purchase_order_sn"] == "TEST_BACKFILL_COLD_PO"
    assert rows[0]["platform_order_sn"] == "TEST_BACKFILL_COLD_TK"
    assert rows[0]["credential_id"] == miaoshou_credentials_row.id
    assert rows[0]["raw_record_id"] == raw_id
    assert rows[0]["active"] is True
    assert rows[0]["removed_at"] is None
    assert key in store.get_keys


@pytest.mark.parametrize("case", ["declared_digest_mismatch", "tampered_fields"])
def test_backfill_rejects_cold_archive_with_digest_mismatch(
    db_session: Session,
    miaoshou_credentials_row: Any,
    case: str,
) -> None:
    _job_module()
    store = FakeRawArchiveStore()
    table = ARCHIVE_TABLES["purchase_order_raw_records"]
    payload = _purchase_order(
        purchase_order_sn="TEST_BACKFILL_BAD_PO",
        packages=[_package("TEST_BACKFILL_BAD_TK")],
    )
    if case == "declared_digest_mismatch":
        document = {
            "fields_sha256": "0" * 64,
            "fields": {"payload": payload},
        }
        row_payload_hash = payload_column_hash(payload)
    else:
        original_payload = _purchase_order(
            purchase_order_sn="TEST_BACKFILL_ORIGINAL_PO",
            packages=[_package("TEST_BACKFILL_ORIGINAL_TK")],
        )
        _, declared_hash = build_archive_document(
            table, 1, {"payload": original_payload}
        )
        document = {
            "fields_sha256": declared_hash,
            "fields": {"payload": payload},
        }
        row_payload_hash = payload_column_hash(payload)
    _seed_cold_raw(
        db_session,
        store,
        credential_id=miaoshou_credentials_row.id,
        payload=payload,
        document=document,
        row_payload_hash=row_payload_hash,
    )

    _run_backfill(db_session, archive_store=store)

    assert _link_rows(db_session) == []


def test_backfill_ignores_invalid_or_unrelated_raw_payloads(
    db_session: Session, miaoshou_credentials_row: Any
) -> None:
    _job_module()
    invalid_orders = [
        (
            "TEST_BACKFILL_BAD_NON_1688",
            _purchase_order(
                purchase_order_sn="TEST_BACKFILL_BAD_NON_1688",
                platform_name="taobao",
                packages=[_package("TEST_BACKFILL_BAD_TK_1")],
            ),
        ),
        (
            "TEST_BACKFILL_BAD_PACKAGE_PLATFORM",
            _purchase_order(
                purchase_order_sn="TEST_BACKFILL_BAD_PACKAGE_PLATFORM",
                packages=[
                    _package("TEST_BACKFILL_BAD_TK_2", platform="shopee")
                ],
            ),
        ),
        (
            "TEST_BACKFILL_BAD_ORDER_SN",
            _purchase_order(
                purchase_order_sn=None,
                packages=[_package("TEST_BACKFILL_BAD_TK_3")],
            ),
        ),
        (
            "TEST_BACKFILL_BAD_PLATFORM_ORDER_SN",
            _purchase_order(
                purchase_order_sn="TEST_BACKFILL_BAD_PLATFORM_ORDER_SN",
                packages=[_package(None)],
            ),
        ),
    ]
    for external_id, payload in invalid_orders:
        _seed_raw(
            db_session,
            credential_id=miaoshou_credentials_row.id,
            payload=payload,
            external_purchase_order_id=external_id,
        )

    _run_backfill(db_session)

    assert _link_rows(db_session) == []


def test_backfill_batches_and_limit_are_reentrant(
    db_session: Session, miaoshou_credentials_row: Any
) -> None:
    _job_module()
    seeded: dict[tuple[str, str], int] = {}
    for index in (1, 2, 3):
        purchase_sn = f"TEST_BACKFILL_BATCH_PO_{index}"
        platform_sn = f"TEST_BACKFILL_BATCH_TK_{index}"
        payload = _purchase_order(
            purchase_order_sn=purchase_sn,
            packages=[_package(platform_sn)],
        )
        raw_id = _seed_raw(
            db_session,
            credential_id=miaoshou_credentials_row.id,
            payload=payload,
            captured_at=CAPTURE_TIME,
        )
        seeded[(purchase_sn, platform_sn)] = raw_id

    _run_backfill(db_session, batch_size=1, max_rows=2)
    first_rows = _link_rows(db_session)
    assert len(first_rows) == 2
    assert all(
        seeded[(row["purchase_order_sn"], row["platform_order_sn"])]
        == row["raw_record_id"]
        for row in first_rows
    )

    _run_backfill(db_session, batch_size=1, max_rows=2)
    second_pairs = {
        (row["purchase_order_sn"], row["platform_order_sn"])
        for row in _link_rows(db_session)
    }
    assert second_pairs == set(seeded)

    _run_backfill(db_session, batch_size=100)
    final_rows = _link_rows(db_session)
    assert len(final_rows) == 3
    assert {
        (row["purchase_order_sn"], row["platform_order_sn"])
        for row in final_rows
    } == set(seeded)


def test_backfill_older_captured_at_does_not_overwrite_newer_link(
    db_session: Session, miaoshou_credentials_row: Any
) -> None:
    _job_module()
    newer_capture = datetime(2026, 12, 3, 8, 0, tzinfo=UTC)
    older_capture = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    newer_raw_id = _seed_raw(
        db_session,
        credential_id=miaoshou_credentials_row.id,
        payload=_purchase_order(
            purchase_order_sn="TEST_BACKFILL_NEWER_UNRELATED",
            platform_name="taobao",
            packages=[],
        ),
        captured_at=newer_capture,
    )
    seeded_link_id = _seed_link(
        db_session,
        credential_id=miaoshou_credentials_row.id,
        raw_record_id=newer_raw_id,
        purchase_order_sn="TEST_BACKFILL_OLD_CAPTURE_PO",
        platform_order_sn="TEST_BACKFILL_OLD_CAPTURE_TK",
        active=False,
        removed_at=newer_capture,
    )
    _seed_raw(
        db_session,
        credential_id=miaoshou_credentials_row.id,
        payload=_purchase_order(
            purchase_order_sn="TEST_BACKFILL_OLD_CAPTURE_PO",
            packages=[_package("TEST_BACKFILL_OLD_CAPTURE_TK")],
        ),
        captured_at=older_capture,
    )

    _run_backfill(db_session)

    rows = _link_rows(db_session)
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == seeded_link_id
    assert row["purchase_order_sn"] == "TEST_BACKFILL_OLD_CAPTURE_PO"
    assert row["platform_order_sn"] == "TEST_BACKFILL_OLD_CAPTURE_TK"
    assert row["raw_record_id"] == newer_raw_id
    assert row["active"] is False
    assert row["removed_at"] is not None


def test_backfill_does_not_soft_deactivate_existing_links(
    db_session: Session, miaoshou_credentials_row: Any
) -> None:
    _job_module()
    legacy_raw_id = _seed_raw(
        db_session,
        credential_id=miaoshou_credentials_row.id,
        payload=_purchase_order(
            purchase_order_sn="TEST_BACKFILL_LEGACY_UNRELATED",
            platform_name="taobao",
            packages=[],
        ),
        captured_at=datetime(2026, 11, 1, 8, 0, tzinfo=UTC),
    )
    seeded_link_id = _seed_link(
        db_session,
        credential_id=miaoshou_credentials_row.id,
        raw_record_id=legacy_raw_id,
        purchase_order_sn="TEST_BACKFILL_SOFT_PO",
        platform_order_sn="TEST_BACKFILL_SOFT_TK_OLD",
        active=True,
        removed_at=None,
    )
    new_raw_id = _seed_raw(
        db_session,
        credential_id=miaoshou_credentials_row.id,
        payload=_purchase_order(
            purchase_order_sn="TEST_BACKFILL_SOFT_PO",
            packages=[_package("TEST_BACKFILL_SOFT_TK_NEW")],
        ),
        captured_at=datetime(2026, 12, 2, 8, 0, tzinfo=UTC),
    )

    _run_backfill(db_session)

    rows = _link_rows(db_session)
    by_platform_sn = {
        row["platform_order_sn"]: row
        for row in rows
        if row["purchase_order_sn"] == "TEST_BACKFILL_SOFT_PO"
    }
    assert set(by_platform_sn) == {
        "TEST_BACKFILL_SOFT_TK_OLD",
        "TEST_BACKFILL_SOFT_TK_NEW",
    }
    old_row = by_platform_sn["TEST_BACKFILL_SOFT_TK_OLD"]
    assert old_row["id"] == seeded_link_id
    assert old_row["raw_record_id"] == legacy_raw_id
    assert old_row["active"] is True
    assert old_row["removed_at"] is None
    new_row = by_platform_sn["TEST_BACKFILL_SOFT_TK_NEW"]
    assert new_row["raw_record_id"] == new_raw_id
    assert new_row["active"] is True
    assert new_row["removed_at"] is None
