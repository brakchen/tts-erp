"""logistics job 运单写入、追踪目标选择与时间戳触碰（由 test_logistics_job.py 无损拆分而来）。"""


from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select

from tests._job_invocation import invoke_seeded_job
from tests.jobs_tiktok._logistics_fixtures import (
    FakeProxy,
    _expected_payload_hash,
    _make_account_with_order,
    _seed_orders_raw_record,
    _tracking_payload,
)
from tts_erp_v2.db.models import (
    RawRecord,
    SalesOrder,
    Shipment,
    SyncIssue,
    TrackingEvent,
)
from tts_erp_v2.jobs.tiktok import logistics as logistics_job
from tts_erp_v2.sync_worker import watermarks
from tts_erp_v2.sync_worker.job_runner import run_with_sync_job


def test_logistics_writes_shipment_and_tracks_watermark(db_session) -> None:
    account = _make_account_with_order(db_session)
    _seed_orders_raw_record(
        db_session,
        order_id="TEST_SO_L",
        tracking_number="TN1",
        package_id="PKG1",
    )
    proxy = FakeProxy(
        tracking_by_order={
            "TEST_SO_L": _tracking_payload(
                {
                    "action_code": 20101,
                    "description": "Order placed.",
                    "update_time_millis": 1_700_002_100_000,
                    "location": "HCMC",
                },
            ),
        },
    )
    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.logistics",
        credential_id=account.credential_id,
        inner=logistics_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    assert result.rows_inserted == 1
    shipment = db_session.execute(
        select(Shipment).where(Shipment.external_package_id == "PKG1")
    ).scalar_one()
    assert shipment.tracking_number == "TN1"
    assert shipment.provider_id == "UPS"
    events = (
        db_session.execute(
            select(TrackingEvent).where(TrackingEvent.shipment_id == shipment.id)
        )
        .scalars()
        .all()
    )
    assert len(events) == 1
    assert events[0].action_code == 20101
    assert events[0].description == "Order placed."
    # Watermark advanced to the max update_time_millis seen.
    cursor = watermarks.get_cursor(
        db_session, job_name="tiktok.logistics", scope=account.shop_id
    )
    assert cursor == 1_700_002_100_000
    tracking_payload = [
        {
            "action_code": 20101,
            "description": "Order placed.",
            "update_time_millis": 1_700_002_100_000,
            "location": "HCMC",
        },
    ]
    tracking_raw = (
        db_session.execute(
            select(RawRecord).where(
                RawRecord.endpoint
                == "/fulfillment/202309/orders/TEST_SO_L/tracking"
            )
        )
        .scalars()
        .all()
    )
    assert len(tracking_raw) == 1
    assert tracking_raw[0].payload == tracking_payload
    assert tracking_raw[0].payload_hash == _expected_payload_hash(tracking_payload)

    # Same payload still appends a new raw row; do not reuse by hash.
    invoke_seeded_job(
        run_with_sync_job,
        db_session,
        job_name="tiktok.logistics",
        credential_id=account.credential_id,
        inner=logistics_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    tracking_raw = (
        db_session.execute(
            select(RawRecord).where(
                RawRecord.endpoint
                == "/fulfillment/202309/orders/TEST_SO_L/tracking"
            )
        )
        .scalars()
        .all()
    )
    assert len(tracking_raw) == 2
    assert {row.payload_hash for row in tracking_raw} == {
        _expected_payload_hash(tracking_payload)
    }


def test_select_tracking_targets_does_not_load_full_raw_record(db_session) -> None:
    """Tracking selection must not materialize the whole order JSON.

    The worker is long-lived. Loading RawRecord entities pulls line items
    and payment blobs into the identity map every tick.
    """
    account = _make_account_with_order(db_session)
    record = _seed_orders_raw_record(
        db_session,
        order_id="TEST_SO_L",
        tracking_number="TN1",
        package_id="PKG1",
    )
    record.payload = {
        **record.payload,
        "line_items": [{"blob": "x" * 4000}],
    }
    db_session.flush()
    db_session.expunge_all()

    targets = logistics_job._select_tracking_targets(db_session, account_id=account.id)

    assert targets[0]["order_id"] == "TEST_SO_L"
    assert targets[0]["tracking_number"] == "TN1"
    assert targets[0]["external_package_id"] == "PKG1"
    assert targets[0]["provider_id"] == "UPS"
    loaded = [
        obj for obj in db_session.identity_map.values() if isinstance(obj, RawRecord)
    ]
    assert loaded == []


def test_select_tracking_targets_does_not_read_unstubbed_payload(
    db_session,
) -> None:
    """Shipped orders without a shipment row are not filled from raw payload."""
    account = _make_account_with_order(db_session)
    old_order = db_session.execute(
        select(SalesOrder).where(SalesOrder.shop_pk == account.id)
    ).scalar_one()
    old_order.status = "CANCELLED"
    old_order.shipped_at = datetime(2026, 10, 1, tzinfo=UTC)
    old_raw = _seed_orders_raw_record(
        db_session,
        seed_stub=False,
        order_id="TEST_SO_L",
        tracking_number="TN_OLD",
        package_id="PKG_OLD",
    )
    old_order.raw_record_id = old_raw.id
    db_session.flush()

    backfill = logistics_job._select_tracking_targets(
        db_session, account_id=account.id, limit=100
    )
    assert backfill == []


def test_logistics_synthesizes_package_id_from_order_id(db_session) -> None:
    """Tracking preserves the synthetic package ID written by order ingestion."""
    account = _make_account_with_order(db_session)
    _seed_orders_raw_record(
        db_session,
        order_id="TEST_SO_L",
        tracking_number="TN1",
        package_id=None,  # no packages in payload
    )
    proxy = FakeProxy(
        tracking_by_order={
            "TEST_SO_L": _tracking_payload(
                {
                    "action_code": 20101,
                    "description": "Order placed.",
                    "update_time_millis": 1_700_002_100_000,
                },
            ),
        },
    )
    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.logistics",
        credential_id=account.credential_id,
        inner=logistics_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    assert result.rows_inserted == 1
    shipment = db_session.execute(
        select(Shipment).where(Shipment.external_package_id == "TEST_SO_L")
    ).scalar_one()
    assert shipment.tracking_number == "TN1"


def test_logistics_ignores_raw_orders_without_a_sales_order(db_session) -> None:
    """Raw-only unknown orders never become tracking targets."""
    account = _make_account_with_order(db_session)
    _seed_orders_raw_record(
        db_session,
        order_id="TEST_SO_NOT_FOUND",
        tracking_number="TN_GHOST",
        package_id="PKG_GHOST",
    )
    proxy = FakeProxy()
    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.logistics",
        credential_id=account.credential_id,
        inner=logistics_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    assert result.rows_failed == 0
    assert proxy.calls == []
    ghost_issues = (
        db_session.execute(
            select(SyncIssue).where(
                SyncIssue.job_name == "tiktok.logistics",
                SyncIssue.external_id == "PKG_GHOST",
            )
        )
        .scalars()
        .all()
    )
    assert ghost_issues == []
    ghost_shipments = (
        db_session.execute(
            select(Shipment).where(Shipment.external_package_id == "PKG_GHOST")
        )
        .scalars()
        .all()
    )
    assert ghost_shipments == []


def test_logistics_fetch_events_disabled_skips_tracking(db_session) -> None:
    account = _make_account_with_order(db_session)
    _seed_orders_raw_record(
        db_session,
        order_id="TEST_SO_L",
        tracking_number="TN2",
        package_id="PKG2",
    )
    proxy = FakeProxy()
    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.logistics",
        credential_id=account.credential_id,
        inner=logistics_job.run,
        inner_kwargs={
            "proxy_call": proxy,
            "shop_id": account.shop_id,
            "fetch_events": False,
        },
    )
    assert result.rows_inserted == 1
    shipment = db_session.execute(
        select(Shipment).where(Shipment.external_package_id == "PKG2")
    ).scalar_one()
    # No tracking endpoint was called.
    assert all("tracking" not in path for _method, path in proxy.calls)
    events_for_shipment = (
        db_session.execute(
            select(TrackingEvent).where(TrackingEvent.shipment_id == shipment.id)
        )
        .scalars()
        .all()
    )
    assert events_for_shipment == []


