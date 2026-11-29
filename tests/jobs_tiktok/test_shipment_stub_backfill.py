"""Tests for shipment-stub extraction and the one-off backfill script."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models import (
    ChannelAccount,
    Credentials,
    RawRecord,
    SalesOrder,
    Shipment,
)
from tts_erp_v2.jobs.tiktok.shipment_stubs import extract_shipment_stub

pytestmark = [pytest.mark.domain_logistics, pytest.mark.layer_integration]


@contextmanager
def _capture_shipment_writes(session: Session) -> Iterator[list[str]]:
    statements: list[str] = []

    def capture_write(_connection, _cursor, statement, _parameters, _context, _executemany):
        normalized = " ".join(statement.lower().replace('"', "").split())
        if normalized.startswith(("insert into fulfillment.shipments ", "update fulfillment.shipments ")):
            statements.append(statement)

    connection = session.connection()
    event.listen(connection, "before_cursor_execute", capture_write)
    try:
        yield statements
    finally:
        event.remove(connection, "before_cursor_execute", capture_write)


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


def _aware(dt):
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


def _add_search_raw(
    session,
    *,
    order_id: str,
    tracking: str | None,
    package_id: str | None = None,
    captured_at=None,
):
    payload: dict = {"id": order_id}
    if tracking is not None:
        payload["tracking_number"] = tracking
    if package_id is not None:
        payload["packages"] = [{"id": package_id}]
        payload["shipping_provider_name"] = "UPS Name"
    row = RawRecord(
        endpoint="/order/202309/orders/search",
        external_id=order_id,
        payload=payload,
    )
    if captured_at is not None:
        row.captured_at = captured_at
    session.add(row)
    return row


def test_backfill_across_batches_is_idempotent(db_session) -> None:
    """Results stay correct when the raw set spans more than one page."""
    from scripts.oneoff_backfill_shipment_stubs import run_backfill

    account = _make_account(db_session, shop_id="TEST_BF_STUB_BATCH")
    orders = [f"BF_SO_BATCH_{i}" for i in range(5)]
    for order_id in orders:
        db_session.add(SalesOrder(shop_pk=account.id, order_id=order_id, status="SHIPPED"))
    db_session.flush()
    for order_id in orders:
        _add_search_raw(
            db_session,
            order_id=order_id,
            tracking=f"TN_{order_id}",
            package_id=f"PKG_{order_id}",
        )
    _add_search_raw(db_session, order_id="BF_SO_BATCH_NOTN", tracking=None)
    _add_search_raw(
        db_session,
        order_id="BF_SO_BATCH_ORPHAN",
        tracking="TN_ORPHAN",
        package_id="PKG_ORPHAN",
    )
    db_session.flush()

    first = run_backfill(db_session, apply=True, batch_size=2)
    db_session.flush()
    assert first["raw_scanned"] == 7
    assert first["upserted"] == 5
    assert first["skipped_no_tracking"] == 1
    assert first["skipped_no_sales_order"] == 1
    assert first["remaining_with_tn_no_shipment"] == 0
    assert first["raw_value_mismatches"] == 0
    shipments = (
        db_session.execute(select(Shipment).order_by(Shipment.order_pk, Shipment.id))
        .scalars()
        .all()
    )
    assert len(shipments) == 5
    first_ids = {row.id for row in shipments}

    second = run_backfill(db_session, apply=True, batch_size=2)
    db_session.flush()
    assert second["upserted"] == 5
    again = db_session.execute(select(Shipment)).scalars().all()
    assert len(again) == 5
    assert {row.id for row in again} == first_ids


def test_backfill_dry_run_across_batches_does_not_write(db_session, capsys) -> None:
    from scripts.oneoff_backfill_shipment_stubs import run_backfill

    account = _make_account(db_session, shop_id="TEST_BF_STUB_DRY_BATCH")
    for i in range(5):
        order_id = f"BF_SO_DRYB_{i}"
        db_session.add(SalesOrder(shop_pk=account.id, order_id=order_id, status="SHIPPED"))
        _add_search_raw(
            db_session,
            order_id=order_id,
            tracking=f"TN_{order_id}",
            package_id=f"PKG_{order_id}",
        )
    db_session.flush()

    counts = run_backfill(db_session, apply=False, commit_batches=True, batch_size=2)
    db_session.flush()
    assert counts["raw_scanned"] == 5
    assert counts["upserted"] == 5
    assert counts["remaining_with_tn_no_shipment"] == 5
    assert db_session.execute(select(Shipment)).scalars().all() == []

    log = capsys.readouterr().out
    assert "[backfill] progress" in log
    assert "raw_scanned=5" in log
    assert "upserted=5" in log


def test_backfill_confirm_commits_each_raw_batch(db_session, monkeypatch, capsys) -> None:
    from scripts.oneoff_backfill_shipment_stubs import run_backfill

    account = _make_account(db_session, shop_id="TEST_BF_STUB_COMMIT")
    for i in range(5):
        order_id = f"BF_SO_COMMIT_{i}"
        db_session.add(SalesOrder(shop_pk=account.id, order_id=order_id, status="SHIPPED"))
        _add_search_raw(
            db_session,
            order_id=order_id,
            tracking=f"TN_{order_id}",
            package_id=f"PKG_{order_id}",
        )
    db_session.flush()

    commits = {"n": 0}
    original_commit = db_session.commit

    def _counting_commit():
        commits["n"] += 1
        original_commit()

    monkeypatch.setattr(db_session, "commit", _counting_commit)

    counts = run_backfill(
        db_session,
        apply=True,
        commit_batches=True,
        batch_size=2,
    )
    # 5 raw rows at batch_size=2 → 3 committed pages.
    assert commits["n"] == 3
    assert counts["raw_scanned"] == 5
    assert counts["upserted"] == 5
    assert counts["remaining_with_tn_no_shipment"] == 0
    assert counts["raw_value_mismatches"] == 0
    shipments = db_session.execute(select(Shipment)).scalars().all()
    assert len(shipments) == 5

    log = capsys.readouterr().out
    assert "[backfill] progress batches=1" in log
    assert "[backfill] progress batches=2" in log
    assert "[backfill] progress batches=3" in log
    assert "raw_scanned=5" in log


def test_print_cursor_after_n_locates_nth_keyset_row(db_session) -> None:
    from scripts.oneoff_backfill_shipment_stubs import fetch_raw_cursor_after_n

    account = _make_account(db_session, shop_id="TEST_BF_STUB_CURSOR")
    base = datetime(2024, 1, 1, tzinfo=UTC)
    rows = []
    for i in range(5):
        order_id = f"BF_SO_CUR_{i}"
        db_session.add(SalesOrder(shop_pk=account.id, order_id=order_id, status="SHIPPED"))
        rows.append(
            _add_search_raw(
                db_session,
                order_id=order_id,
                tracking=f"TN_{order_id}",
                package_id=f"PKG_{order_id}",
                captured_at=base + timedelta(seconds=i),
            )
        )
    db_session.flush()

    cursor = fetch_raw_cursor_after_n(db_session, 3)
    assert cursor is not None
    captured_at, raw_id = cursor
    assert raw_id == rows[2].id
    assert _aware(captured_at) == _aware(rows[2].captured_at)
    assert fetch_raw_cursor_after_n(db_session, 6) is None


def test_backfill_resumes_after_keyset_cursor_and_is_idempotent(db_session, capsys) -> None:
    from scripts.oneoff_backfill_shipment_stubs import (
        fetch_raw_cursor_after_n,
        run_backfill,
    )

    account = _make_account(db_session, shop_id="TEST_BF_STUB_RESUME")
    base = datetime(2024, 2, 1, tzinfo=UTC)
    prefix = []
    suffix = []
    for i in range(6):
        order_id = f"BF_SO_RESUME_{i}"
        so = SalesOrder(shop_pk=account.id, order_id=order_id, status="SHIPPED")
        db_session.add(so)
        db_session.flush()
        raw = _add_search_raw(
            db_session,
            order_id=order_id,
            tracking=f"TN_{order_id}",
            package_id=f"PKG_{order_id}",
            captured_at=base + timedelta(seconds=i),
        )
        db_session.flush()
        item = (so, raw, order_id)
        (prefix if i < 3 else suffix).append(item)

    # Simulate an interrupted confirm that already wrote the first 3 rows.
    first = run_backfill(db_session, apply=True, batch_size=2)
    db_session.flush()
    assert first["raw_scanned"] == 6
    assert first["upserted"] == 6

    prefix_shipments = {}
    for so, _raw, _oid in prefix:
        shipment = db_session.execute(
            select(Shipment).where(Shipment.order_pk == so.id)
        ).scalar_one()
        prefix_shipments[so.id] = (shipment.id, shipment.tracking_number, shipment.updated_at)

    # Prefix raw values change; a full rerun would overwrite those stubs.
    # Resume must leave them alone. Re-load rows because run_backfill
    # expunge_all()s the session after each batch.
    def _reload_raw(raw):
        attached = db_session.get(RawRecord, raw.id)
        assert attached is not None
        return attached

    prefix = [(so, _reload_raw(raw), order_id) for so, raw, order_id in prefix]
    suffix = [(so, _reload_raw(raw), order_id) for so, raw, order_id in suffix]
    for _so, raw, order_id in prefix:
        raw.payload = {
            "id": order_id,
            "tracking_number": "TN_SHOULD_NOT_APPLY",
            "packages": [{"id": f"PKG_{order_id}"}],
            "shipping_provider_name": "UPS Name",
        }
    for _so, raw, order_id in suffix:
        raw.payload = {
            "id": order_id,
            "tracking_number": f"TN_NEW_{order_id}",
            "packages": [{"id": f"PKG_{order_id}"}],
            "shipping_provider_name": "UPS Name",
        }
    db_session.flush()

    cursor = fetch_raw_cursor_after_n(db_session, 3)
    assert cursor is not None
    assert cursor[1] == prefix[-1][1].id

    resumed = run_backfill(
        db_session,
        apply=True,
        batch_size=2,
        after_cursor=cursor,
    )
    db_session.flush()
    db_session.expire_all()
    assert resumed["raw_scanned"] == 3
    assert resumed["upserted"] == 3
    assert resumed["skipped_no_tracking"] == 0
    assert resumed["skipped_no_sales_order"] == 0
    assert resumed["remaining_with_tn_no_shipment"] == 0
    assert resumed["raw_value_mismatches"] == 0

    for so, _raw, _oid in prefix:
        shipment = db_session.execute(
            select(Shipment).where(Shipment.order_pk == so.id)
        ).scalar_one()
        prior_id, prior_tn, prior_updated = prefix_shipments[so.id]
        assert shipment.id == prior_id
        assert shipment.tracking_number == prior_tn
        assert shipment.tracking_number.startswith("TN_BF_SO_RESUME_")
        assert _aware(shipment.updated_at) == _aware(prior_updated)

    for so, _raw, order_id in suffix:
        shipment = db_session.execute(
            select(Shipment).where(Shipment.order_pk == so.id)
        ).scalar_one()
        assert shipment.tracking_number == f"TN_NEW_{order_id}"

    log = capsys.readouterr().out
    assert "resume after" in log
    assert "raw_scanned=3" in log

    again = run_backfill(
        db_session,
        apply=True,
        batch_size=2,
        after_cursor=cursor,
    )
    db_session.flush()
    assert again["raw_scanned"] == 3
    assert again["upserted"] == 3
    assert len(db_session.execute(select(Shipment)).scalars().all()) == 6


def test_backfill_skips_update_when_stub_fields_already_match(db_session) -> None:
    from scripts.oneoff_backfill_shipment_stubs import run_backfill

    account = _make_account(db_session, shop_id="TEST_BF_STUB_NOOP")
    so = SalesOrder(shop_pk=account.id, order_id="BF_SO_NOOP", status="SHIPPED")
    db_session.add(so)
    db_session.flush()
    _add_search_raw(
        db_session,
        order_id="BF_SO_NOOP",
        tracking="TN_NOOP",
        package_id="PKG_NOOP",
    )
    db_session.flush()

    first = run_backfill(db_session, apply=True)
    db_session.flush()
    shipment = db_session.execute(
        select(Shipment).where(Shipment.order_pk == so.id)
    ).scalar_one()
    assert first["upserted"] == 1
    assert shipment.tracking_number == "TN_NOOP"
    first_id = shipment.id

    # The production UPDATE trigger owns updated_at; retain its actual value.
    updated_at_before = _aware(
        db_session.execute(select(Shipment.updated_at).where(Shipment.id == first_id)).scalar_one()
    )

    with _capture_shipment_writes(db_session) as shipment_writes:
        second = run_backfill(db_session, apply=True)
        db_session.flush()
    assert shipment_writes == []
    db_session.expire_all()
    again = db_session.execute(
        select(Shipment).where(Shipment.order_pk == so.id)
    ).scalar_one()
    assert second["upserted"] == 1
    assert again.id == first_id
    assert again.tracking_number == "TN_NOOP"
    assert again.provider_name == "UPS Name"
    assert _aware(again.updated_at) == updated_at_before


def test_resume_cli_requires_both_cursor_parts() -> None:
    from scripts.oneoff_backfill_shipment_stubs import main

    with pytest.raises(SystemExit) as missing_after:
        main(["--dry-run", "--after-id", "1"])
    assert missing_after.value.code == 2

    with pytest.raises(SystemExit) as missing_id:
        main(["--dry-run", "--after-captured-at", "2024-01-01T00:00:00+00:00"])
    assert missing_id.value.code == 2

    with pytest.raises(SystemExit) as combined:
        main(["--print-cursor-after-n", "51000", "--confirm"])
    assert combined.value.code == 2


def test_backfill_same_batch_keeps_db_latest_and_skips_stale_raw(db_session) -> None:
    """A later raw already in the DB must not be overwritten by an earlier one."""
    from scripts.oneoff_backfill_shipment_stubs import run_backfill

    account = _make_account(db_session, shop_id="TEST_BF_STUB_BATCH_KEEP")
    so = SalesOrder(shop_pk=account.id, order_id="BF_SO_BATCH_KEEP", status="SHIPPED")
    db_session.add(so)
    db_session.flush()
    db_session.add(
        Shipment(
            order_pk=so.id,
            external_package_id="PKG_KEEP",
            tracking_number="TN_NEW",
            provider_name="UPS Name",
        )
    )
    base = datetime(2024, 4, 1, tzinfo=UTC)
    _add_search_raw(
        db_session,
        order_id="BF_SO_BATCH_KEEP",
        tracking="TN_OLD",
        package_id="PKG_KEEP",
        captured_at=base,
    )
    _add_search_raw(
        db_session,
        order_id="BF_SO_BATCH_KEEP",
        tracking="TN_NEW",
        package_id="PKG_KEEP",
        captured_at=base + timedelta(seconds=1),
    )
    db_session.flush()
    shipment = db_session.execute(
        select(Shipment).where(Shipment.order_pk == so.id)
    ).scalar_one()
    first_id = shipment.id
    updated_at_before = _aware(
        db_session.execute(select(Shipment.updated_at).where(Shipment.id == first_id)).scalar_one()
    )
    sales_order_pk = db_session.execute(
        select(Shipment.order_pk).where(Shipment.id == first_id)
    ).scalar_one()

    with _capture_shipment_writes(db_session) as shipment_writes:
        counts = run_backfill(db_session, apply=True, batch_size=10)
        db_session.flush()
    assert shipment_writes == []
    db_session.expire_all()
    again = db_session.execute(
        select(Shipment).where(Shipment.order_pk == sales_order_pk)
    ).scalar_one()
    assert counts["raw_scanned"] == 2
    assert counts["upserted"] == 2
    assert counts["raw_value_mismatches"] == 0
    assert again.id == first_id
    assert again.tracking_number == "TN_NEW"
    assert _aware(again.updated_at) == updated_at_before


def test_backfill_same_batch_writes_only_latest_when_db_is_stale(db_session) -> None:
    """A stale DB row is updated once to the last extract in the batch."""
    from scripts.oneoff_backfill_shipment_stubs import run_backfill

    account = _make_account(db_session, shop_id="TEST_BF_STUB_BATCH_LATEST")
    so = SalesOrder(shop_pk=account.id, order_id="BF_SO_BATCH_LATEST", status="SHIPPED")
    db_session.add(so)
    db_session.flush()
    db_session.add(
        Shipment(
            order_pk=so.id,
            external_package_id="PKG_LATEST",
            tracking_number="TN_OLD",
            provider_name="UPS Name",
        )
    )
    base = datetime(2024, 4, 2, tzinfo=UTC)
    _add_search_raw(
        db_session,
        order_id="BF_SO_BATCH_LATEST",
        tracking="TN_MID",
        package_id="PKG_LATEST",
        captured_at=base,
    )
    _add_search_raw(
        db_session,
        order_id="BF_SO_BATCH_LATEST",
        tracking="TN_NEW",
        package_id="PKG_LATEST",
        captured_at=base + timedelta(seconds=1),
    )
    db_session.flush()
    sales_order_pk = so.id

    counts = run_backfill(db_session, apply=True, batch_size=10)
    db_session.flush()
    db_session.expire_all()
    shipment = db_session.execute(
        select(Shipment).where(Shipment.order_pk == sales_order_pk)
    ).scalar_one()
    assert counts["raw_scanned"] == 2
    assert counts["upserted"] == 2
    assert counts["raw_value_mismatches"] == 0
    assert shipment.tracking_number == "TN_NEW"
    assert shipment.provider_name == "UPS Name"


def test_cursor_format_parse_roundtrip_stays_on_same_keyset_row(db_session) -> None:
    """Printed timestamptz cursors must parse back to the same exclusive row."""
    from scripts.oneoff_backfill_shipment_stubs import (
        _fetch_raw_batch,
        fetch_raw_cursor_after_n,
        format_cursor_captured_at,
        parse_cursor_captured_at,
    )

    account = _make_account(db_session, shop_id="TEST_BF_STUB_CURSOR_TZ")
    offset = timezone(timedelta(hours=8))
    # Strictly increasing instants; the middle value is stored as +08
    # so print/parse must not shift the exclusive keyset cursor.
    stamps = [
        datetime(2024, 5, 1, 12, 34, 56, 789123, tzinfo=UTC),
        datetime(2024, 5, 1, 20, 40, 0, 123456, tzinfo=offset),  # 12:40 UTC
        datetime(2024, 5, 1, 13, 0, 0, 1, tzinfo=UTC),
    ]
    rows = []
    for i, captured_at in enumerate(stamps):
        order_id = f"BF_SO_CURTZ_{i}"
        db_session.add(SalesOrder(shop_pk=account.id, order_id=order_id, status="SHIPPED"))
        rows.append(
            _add_search_raw(
                db_session,
                order_id=order_id,
                tracking=f"TN_{order_id}",
                package_id=f"PKG_{order_id}",
                captured_at=captured_at,
            )
        )
    db_session.flush()

    cursor = fetch_raw_cursor_after_n(db_session, 2)
    assert cursor is not None
    captured_at, raw_id = cursor
    assert raw_id == rows[1].id
    printed = format_cursor_captured_at(captured_at)
    parsed = parse_cursor_captured_at(printed)
    assert parsed.tzinfo is not None
    assert _aware(parsed) == _aware(captured_at).astimezone(UTC)
    assert parse_cursor_captured_at(printed.replace("+00:00", "Z")) == parsed

    following = _fetch_raw_batch(
        db_session, batch_size=10, cursor=(parsed, raw_id)
    )
    assert [int(row.id) for row in following] == [rows[2].id]
