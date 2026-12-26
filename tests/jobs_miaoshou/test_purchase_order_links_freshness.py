"""Freshness regressions for Miaoshou purchase-order-link synchronization.

Only the public ``sync_purchase_order_links`` entry point and persisted table
state are used; the job module is imported at test runtime so a missing
implementation reports as a test failure instead of a collection error.
"""

from __future__ import annotations

import importlib
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from tests._job_invocation import invoke_seeded_job
from tts_erp_v2.db.models.miaoshou import MiaoshouPurchaseOrderRawRecord

pytestmark = [pytest.mark.domain_miaoshou, pytest.mark.layer_integration]

MODULE_PATH = "tts_erp_v2.jobs.miaoshou.purchase_order_links"
SYNC_MODULE_PATH = f"{MODULE_PATH}._sync"
SHANGHAI = ZoneInfo("Asia/Shanghai")
LINK_TABLE_SQL = (
    "SELECT id, credential_id, raw_record_id, purchase_order_sn, platform_order_sn, "
    "active, removed_at "
    "FROM miaoshou.tiktok_purchase_order_links "
    "ORDER BY purchase_order_sn, platform_order_sn"
)


def _job_module() -> Any:
    return importlib.import_module(MODULE_PATH)


def _freeze_sync_clock(monkeypatch: pytest.MonkeyPatch, observed_at: datetime) -> None:
    sync_module = importlib.import_module(SYNC_MODULE_PATH)

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            if tz is None:
                return observed_at.replace(tzinfo=None)
            return observed_at.astimezone(tz)

    monkeypatch.setattr(sync_module, "datetime", FrozenDatetime)


def _package(platform_order_sn: str) -> dict[str, Any]:
    return {
        "shopName": "TEST freshness store",
        "platform": "tiktok",
        "relateStatus": "normal",
        "platformOrderSn": platform_order_sn,
        "purchaseItems": [{"platformItemId": "TEST_FRESHNESS_SPU"}],
    }


def _purchase_order(
    purchase_order_sn: str,
    platform_order_sns: list[str],
    *,
    captured_at: datetime,
) -> dict[str, Any]:
    stamp = captured_at.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")
    return {
        "purchaseOrderSn": purchase_order_sn,
        "purchaseOrderStatus": "finished",
        "purchasePlatformName": "1688",
        "purchaseOrderPayment": "102.00",
        "gmtPurchaseOrderStart": stamp,
        "gmtPurchaseOrderModify": stamp,
        "gmtModified": stamp,
        "purchaseItems": [
            {
                "sourceTitle": "TEST FRESHNESS OFFER",
                "sourceSkuSubName": "TEST FRESHNESS SKU",
                "sourceQuantity": "1",
                "sourceUnitPrice": "26.00",
            }
        ],
        "opOrderPackageList": [
            _package(platform_order_sn) for platform_order_sn in platform_order_sns
        ],
    }


def _install_paged_orders(
    fake_client: Any,
    orders: list[dict[str, Any]],
) -> None:
    def respond(
        *,
        path: Any = None,
        body: dict[str, Any] | None = None,
        query: Any = None,
        extra_headers: Any = None,
    ) -> dict[str, Any]:
        request = body or {}
        page = int(request.get("page") or 1)
        page_size = max(int(request.get("pageSize") or 100), 1)
        start = (page - 1) * page_size
        return {
            "result": "success",
            "code": "success",
            "message": "",
            "data": {
                "list": list(orders[start : start + page_size]),
                "total": len(orders),
                "page": page,
                "pageSize": page_size,
            },
        }

    fake_client.install(respond)


def _run_sync(
    session: Session,
    fake_client: Any,
    *,
    full_reconcile: bool = False,
) -> Any:
    module = _job_module()
    result = invoke_seeded_job(
        module.sync_purchase_order_links,
        session,
        client=fake_client,
        external_account_id="TEST_license_1",
        max_retries=0,
        full_reconcile=full_reconcile,
    )
    session.commit()
    return result