def test_logistics_skips_orders_without_tracking_number(db_session) -> None:
    """Orders without a shipment tracking number are not targets."""
    account = _make_account_with_order(db_session)
    _seed_orders_raw_record(
        db_session,
        order_id="TEST_SO_L",
        tracking_number="TN_OK",
        package_id="PKG_OK",
    )
    # Second record with no tracking_number — should be ignored.
    RawRecord(
        endpoint="/order/202309/orders/search",
        external_id="TEST_SO_NO_TN",
        payload={"id": "TEST_SO_NO_TN"},
    )
    db_session.flush()
    proxy = FakeProxy(
        tracking_by_order={
            "TEST_SO_L": _tracking_payload(
                {
                    "action_code": 20101,
                    "description": "Order placed.",
                    "update_time_millis": 1_700_002_100_000,
                },
            ),
        },
    )
    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.logistics",
        credential_id=account.credential_id,
        inner=logistics_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    assert result.rows_inserted >= 1
    # The order with a tracking_number was hit on the wire; the one
    # without was NOT hit.
    assert any("TEST_SO_L" in path for _m, path in proxy.calls)
    assert not any("TEST_SO_NO_TN" in path for _m, path in proxy.calls)
    shipment = db_session.execute(
        select(Shipment).where(Shipment.external_package_id == "PKG_OK")
    ).scalar_one()
    assert shipment.tracking_number == "TN_OK"


