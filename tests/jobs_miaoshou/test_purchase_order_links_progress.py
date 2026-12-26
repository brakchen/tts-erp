"""Backfill progress across raw rows that never produce a link.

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
from tts_erp_v2.storage.raw_archive import payload_column_hash

pytestmark = [pytest.mark.domain_miaoshou, pytest.mark.layer_integration]

MODULE_PATH = "tts_erp_v2.jobs.miaoshou.purchase_order_links"
CAPTURE_BASE = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
LINK_TABLE_SQL = (
    "SELECT id, credential_id, raw_record_id, purchase_order_sn, platform_order_sn "
    "FROM miaoshou.tiktok_purchase_order_links "
    "ORDER BY purchase_order_sn, platform_order_sn"
)


def _job_module() -> Any:
    return importlib.import_module(MODULE_PATH)


def _package(
    platform_order_sn: str | None,
    *,
    platform: str | None = "tiktok",
) -> dict[str, Any]:
    package: dict[str, Any] = {
        "shopName": "TEST progress store",
        "relateStatus": "normal",
        "purchaseItems": [{"platformItemId": "TEST_PROGRESS_SPU"}],
    }
    if platform is not None:
        package["platform"] = platform
    if platform_order_sn is not None:
        package["platformOrderSn"] = platform_order_sn
    return package


def _purchase_order(
    *,
    purchase_order_sn: str,
    platform_name: str | None = "1688",
    packages: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    order: dict[str, Any] = {
        "purchaseOrderSn": purchase_order_sn,
        "purchaseOrderStatus": "finished",
        "purchaseOrderPayment": "102.00",
        "gmtPurchaseOrderStart": "2026-12-01 10:00:00",
        "gmtPurchaseOrderModify": "2026-12-01 10:00:00",
        "gmtModified": "2026-12-01 10:00:00",
        "purchaseItems": [
            {
                "sourceTitle": "TEST PROGRESS OFFER",
                "sourceSkuSubName": "TEST PROGRESS SKU",
                "sourceQuantity": "1",
                "sourceUnitPrice": "26.00",
            }
        ],
        "opOrderPackageList": packages if packages is not None else [],
    }
    if platform_name is not None:
        order["purchasePlatformName"] = platform_name
    return order


def _seed_raw(
    session: Session,
    *,
    credential_id: int,
    payload: dict[str, Any],
    captured_at: datetime,
) -> int:
    row = MiaoshouPurchaseOrderRawRecord(
        credential_id=credential_id,
        external_purchase_order_id=str(payload["purchaseOrderSn"]),
        endpoint="TEST_miaoshou.purchase_record.search_list",
        payload=payload,
        payload_hash=payload_column_hash(payload),
        captured_at=captured_at,
    )
    session.add(row)
    session.flush()
    return int(row.id)


def _seed_link(
    session: Session,
    *,
    credential_id: int,
    raw_record_id: int,
    purchase_order_sn: str,
    platform_order_sn: str,
) -> int:
    return session.execute(
        text(
            "INSERT INTO miaoshou.tiktok_purchase_order_links "
            "(credential_id, raw_record_id, purchase_order_sn, platform_order_sn) "
            "VALUES (:credential_id, :raw_record_id, :purchase_order_sn, "
            ":platform_order_sn) "
            "RETURNING id"
        ),
        {
            "credential_id": credential_id,
            "raw_record_id": raw_record_id,
            "purchase_order_sn": purchase_order_sn,
            "platform_order_sn": platform_order_sn,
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


def test_backfill_advances_past_rows_without_links_under_max_rows(
    db_session: Session, miaoshou_credentials_row: Any
) -> None:
    _job_module()
    credential_id = miaoshou_credentials_row.id
    _seed_raw(
        db_session,
        credential_id=credential_id,
        payload=_purchase_order(
            purchase_order_sn="TEST_PROGRESS_NON_1688",
            platform_name="taobao",
            packages=[_package("TEST_PROGRESS_NON_1688_TK")],
        ),
        captured_at=CAPTURE_BASE,
    )
    _seed_raw(
        db_session,
        credential_id=credential_id,
        payload=_purchase_order(
            purchase_order_sn="TEST_PROGRESS_NO_TIKTOK",
            packages=[_package("TEST_PROGRESS_NO_TIKTOK_TK", platform="shopee")],
        ),
        captured_at=CAPTURE_BASE.replace(minute=1),
    )
    valid_raw_id = _seed_raw(
        db_session,
        credential_id=credential_id,
        payload=_purchase_order(
            purchase_order_sn="TEST_PROGRESS_VALID_PO",
            packages=[_package("TEST_PROGRESS_VALID_TK")],
        ),
        captured_at=CAPTURE_BASE.replace(minute=2),
    )

    _run_backfill(db_session, batch_size=2, max_rows=2)
    assert _link_rows(db_session) == []

    _run_backfill(db_session, batch_size=2, max_rows=2)
    rows = _link_rows(db_session)
    assert len(rows) == 1
    assert rows[0]["raw_record_id"] == valid_raw_id
    assert rows[0]["purchase_order_sn"] == "TEST_PROGRESS_VALID_PO"
    assert rows[0]["platform_order_sn"] == "TEST_PROGRESS_VALID_TK"
    assert rows[0]["credential_id"] == credential_id

    _run_backfill(db_session, batch_size=2, max_rows=2)
    rerun_rows = _link_rows(db_session)
    assert len(rerun_rows) == 1
    assert rerun_rows[0]["id"] == rows[0]["id"]
    assert rerun_rows[0]["raw_record_id"] == valid_raw_id


def test_backfill_advances_after_skipped_stale_raw_under_max_rows(
    db_session: Session, miaoshou_credentials_row: Any
) -> None:
    _job_module()
    credential_id = miaoshou_credentials_row.id
    _seed_raw(
        db_session,
        credential_id=credential_id,
        payload=_purchase_order(
            purchase_order_sn="TEST_PROGRESS_STALE_PO",
            packages=[_package("TEST_PROGRESS_STALE_TK")],
        ),
        captured_at=CAPTURE_BASE,
    )
    newer_raw_id = _seed_raw(
        db_session,
        credential_id=credential_id,
        payload=_purchase_order(
            purchase_order_sn="TEST_PROGRESS_NEWER_HOLDER",
            platform_name="taobao",
            packages=[],
        ),
        captured_at=CAPTURE_BASE.replace(day=3),
    )
    _seed_link(
        db_session,
        credential_id=credential_id,
        raw_record_id=newer_raw_id,
        purchase_order_sn="TEST_PROGRESS_STALE_PO",
        platform_order_sn="TEST_PROGRESS_STALE_TK",
    )
    next_raw_id = _seed_raw(
        db_session,
        credential_id=credential_id,
        payload=_purchase_order(
            purchase_order_sn="TEST_PROGRESS_NEXT_PO",
            packages=[_package("TEST_PROGRESS_NEXT_TK")],
        ),
        captured_at=CAPTURE_BASE.replace(day=4),
    )

    _run_backfill(db_session, batch_size=1, max_rows=1)
    first_rows = _link_rows(db_session)
    assert len(first_rows) == 1
    assert first_rows[0]["raw_record_id"] == newer_raw_id
    assert first_rows[0]["purchase_order_sn"] == "TEST_PROGRESS_STALE_PO"

    _run_backfill(db_session, batch_size=1, max_rows=1)
    second_rows = {
        (row["purchase_order_sn"], row["platform_order_sn"]): row
        for row in _link_rows(db_session)
    }
    assert set(second_rows) == {
        ("TEST_PROGRESS_STALE_PO", "TEST_PROGRESS_STALE_TK"),
        ("TEST_PROGRESS_NEXT_PO", "TEST_PROGRESS_NEXT_TK"),
    }
    assert (
        second_rows[("TEST_PROGRESS_STALE_PO", "TEST_PROGRESS_STALE_TK")][
            "raw_record_id"
        ]
        == newer_raw_id
    )
    assert (
        second_rows[("TEST_PROGRESS_NEXT_PO", "TEST_PROGRESS_NEXT_TK")]["raw_record_id"]
        == next_raw_id
    )


def test_backfill_archive_outage_does_not_advance_checkpoint(
    db_session: Session, miaoshou_credentials_row: Any
) -> None:
    raw = MiaoshouPurchaseOrderRawRecord(
        credential_id=miaoshou_credentials_row.id,
        external_purchase_order_id="TEST_PROGRESS_ARCHIVE_OUTAGE_PO",
        endpoint="TEST_miaoshou.purchase_record.search_list",
        payload=None,
        payload_hash="TEST_PROGRESS_ARCHIVE_OUTAGE_HASH",
        captured_at=CAPTURE_BASE,
        cold_object_key="TEST_PROGRESS_ARCHIVE_OUTAGE_KEY",
    )
    db_session.add(raw)
    db_session.flush()

    class UnavailableArchiveStore:
        def stat(self, object_key: str) -> dict[str, Any]:
            raise ConnectionError("TEST archive unavailable")

        def get_bytes(self, object_key: str) -> bytes:
            raise ConnectionError("TEST archive unavailable")

    module = _job_module()
    with pytest.raises(ConnectionError, match="TEST archive unavailable"):
        invoke_seeded_job(
            module.backfill_purchase_order_links,
            db_session,
            archive_store=UnavailableArchiveStore(),
            batch_size=1,
            max_rows=1,
        )
    db_session.rollback()

    checkpoint = db_session.execute(
        text(
            "SELECT cursor_value FROM integration.sync_cursors "
            "WHERE job_name = 'miaoshou.purchase_order_links.backfill' "
            "AND scope = 'all'"
        )
    ).scalar_one_or_none()
    assert checkpoint is None
    assert _link_rows(db_session) == []