def _seed_raw(
    session: Session,
    *,
    credential_id: int,
    purchase_order_sn: str,
    captured_at: datetime,
) -> int:
    row = MiaoshouPurchaseOrderRawRecord(
        credential_id=credential_id,
        external_purchase_order_id=purchase_order_sn,
        endpoint="TEST_miaoshou.purchase_record.search_list",
        payload={"TEST": "newer capture"},
        payload_hash="TEST_FRESHNESS_NEWER_HASH",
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
    active: bool,
    removed_at: datetime | None,
) -> int:
    return int(
        session.execute(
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
    )


def _link_rows(session: Session) -> list[Any]:
    return list(session.execute(text(LINK_TABLE_SQL)).mappings().all())


def test_stale_snapshot_does_not_overwrite_newer_inactive_link(
    db_session: Session,
    fake_client: Any,
    miaoshou_credentials_row: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_now = datetime.now(UTC)
    old_time = real_now - timedelta(days=2)
    newer_capture = old_time + timedelta(minutes=5)
    credential_id = miaoshou_credentials_row.id
    newer_raw_id = _seed_raw(
        db_session,
        credential_id=credential_id,
        purchase_order_sn="TEST_FRESHNESS_STALE_PO",
        captured_at=newer_capture,
    )
    seeded_link_id = _seed_link(
        db_session,
        credential_id=credential_id,
        raw_record_id=newer_raw_id,
        purchase_order_sn="TEST_FRESHNESS_STALE_PO",
        platform_order_sn="TEST_FRESHNESS_STALE_TK",
        active=False,
        removed_at=newer_capture,
    )
    _install_paged_orders(
        fake_client,
        [
            _purchase_order(
                "TEST_FRESHNESS_STALE_PO",
                ["TEST_FRESHNESS_STALE_TK"],
                captured_at=old_time,
            )
        ],
    )
    _freeze_sync_clock(monkeypatch, old_time)

    result = _run_sync(db_session, fake_client)

    assert result["skipped"] is False
    assert result["links_skipped_stale"] == 1
    rows = _link_rows(db_session)
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == seeded_link_id
    assert row["purchase_order_sn"] == "TEST_FRESHNESS_STALE_PO"
    assert row["platform_order_sn"] == "TEST_FRESHNESS_STALE_TK"
    assert row["active"] is False
    assert row["removed_at"] is not None
    assert row["raw_record_id"] == newer_raw_id
    raw_captured = db_session.execute(
        select(MiaoshouPurchaseOrderRawRecord.captured_at).where(
            MiaoshouPurchaseOrderRawRecord.id == newer_raw_id
        )
    ).scalar_one()
    assert raw_captured.astimezone(UTC) == newer_capture


def test_full_reconcile_stale_snapshot_does_not_deactivate_newer_link(
    db_session: Session,
    fake_client: Any,
    miaoshou_credentials_row: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_now = datetime.now(UTC)
    old_time = real_now - timedelta(days=2)
    newer_capture = old_time + timedelta(minutes=5)
    credential_id = miaoshou_credentials_row.id
    newer_raw_id = _seed_raw(
        db_session,
        credential_id=credential_id,
        purchase_order_sn="TEST_FRESHNESS_RECONCILE_PO",
        captured_at=newer_capture,
    )
    seeded_link_id = _seed_link(
        db_session,
        credential_id=credential_id,
        raw_record_id=newer_raw_id,
        purchase_order_sn="TEST_FRESHNESS_RECONCILE_PO",
        platform_order_sn="TEST_FRESHNESS_RECONCILE_TK",
        active=True,
        removed_at=None,
    )
    _install_paged_orders(
        fake_client,
        [
            _purchase_order(
                "TEST_FRESHNESS_RECONCILE_PO",
                [],
                captured_at=old_time,
            )
        ],
    )
    _freeze_sync_clock(monkeypatch, old_time)

    result = _run_sync(db_session, fake_client, full_reconcile=True)

    assert result["skipped"] is False
    assert result["full_reconcile"] is True
    assert result["orders_seen"] == 1
    rows = _link_rows(db_session)
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == seeded_link_id
    assert row["purchase_order_sn"] == "TEST_FRESHNESS_RECONCILE_PO"
    assert row["platform_order_sn"] == "TEST_FRESHNESS_RECONCILE_TK"
    assert row["active"] is True
    assert row["removed_at"] is None
    assert row["raw_record_id"] == newer_raw_id


def test_reused_raw_payload_can_reactivate_on_a_new_observation(
    db_session: Session,
    fake_client: Any,
    miaoshou_credentials_row: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)
    first_seen = now - timedelta(days=3)
    cancelled_seen = now - timedelta(days=2)
    reactivated_seen = now - timedelta(days=1)
    normal_order = _purchase_order(
        "TEST_FRESHNESS_REUSED_PO",
        ["TEST_FRESHNESS_REUSED_TK"],
        captured_at=first_seen,
    )
    _install_paged_orders(fake_client, [normal_order])
    _freeze_sync_clock(monkeypatch, first_seen)
    _run_sync(db_session, fake_client)

    cancelled_order = _purchase_order(
        "TEST_FRESHNESS_REUSED_PO",
        ["TEST_FRESHNESS_REUSED_TK"],
        captured_at=cancelled_seen,
    )
    cancelled_order["opOrderPackageList"][0]["relateStatus"] = "cancelled"
    _install_paged_orders(fake_client, [cancelled_order])
    _freeze_sync_clock(monkeypatch, cancelled_seen)
    _run_sync(db_session, fake_client)
    assert _link_rows(db_session)[0]["active"] is False

    _install_paged_orders(fake_client, [normal_order])
    _freeze_sync_clock(monkeypatch, reactivated_seen)
    _run_sync(db_session, fake_client)

    row = _link_rows(db_session)[0]
    assert row["active"] is True
    assert row["removed_at"] is None


def test_full_reconcile_respects_last_seen_beyond_raw_capture(
    db_session: Session,
    fake_client: Any,
    miaoshou_credentials_row: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)
    raw_capture = now - timedelta(days=3)
    snapshot_seen = now - timedelta(days=2)
    latest_seen = now - timedelta(days=1)
    credential_id = miaoshou_credentials_row.id
    raw_id = _seed_raw(
        db_session,
        credential_id=credential_id,
        purchase_order_sn="TEST_FRESHNESS_LAST_SEEN_PO",
        captured_at=raw_capture,
    )
    link_id = _seed_link(
        db_session,
        credential_id=credential_id,
        raw_record_id=raw_id,
        purchase_order_sn="TEST_FRESHNESS_LAST_SEEN_PO",
        platform_order_sn="TEST_FRESHNESS_LAST_SEEN_TK",
        active=True,
        removed_at=None,
    )
    db_session.execute(
        text(
            "UPDATE miaoshou.tiktok_purchase_order_links "
            "SET last_seen_at = :last_seen_at WHERE id = :link_id"
        ),
        {"last_seen_at": latest_seen, "link_id": link_id},
    )
    _install_paged_orders(
        fake_client,
        [
            _purchase_order(
                "TEST_FRESHNESS_LAST_SEEN_PO",
                [],
                captured_at=snapshot_seen,
            )
        ],
    )
    _freeze_sync_clock(monkeypatch, snapshot_seen)

    _run_sync(db_session, fake_client, full_reconcile=True)

    row = _link_rows(db_session)[0]
    assert row["active"] is True
    assert row["removed_at"] is None