def test_logistics_excludes_terminal_status_orders(db_session) -> None:
    """Orders whose Shipment is already DELIVERED / RETURNED_TO_SELLER
    are excluded — their tracking never changes."""
    account = _make_account_with_order(
        db_session,
        shop_id="TEST_TT_LOG_SHOP_TERM",
        order_id="TEST_SO_DONE",
    )
    so_done = db_session.execute(
        select(SalesOrder).where(SalesOrder.order_id == "TEST_SO_DONE")
    ).scalar_one()
    # Pre-existing terminal shipment for this order.
    db_session.add(
        Shipment(
            order_pk=so_done.id,
            external_package_id="PKG_DONE",
            status="DELIVERED",
        )
    )
    _seed_orders_raw_record(
        db_session,
        order_id="TEST_SO_DONE",
        tracking_number="TN_DONE",
        package_id="PKG_DONE",
    )
    # Also seed a fresh, non-terminal order under the same shop.
    so_open = SalesOrder(
        shop_pk=account.id,
        order_id="TEST_SO_OPEN",
        status="SHIPPED",
    )
    db_session.add(so_open)
    db_session.flush()
    _seed_orders_raw_record(
        db_session,
        order_id="TEST_SO_OPEN",
        tracking_number="TN_OPEN",
        package_id="PKG_OPEN",
    )
    proxy = FakeProxy(
        tracking_by_order={
            "TEST_SO_OPEN": _tracking_payload(
                {
                    "action_code": 20101,
                    "description": "Order placed.",
                    "update_time_millis": 1_700_002_100_000,
                },
            ),
        },
    )
    invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.logistics",
        credential_id=account.credential_id,
        inner=logistics_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    # Only TEST_SO_OPEN was hit on the wire; TEST_SO_DONE was excluded.
    assert any("TEST_SO_OPEN" in path for _m, path in proxy.calls)
    assert not any("TEST_SO_DONE" in path for _m, path in proxy.calls)
    # The terminal order's Shipment row was NOT updated (status still
    # DELIVERED, not the active event classification).
    done_ship = db_session.execute(
        select(Shipment).where(Shipment.external_package_id == "PKG_DONE")
    ).scalar_one()
    assert done_ship.status == "DELIVERED"


