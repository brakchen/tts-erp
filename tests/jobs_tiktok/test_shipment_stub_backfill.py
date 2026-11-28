"""Tests for shipment-stub extraction and the one-off backfill script."""

from __future__ import annotations

from sqlalchemy import select

import pytest

from tts_erp_v2.db.models import (
    ChannelAccount,
    Credentials,
    RawRecord,
    SalesOrder,
    Shipment,
)
from tts_erp_v2.jobs.tiktok.shipment_stubs import extract_shipment_stub

pytestmark = [pytest.mark.domain_logistics, pytest.mark.layer_integration]


def _make_account(session, *, shop_id: str) -> ChannelAccount:
    cred = Credentials(
        provider="tiktok",
        external_account_id=shop_id,
        ciphertext=b"\x00" * 32,
    )
    session.add(cred)
    session.flush()
    acct = ChannelAccount(
        platform="tiktok",
        shop_id=shop_id,
        credential_id=cred.id,
        status="active",
    )
    session.add(acct)
    session.flush()
    return acct


def test_extract_shipment_stub_rules() -> None:
    assert extract_shipment_stub({"id": "O1"}) is None
    assert extract_shipment_stub({"id": "O1", "tracking_number": "  "}) is None
    assert extract_shipment_stub({"tracking_number": "TN1"}) is None

    first = extract_shipment_stub(
        {
            "id": "O1",
            "tracking_number": "TN1",
            "shipping_provider_id": "SP1",
            "shipping_provider_name": "UPS Name",
            "shipping_provider": "MUST_NOT_USE",
            "packages": [{"id": "PKG1"}, {"id": "PKG2"}],
        }
    )
    assert first is not None
    assert first["external_package_id"] == "PKG1"
    assert first["provider_name"] == "UPS Name"
    assert first["provider_id"] == "SP1"
    assert first["tracking_number"] == "TN1"

    synthesized = extract_shipment_stub({"order_id": "O2", "tracking_number": "TN2"})
    assert synthesized is not None
    assert synthesized["external_package_id"] == "O2"


def test_backfill_upserts_stubs_and_is_idempotent(db_session) -> None:
    from scripts.oneoff_backfill_shipment_stubs import run_backfill

    account = _make_account(db_session, shop_id="TEST_BF_STUB_SHOP")
    so = SalesOrder(shop_pk=account.id, order_id="BF_SO_1", status="SHIPPED")
    db_session.add(so)
    db_session.flush()
    db_session.add(
        RawRecord(
            endpoint="/order/202309/orders/search",
            external_id="BF_SO_1",
            payload={
                "id": "BF_SO_1",
                "tracking_number": "TN_BF",
                "shipping_provider_id": "SP_BF",
                "shipping_provider_name": "UPS Name",
                "shipping_provider": "MUST_NOT_USE",
                "packages": [{"id": "PKG_BF"}, {"id": "PKG_OTHER"}],
            },
        )
    )
    db_session.flush()

    first = run_backfill(db_session, apply=True)
    db_session.flush()
    assert first["upserted"] == 1
    assert first["skipped_no_tracking"] == 0
    assert first["remaining_with_tn_no_shipment"] == 0
    assert first["raw_value_mismatches"] == 0

    shipment = db_session.execute(
        select(Shipment).where(Shipment.order_pk == so.id)
    ).scalar_one()
    assert shipment.external_package_id == "PKG_BF"
    assert shipment.tracking_number == "TN_BF"
    assert shipment.provider_id == "SP_BF"
    assert shipment.provider_name == "UPS Name"
    first_id = shipment.id

    second = run_backfill(db_session, apply=True)
    db_session.flush()
    assert second["upserted"] == 1
    again = (
        db_session.execute(select(Shipment).where(Shipment.order_pk == so.id))
        .scalars()
        .all()
    )
    assert len(again) == 1
    assert again[0].id == first_id
    assert again[0].tracking_number == "TN_BF"


