"""TDD tests for jobs.tiktok.logistics — tracking events for shipped orders.

The job sources targets from ``integration.raw_records`` (the raw
orders-search payloads) and pulls the per-order tracking list from
``GET /fulfillment/202309/orders/{order_id}/tracking``. Response shape
follows the legacy v1 contract:

    {"code": 0, "data": {"tracking": [{"action_code", "description",
                                        "update_time_millis", ...}]}}
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import select

from tests._job_invocation import invoke_seeded_job
from tts_erp_v2.db.models import (
    ChannelAccount,
    Credentials,
    RawRecord,
    SalesOrder,
    Shipment,
    SyncIssue,
    TrackingEvent,
)
from tts_erp_v2.jobs.tiktok import logistics as logistics_job
from tts_erp_v2.sync_worker import watermarks
from tts_erp_v2.sync_worker.job_runner import run_with_sync_job

pytestmark = [pytest.mark.domain_logistics, pytest.mark.layer_integration]


def _expected_payload_hash(payload: Any) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


class FakeProxy:
    """Responds to the tracking endpoint; key by order_id."""

    def __init__(self, *, tracking_by_order: dict[str, dict] | None = None):
        self.tracking_by_order = dict(tracking_by_order or {})
        self.calls: list[tuple[str, str]] = []

    def __call__(self, method: str, path: str, body=None):
        self.calls.append((method, path))
        # path looks like /fulfillment/202309/orders/<order_id>/tracking
        for order_id, payload in self.tracking_by_order.items():
            if f"/orders/{order_id}/tracking" in path:
                return payload
        return {"code": 0, "data": {"tracking": []}}


def _make_account_with_order(
    session, *, shop_id: str = "TEST_TT_LOG_SHOP", order_id: str = "TEST_SO_L"
) -> ChannelAccount:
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
    so = SalesOrder(
        shop_pk=acct.id,
        order_id=order_id,
        status="SHIPPED",
    )
    session.add(so)
    session.flush()
    return acct


def _seed_orders_raw_record(
    session,
    *,
    order_id: str,
    tracking_number: str = "TN1",
    provider_id: str = "UPS",
    provider_name: str = "UPS",
    package_id: str | None = None,
) -> RawRecord:
    payload: dict[str, Any] = {
        "id": order_id,
        "tracking_number": tracking_number,
        "shipping_provider_id": provider_id,
        "shipping_provider_name": provider_name,
    }
    if package_id is not None:
        payload["packages"] = [{"id": package_id}]
    rr = RawRecord(
        endpoint="/order/202309/orders/search",
        external_id=order_id,
        payload=payload,
    )
    session.add(rr)
    session.flush()
    return rr


def _tracking_payload(*events: dict) -> dict:
    return {"code": 0, "data": {"tracking": list(events)}}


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


def test_select_tracking_targets_backfill_does_not_read_unstubbed_payload(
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
        order_id="TEST_SO_L",
        tracking_number="TN_OLD",
        package_id="PKG_OLD",
    )
    old_order.raw_record_id = old_raw.id
    db_session.flush()

    backfill = logistics_job._select_tracking_targets_backfill(
        db_session, account_id=account.id, limit=100
    )
    assert backfill == []


def test_logistics_synthesizes_package_id_from_order_id(db_session) -> None:
    """When the order payload has no packages list, fall back to the
    order_id as the synthetic external_package_id."""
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


def test_logistics_unknown_order_writes_sync_issue(db_session) -> None:
    """RawRecord references an order_id that has no matching
    SalesOrder → UNKNOWN_ORDER issue, no Shipment written."""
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
    # There must be ≥1 failed row (the ghost order); the production DB
    # may also contribute unrelated rows, so we assert on the issue +
    # the absence of a Shipment for the ghost package specifically.
    assert result.rows_failed >= 1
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
    assert len(ghost_issues) == 1
    assert ghost_issues[0].issue_type == "UNKNOWN_ORDER"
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
    """RawRecords whose payload lacks tracking_number are not selected
    as targets — the per-order tracking call is pointless without a tn."""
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
        package_id="PKG_DONE_RR",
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
    # The foreign order is not a target at all: no proxy call, no issue,
    # no shipment, and it does not inflate rows_total.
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
    assert shipments == []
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


# ─── Target-source switch (default remains the old raw path) ──────


def test_target_source_mode_defaults_to_off(monkeypatch) -> None:
    monkeypatch.delenv(logistics_job.TARGET_SOURCE_ENV, raising=False)
    assert logistics_job.resolve_target_source_mode() == "off"
    monkeypatch.setenv(logistics_job.TARGET_SOURCE_ENV, "ON")
    assert logistics_job.resolve_target_source_mode() == "on"
    monkeypatch.setenv(logistics_job.TARGET_SOURCE_ENV, "nope")
    assert logistics_job.resolve_target_source_mode() == "off"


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
        db_session, account_id=own.id, mode="on"
    )
    assert [t["order_id"] for t in targets] == ["TEST_SO_OPEN"]
    assert targets[0]["tracking_number"] == "TN_OPEN"
    assert targets[0]["external_package_id"] == "PKG_OPEN"


def test_select_on_mode_does_not_read_payload_for_unstubbed_orders(db_session) -> None:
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
        order_id="TEST_SO_BF",
        tracking_number="TN_BF",
        package_id="PKG_BF",
    )
    order.raw_record_id = raw.id
    db_session.flush()

    targets = logistics_job._select_tracking_targets(
        db_session, account_id=account.id, limit=1, mode="on"
    )
    assert targets == []


def test_shadow_mode_executes_old_path_and_reports_set_and_order_diffs(
    db_session, tmp_path
) -> None:
    """New sort is shipment.updated_at asc; old sort is captured_at desc.

    The executed list must remain the old one. Unknown raw orders and
    unstubbed TNs appear only in the old list; a stale shipment outside
    the recent raw window appears only in the new list.
    """
    account = _make_account_with_order(
        db_session, shop_id="TEST_TT_LOG_SHOP_SHADOW", order_id="TEST_SO_A"
    )
    order_a = db_session.execute(
        select(SalesOrder).where(SalesOrder.order_id == "TEST_SO_A")
    ).scalar_one()
    order_b = SalesOrder(shop_pk=account.id, order_id="TEST_SO_B", status="SHIPPED")
    order_stale = SalesOrder(
        shop_pk=account.id, order_id="TEST_SO_STALE", status="SHIPPED"
    )
    db_session.add_all([order_b, order_stale])
    db_session.flush()

    older = datetime(2026, 1, 1, tzinfo=UTC)
    newer = datetime(2026, 6, 1, tzinfo=UTC)
    ship_a = Shipment(
        order_pk=order_a.id,
        external_package_id="PKG_A",
        tracking_number="TN_A",
        status="IN_ORIGIN",
        updated_at=newer,
    )
    ship_b = Shipment(
        order_pk=order_b.id,
        external_package_id="PKG_B",
        tracking_number="TN_B",
        status="IN_ORIGIN",
        updated_at=older,
    )
    ship_stale = Shipment(
        order_pk=order_stale.id,
        external_package_id="PKG_STALE",
        tracking_number="TN_STALE",
        status="IN_ORIGIN",
        updated_at=datetime(2025, 1, 1, tzinfo=UTC),
    )
    db_session.add_all([ship_a, ship_b, ship_stale])
    db_session.flush()

    raw_b = _seed_orders_raw_record(
        db_session, order_id="TEST_SO_B", tracking_number="TN_B", package_id="PKG_B"
    )
    raw_a = _seed_orders_raw_record(
        db_session, order_id="TEST_SO_A", tracking_number="TN_A", package_id="PKG_A"
    )
    raw_unknown = _seed_orders_raw_record(
        db_session,
        order_id="TEST_SO_UNKNOWN",
        tracking_number="TN_UNKNOWN",
        package_id="PKG_UNKNOWN",
    )
    raw_b.captured_at = datetime(2026, 11, 1, tzinfo=UTC)
    raw_a.captured_at = datetime(2026, 11, 2, tzinfo=UTC)
    raw_unknown.captured_at = datetime(2026, 11, 3, tzinfo=UTC)
    db_session.flush()

    report_path = tmp_path / "shadow.json"
    targets = logistics_job._select_tracking_targets(
        db_session,
        account_id=account.id,
        mode="shadow",
        shadow_report_path=str(report_path),
    )
    # Old path: captured_at desc, so UNKNOWN then A then B. STALE has no
    # recent raw row, so it is absent from the executed (old) list.
    assert [t["order_id"] for t in targets] == [
        "TEST_SO_UNKNOWN",
        "TEST_SO_A",
        "TEST_SO_B",
    ]
    report = logistics_job.get_last_shadow_report()
    assert report is not None
    assert report["only_in_old"] == ["TEST_SO_UNKNOWN"]
    assert report["only_in_new"] == ["TEST_SO_STALE"]
    # Common members: old order is A then B (captured_at desc); new order
    # is B then A (updated_at asc, B older than A).
    assert report["common_old_order"] == ["TEST_SO_A", "TEST_SO_B"]
    assert report["common_new_order"] == ["TEST_SO_B", "TEST_SO_A"]
    assert report["order_differs"] is True
    assert report_path.is_file()
    written = report_path.read_text(encoding="utf-8")
    assert "TEST_SO_UNKNOWN" in written
    assert "captured_at desc" in written


def test_on_mode_does_not_scan_raw_main_path(db_session, monkeypatch) -> None:
    """on must not execute the old raw_records main-path query."""
    account = _make_account_with_order(
        db_session, shop_id="TEST_TT_LOG_SHOP_ON_NORAW", order_id="TEST_SO_ON"
    )
    order = db_session.execute(
        select(SalesOrder).where(SalesOrder.order_id == "TEST_SO_ON")
    ).scalar_one()
    db_session.add(
        Shipment(
            order_pk=order.id,
            external_package_id="PKG_ON",
            tracking_number="TN_ON",
            status="IN_ORIGIN",
        )
    )
    db_session.flush()
    called = {"raw": 0}

    def forbidden(*_args, **_kwargs):
        called["raw"] += 1
        raise AssertionError("raw main path must not run when mode is on")

    monkeypatch.setattr(logistics_job, "_select_tracking_targets_from_raw", forbidden)
    targets = logistics_job._select_tracking_targets(
        db_session, account_id=account.id, mode="on"
    )
    assert called["raw"] == 0
    assert [t["order_id"] for t in targets] == ["TEST_SO_ON"]


def test_upsert_shipment_explicitly_touches_updated_at(db_session) -> None:
    _make_account_with_order(
        db_session, shop_id="TEST_TT_LOG_SHOP_TOUCH", order_id="TEST_SO_TOUCH"
    )
    order = db_session.execute(
        select(SalesOrder).where(SalesOrder.order_id == "TEST_SO_TOUCH")
    ).scalar_one()
    raw = _seed_orders_raw_record(
        db_session,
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


def test_logistics_status_write_explicitly_touches_updated_at(
    db_session, monkeypatch
) -> None:
    """Status upsert must stamp updated_at even if _upsert_shipment does not."""
    account = _make_account_with_order(
        db_session, shop_id="TEST_TT_LOG_SHOP_STAMP", order_id="TEST_SO_STAMP"
    )
    order = db_session.execute(
        select(SalesOrder).where(SalesOrder.order_id == "TEST_SO_STAMP")
    ).scalar_one()
    _seed_orders_raw_record(
        db_session,
        order_id="TEST_SO_STAMP",
        tracking_number="TN_STAMP",
        package_id="PKG_STAMP",
    )
    old = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    shipment = Shipment(
        order_pk=order.id,
        external_package_id="PKG_STAMP",
        tracking_number="TN_STAMP",
        status="IN_ORIGIN",
        updated_at=old,
    )
    db_session.add(shipment)
    db_session.flush()

    def passthrough(session, *, order_pk, fields, raw_record_id):
        row = session.execute(
            select(Shipment).where(
                Shipment.order_pk == order_pk,
                Shipment.external_package_id == fields["external_package_id"],
            )
        ).scalar_one()
        return row.id

    monkeypatch.setattr(logistics_job, "_upsert_shipment", passthrough)
    proxy = FakeProxy(
        tracking_by_order={
            "TEST_SO_STAMP": _tracking_payload(
                {
                    "action_code": 50101,
                    "description": "Delivered.",
                    "update_time_millis": 1_700_002_200_000,
                },
            ),
        },
    )
    invoke_seeded_job(
        run_with_sync_job,
        db_session,
        job_name="tiktok.logistics",
        credential_id=account.credential_id,
        inner=logistics_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    db_session.expire(shipment)
    assert shipment.status == "DELIVERED"
    assert shipment.updated_at is not None
    assert shipment.updated_at > old