def test_logistics_classifies_delivered_status(db_session) -> None:
    """An action_code of 50101 marks the shipment DELIVERED."""
    account = _make_account_with_order(db_session)
    _seed_orders_raw_record(
        db_session,
        order_id="TEST_SO_L",
        tracking_number="TN_D",
        package_id="PKG_D",
    )
    proxy = FakeProxy(
        tracking_by_order={
            "TEST_SO_L": _tracking_payload(
                {
                    "action_code": 20101,
                    "description": "Order placed.",
                    "update_time_millis": 1_700_002_100_000,
                },
                {
                    "action_code": 50101,
                    "description": "Delivered.",
                    "update_time_millis": 1_700_002_200_000,
                },
            ),
        },
    )
    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.logistics",
        credential_id=account.credential_id,
        inner=logistics_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    assert result.rows_inserted == 1
    shipment = db_session.execute(
        select(Shipment).where(Shipment.external_package_id == "PKG_D")
    ).scalar_one()
    assert shipment.status == "DELIVERED"


def test_logistics_excludes_other_shops_orders(db_session) -> None:
    """raw_records mixes both shops' payloads (no shop column), so an
    order that belongs to a DIFFERENT shop must not become a target:
    it used to resolve to None and flood UNKNOWN_ORDER (23.5k/48h in
    prod, 100% of them belonging to a real shop)."""
    own = _make_account_with_order(
        db_session, shop_id="TEST_TT_LOG_SHOP_OWN", order_id="TEST_SO_OWN"
    )
    _make_account_with_order(
        db_session, shop_id="TEST_TT_LOG_SHOP_OTHER", order_id="TEST_SO_OTHER"
    )
    _seed_orders_raw_record(
        db_session,
        order_id="TEST_SO_OTHER",
        tracking_number="TN_OTHER",
        package_id="PKG_OTHER",
    )
    proxy = FakeProxy()
    invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.logistics",
        credential_id=own.credential_id,
        inner=logistics_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": own.shop_id},
    )
    # This shop never fetches or changes the other shop's shipment.
    assert not any("TEST_SO_OTHER" in path for _m, path in proxy.calls)
    issues = (
        db_session.execute(
            select(SyncIssue).where(
                SyncIssue.job_name == "tiktok.logistics",
                SyncIssue.external_id == "PKG_OTHER",
            )
        )
        .scalars()
        .all()
    )
    assert issues == []
    shipments = (
        db_session.execute(
            select(Shipment).where(Shipment.external_package_id == "PKG_OTHER")
        )
        .scalars()
        .all()
    )
    assert len(shipments) == 1
    assert shipments[0].tracking_number == "TN_OTHER"
    assert all("TEST_SO_OTHER" not in t["order_id"] for t in [])  # sanity


def test_logistics_dedupes_duplicate_raw_records(db_session) -> None:
    """The orders job re-captures the same order every tick; N copies of
    one payload must yield ONE target (one tracking fetch), not N."""
    account = _make_account_with_order(
        db_session, shop_id="TEST_TT_LOG_SHOP_DUP", order_id="TEST_SO_DUP"
    )
    for _ in range(3):
        _seed_orders_raw_record(
            db_session,
            order_id="TEST_SO_DUP",
            tracking_number="TN_DUP",
            package_id="PKG_DUP",
        )
    proxy = FakeProxy()
    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.logistics",
        credential_id=account.credential_id,
        inner=logistics_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    dup_calls = [p for _m, p in proxy.calls if "TEST_SO_DUP" in p]
    assert len(dup_calls) == 1, f"expected 1 tracking fetch, got {len(dup_calls)}"
    assert result.rows_inserted == 1
    shipments = (
        db_session.execute(
            select(Shipment).where(Shipment.external_package_id == "PKG_DUP")
        )
        .scalars()
        .all()
    )
    assert len(shipments) == 1


# ─── Shipment target selection ────────────────────────────────────