def test_backfill_updates_existing_stub_from_later_raw(db_session) -> None:
    from scripts.oneoff_backfill_shipment_stubs import run_backfill

    account = _make_account(db_session, shop_id="TEST_BF_STUB_UPD")
    so = SalesOrder(shop_pk=account.id, order_id="BF_SO_2", status="SHIPPED")
    db_session.add(so)
    db_session.flush()
    db_session.add(
        Shipment(
            order_pk=so.id,
            external_package_id="PKG_UPD",
            tracking_number="TN_OLD",
            provider_name="Old Name",
        )
    )
    db_session.add(
        RawRecord(
            endpoint="/order/202309/orders/search",
            external_id="BF_SO_2",
            payload={
                "id": "BF_SO_2",
                "tracking_number": "TN_NEW",
                "shipping_provider_name": "New Name",
                "packages": [{"id": "PKG_UPD"}],
            },
        )
    )
    db_session.flush()

    counts = run_backfill(db_session, apply=True)
    db_session.flush()
    db_session.expire_all()
    assert counts["upserted"] == 1
    assert counts["raw_value_mismatches"] == 0
    shipment = db_session.execute(
        select(Shipment).where(Shipment.order_pk == so.id)
    ).scalar_one()
    assert shipment.tracking_number == "TN_NEW"
    assert shipment.provider_name == "New Name"


def test_backfill_ignores_other_endpoints_and_rows_without_sales_order(
    db_session,
) -> None:
    from scripts.oneoff_backfill_shipment_stubs import run_backfill

    account = _make_account(db_session, shop_id="TEST_BF_STUB_EP")
    so = SalesOrder(shop_pk=account.id, order_id="BF_SO_DETAIL", status="SHIPPED")
    db_session.add(so)
    db_session.flush()
    db_session.add_all(
        [
            RawRecord(
                endpoint="/order/202309/orders",
                external_id="BF_SO_DETAIL",
                payload={
                    "id": "BF_SO_DETAIL",
                    "tracking_number": "TN_DETAIL",
                    "shipping_provider_name": "DHL",
                    "packages": [{"id": "PKG_DETAIL"}],
                },
            ),
            RawRecord(
                endpoint="/product/202309/products/search",
                external_id="BF_SO_DETAIL",
                payload={
                    "id": "BF_SO_DETAIL",
                    "tracking_number": "TN_PRODUCT",
                    "packages": [{"id": "PKG_PRODUCT"}],
                },
            ),
            RawRecord(
                endpoint="/order/202309/orders/search",
                external_id="BF_SO_ORPHAN",
                payload={
                    "id": "BF_SO_ORPHAN",
                    "tracking_number": "TN_ORPHAN",
                    "packages": [{"id": "PKG_ORPHAN"}],
                },
            ),
        ]
    )
    db_session.flush()

    counts = run_backfill(db_session, apply=True)
    db_session.flush()
    assert counts["raw_scanned"] == 1  # only the orders/search orphan
    assert counts["skipped_no_sales_order"] == 1
    assert counts["upserted"] == 0
    shipments = db_session.execute(select(Shipment)).scalars().all()
    assert shipments == []


def test_backfill_dry_run_does_not_write(db_session) -> None:
    from scripts.oneoff_backfill_shipment_stubs import run_backfill

    account = _make_account(db_session, shop_id="TEST_BF_STUB_DRY")
    so = SalesOrder(shop_pk=account.id, order_id="BF_SO_DRY", status="SHIPPED")
    db_session.add(so)
    db_session.flush()
    db_session.add(
        RawRecord(
            endpoint="/order/202309/orders/search",
            external_id="BF_SO_DRY",
            payload={"id": "BF_SO_DRY", "tracking_number": "TN_DRY"},
        )
    )
    db_session.flush()

    counts = run_backfill(db_session, apply=False)
    db_session.flush()
    assert counts["upserted"] == 1
    assert counts["remaining_with_tn_no_shipment"] == 1
    assert db_session.execute(select(Shipment)).scalars().all() == []


def test_backfill_confirm_refuses_when_resolved_url_is_prod_shaped(
    monkeypatch,
) -> None:
    """A leftover test-shaped TTS_ERP_DB_URL must not mask a prod TEST URL."""
    from scripts.oneoff_backfill_shipment_stubs import main

    monkeypatch.setenv(
        "TTS_ERP_DB_URL",
        "postgresql://user:pass@127.0.0.1:5432/tts_erp_test",
    )
    monkeypatch.setenv(
        "TTS_ERP_DB_URL_TEST",
        "postgresql://user:pass@127.0.0.1:5432/tts_erp",
    )
    monkeypatch.delenv("ALLOW_PROD_DESTRUCTIVE", raising=False)

    connected = {"n": 0}

    def fake_create_engine(url, *args, **kwargs):
        connected["n"] += 1
        raise AssertionError(f"must not connect after a prod-shaped refuse: {url}")

    monkeypatch.setattr("sqlalchemy.create_engine", fake_create_engine)

    with pytest.raises(SystemExit) as excinfo:
        main(["--confirm"])
    assert excinfo.value.code == 2
    assert connected["n"] == 0