def test_select_from_shipments_excludes_terminal_and_other_shops(
    db_session,
) -> None:
    own = _make_account_with_order(
        db_session, shop_id="TEST_TT_LOG_SHOP_ON", order_id="TEST_SO_OPEN"
    )
    _make_account_with_order(
        db_session, shop_id="TEST_TT_LOG_SHOP_ON_OTHER", order_id="TEST_SO_FOREIGN"
    )
    open_order = db_session.execute(
        select(SalesOrder).where(SalesOrder.order_id == "TEST_SO_OPEN")
    ).scalar_one()
    delivered = SalesOrder(
        shop_pk=own.id, order_id="TEST_SO_DONE", status="DELIVERED"
    )
    db_session.add(delivered)
    db_session.flush()
    foreign_order = db_session.execute(
        select(SalesOrder).where(SalesOrder.order_id == "TEST_SO_FOREIGN")
    ).scalar_one()
    no_tn_order = SalesOrder(shop_pk=own.id, order_id="TEST_SO_NO_TN", status="SHIPPED")
    db_session.add(no_tn_order)
    db_session.flush()
    db_session.add_all(
        [
            Shipment(
                order_pk=open_order.id,
                external_package_id="PKG_OPEN",
                tracking_number="TN_OPEN",
                provider_name="UPS",
                status="IN_ORIGIN",
            ),
            Shipment(
                order_pk=delivered.id,
                external_package_id="PKG_DONE",
                tracking_number="TN_DONE",
                status="DELIVERED",
            ),
            Shipment(
                order_pk=foreign_order.id,
                external_package_id="PKG_FOREIGN",
                tracking_number="TN_FOREIGN",
                status="IN_ORIGIN",
            ),
            Shipment(
                order_pk=no_tn_order.id,
                external_package_id="PKG_NO_TN",
                tracking_number=None,
                status="IN_ORIGIN",
            ),
        ]
    )
    db_session.flush()

    targets = logistics_job._select_tracking_targets(
        db_session, account_id=own.id
    )
    assert [t["order_id"] for t in targets] == ["TEST_SO_OPEN"]
    assert targets[0]["tracking_number"] == "TN_OPEN"
    assert targets[0]["external_package_id"] == "PKG_OPEN"


def test_select_does_not_read_payload_for_unstubbed_orders(db_session) -> None:
    """on mode must not invent targets from raw when no shipment row exists."""
    account = _make_account_with_order(
        db_session, shop_id="TEST_TT_LOG_SHOP_BF", order_id="TEST_SO_BF"
    )
    order = db_session.execute(
        select(SalesOrder).where(SalesOrder.order_id == "TEST_SO_BF")
    ).scalar_one()
    order.shipped_at = datetime(2026, 10, 1, tzinfo=UTC)
    raw = _seed_orders_raw_record(
        db_session,
        seed_stub=False,
        order_id="TEST_SO_BF",
        tracking_number="TN_BF",
        package_id="PKG_BF",
    )
    order.raw_record_id = raw.id
    db_session.flush()

    targets = logistics_job._select_tracking_targets(
        db_session, account_id=account.id, limit=1
    )
    assert targets == []


def test_upsert_shipment_explicitly_touches_updated_at(db_session) -> None:
    _make_account_with_order(
        db_session, shop_id="TEST_TT_LOG_SHOP_TOUCH", order_id="TEST_SO_TOUCH"
    )
    order = db_session.execute(
        select(SalesOrder).where(SalesOrder.order_id == "TEST_SO_TOUCH")
    ).scalar_one()
    raw = _seed_orders_raw_record(
        db_session,
        seed_stub=False,
        order_id="TEST_SO_TOUCH",
        tracking_number="TN_TOUCH",
        package_id="PKG_TOUCH",
    )
    old = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    shipment = Shipment(
        order_pk=order.id,
        external_package_id="PKG_TOUCH",
        tracking_number="TN_OLD",
        updated_at=old,
    )
    db_session.add(shipment)
    db_session.flush()
    logistics_job._upsert_shipment(
        db_session,
        order_pk=order.id,
        fields={
            "external_package_id": "PKG_TOUCH",
            "tracking_number": "TN_TOUCH",
            "provider_id": "UPS",
            "provider_name": "UPS",
        },
        raw_record_id=raw.id,
    )
    db_session.expire(shipment)
    assert shipment.tracking_number == "TN_TOUCH"
    assert shipment.updated_at is not None
    assert shipment.updated_at > old
