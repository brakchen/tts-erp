"""logistics 全量扫描、快照取消、限流与对账回归（由 test_logistics_job.py 无损拆分而来）。"""


from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from tests._job_invocation import invoke_seeded_job
from tests.jobs_tiktok._logistics_fixtures import (
    FakeProxy,
    _make_account_with_order,
    _seed_orders_raw_record,
    _tracking_payload,
)
from tts_erp_v2.db.models import (
    ChannelAccount,
    SalesOrder,
    Shipment,
    TrackingEvent,
)
from tts_erp_v2.jobs.tiktok import logistics as logistics_job
from tts_erp_v2.sync_worker import watermarks
from tts_erp_v2.sync_worker.job_runner import run_with_sync_job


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
        seed_stub=False,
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


@pytest.mark.parametrize("mode", [None, "off", "shadow", "on", "invalid"])
def test_tracking_always_uses_shipments(db_session, monkeypatch, mode):
    if mode is None:
        monkeypatch.delenv("TTS_ERP_LOGISTICS_TARGET_SOURCE", raising=False)
    else:
        monkeypatch.setenv("TTS_ERP_LOGISTICS_TARGET_SOURCE", mode)
    account = _make_account_with_order(db_session)
    _seed_orders_raw_record(
        db_session,
        order_id="TEST_SO_L",
        tracking_number="TEST_TN_RAW",
        package_id="TEST_PKG_RAW",
        seed_stub=False,
    )
    assert logistics_job._select_tracking_targets(db_session, account_id=account.id) == []
    order = db_session.execute(
        select(SalesOrder).where(SalesOrder.shop_pk == account.id)
    ).scalar_one()
    db_session.add(
        Shipment(
            order_pk=order.id,
            external_package_id="TEST_PKG_NEW",
            tracking_number="TEST_TN_NEW",
        )
    )
    db_session.flush()
    targets = logistics_job._select_tracking_targets(db_session, account_id=account.id)
    assert [(t["external_package_id"], t["tracking_number"]) for t in targets] == [("TEST_PKG_NEW", "TEST_TN_NEW")]


def test_targets_are_oldest_first_and_deduplicated_by_order(db_session):
    account = _make_account_with_order(db_session, order_id="TEST_TARGET_NEWER")
    older = SalesOrder(shop_pk=account.id, order_id="TEST_TARGET_OLDER", status="SHIPPED")
    db_session.add(older)
    db_session.flush()
    newer = db_session.execute(
        select(SalesOrder).where(SalesOrder.order_id == "TEST_TARGET_NEWER")
    ).scalar_one()
    db_session.add_all(
        [
            Shipment(
                order_pk=newer.id, external_package_id="TEST_PKG_NEWER",
                tracking_number="TEST_TN_NEWER", updated_at=datetime(2026, 12, 2, tzinfo=UTC),
            ),
            Shipment(
                order_pk=older.id, external_package_id="TEST_PKG_OLDER",
                tracking_number="TEST_TN_OLDER", updated_at=datetime(2026, 12, 1, tzinfo=UTC),
            ),
            Shipment(
                order_pk=older.id, external_package_id="TEST_PKG_DUP",
                tracking_number="TEST_TN_DUP", updated_at=datetime(2026, 12, 3, tzinfo=UTC),
            ),
        ]
    )
    db_session.flush()
    targets = logistics_job._select_tracking_targets(db_session, account_id=account.id)
    assert [target["order_id"] for target in targets] == ["TEST_TARGET_OLDER", "TEST_TARGET_NEWER"]
    assert [target["external_package_id"] for target in targets] == ["TEST_PKG_OLDER", "TEST_PKG_NEWER"]
    limited = logistics_job._select_tracking_targets(db_session, account_id=account.id, limit=1)
    assert [target["order_id"] for target in limited] == ["TEST_TARGET_OLDER"]
    collapsed = logistics_job._select_tracking_targets(
        db_session, account_id=account.id, limit=3
    )
    assert len(collapsed) == 2 and not collapsed.exhausted
    assert logistics_job._select_tracking_targets(
        db_session, account_id=account.id, limit=4
    ).exhausted


@pytest.mark.parametrize("count", [100, 101, 178])
def test_full_sweep_publishes_after_last_order(db_session, count):
    ids = [f"TEST_SWEEP_{i}" for i in range(count)]
    account = _make_account_with_order(db_session, order_id=ids[0])
    db_session.add_all([
        SalesOrder(shop_pk=account.id, order_id=oid, status="SHIPPED")
        for oid in ids[1:]
    ])
    for oid in ids:
        _seed_orders_raw_record(db_session, order_id=oid, tracking_number=oid, package_id=oid)
    expected = ids
    if count == 178:
        now = datetime.now(UTC)
        for i, oid in enumerate(ids[:70]):
            order = db_session.scalar(select(SalesOrder).where(SalesOrder.order_id == oid))
            order.status = "CANCELED" if i % 2 else "CANCELLED"
            order.shipped_at = order.cancelled_at = now
            shipment = db_session.scalar(select(Shipment).where(Shipment.order_pk == order.id))
            shipment.status = "AWAITING_PICKUP"
            for code in ([110101, 100101] if i == 69 else [110101]):
                db_session.add(TrackingEvent(
                    shipment_id=shipment.id, external_event_key=f"TEST_{code}",
                    action_code=code, event_at=now,
                ))
        expected = ids[69:]
    proxy = FakeProxy(tracking_by_order={
        oid: _tracking_payload({
            "action_code": 50101 if oid == ids[-1] else 20101,
            "description": "TEST_EVENT",
            "update_time_millis": 1_700_002_100_000,
        }) for oid in ids
    })
    result = invoke_seeded_job(
        logistics_job.run, db_session, proxy_call=proxy, shop_id=account.shop_id
    )
    assert result.rows_failed == 0
    assert result.rows_inserted == len(proxy.calls) == len(expected)
    assert {path.split("/")[-2] for _, path in proxy.calls} == set(expected)
    assert watermarks.get_cursor(
        db_session, job_name="tiktok.logistics.success", scope=account.shop_id
    )
    assert db_session.scalar(
        select(Shipment.status).where(Shipment.external_package_id == ids[-1])
    ) == "DELIVERED"


@pytest.mark.parametrize("variant", [
    "safe", "alternate", "open", "no_time", "no_event", "order_delivered",
    "shipped", "delivered", "sibling", "untracked", "repacked", "unknown",
    "lost", "transport", "arrival", "failed", "blank", "terminal", "unknown_status",
])
def test_snapshot_cancellation_requires_all_evidence(db_session, variant):
    account = _make_account_with_order(db_session)
    _seed_orders_raw_record(db_session, order_id="TEST_SO_L", package_id="TEST_PACKAGE")
    order = db_session.scalar(select(SalesOrder).where(SalesOrder.shop_pk == account.id))
    shipment = db_session.scalar(select(Shipment).where(Shipment.order_pk == order.id))
    now = datetime.now(UTC)
    order.status = {"alternate": "CANCELED", "open": "SHIPPED"}.get(variant, "CANCELLED")
    order.shipped_at = now
    order.cancelled_at = None if variant == "no_time" else now
    order.delivered_at = now if variant == "order_delivered" else None
    shipment.shipped_at = now if variant == "shipped" else None
    shipment.delivered_at = now if variant == "delivered" else None
    shipment.status = {"terminal": "DELIVERED", "unknown_status": None}.get(
        variant, "AWAITING_PICKUP"
    )
    if variant == "blank":
        shipment.tracking_number = "   "
    if variant in ("sibling", "untracked"):
        db_session.add(Shipment(
            order_pk=order.id, external_package_id="TEST_SIBLING",
            tracking_number=None if variant == "untracked" else "TEST_NUMBER",
            status="DELIVERED" if variant == "sibling" else "AWAITING_PICKUP",
        ))
    if variant != "no_event":
        db_session.add(TrackingEvent(
            shipment_id=shipment.id, external_event_key="TEST_CANCEL",
            action_code=110101, event_at=now.replace(microsecond=0),
        ))
    extra = {"lost": 100101, "transport": 30201, "arrival": 40101,
             "unknown": 999999, "failed": 70101, "repacked": 20101}
    if variant in extra:
        db_session.add(TrackingEvent(
            shipment_id=shipment.id, external_event_key="TEST_EXTRA",
            action_code=extra[variant], event_at=now.replace(microsecond=999999),
        ))
    db_session.flush()
    targets = logistics_job._select_tracking_targets(db_session, account_id=account.id, limit=None)
    assert targets.candidates == int(variant not in ("blank", "terminal"))
    assert len(targets) == int(variant not in ("safe", "alternate", "blank", "terminal"))


@pytest.mark.parametrize("payload", [
    None, {}, {"code": 0}, {"code": 0, "data": {}},
    {"code": 0, "data": {"tracking": None}},
    {"code": 0, "data": {"tracking": "bad"}},
    _tracking_payload({"description": "TEST_VALID", "update_time_millis": 3000}, {}),
])
def test_invalid_tracking_never_publishes(db_session, payload):
    account = _make_account_with_order(db_session)
    _seed_orders_raw_record(db_session, order_id="TEST_SO_L", package_id="TEST_P")
    result = invoke_seeded_job(
        logistics_job.run, db_session, proxy_call=lambda *a, **k: payload, shop_id=account.shop_id
    )
    assert result.rows_failed == 1
    assert result.rows_inserted == 0
    assert not watermarks.get_cursor(
        db_session, job_name="tiktok.logistics.success", scope=account.shop_id
    )
    assert result.logistics_summary["published"] is False


@pytest.mark.parametrize(("delays", "success"), [([3], True), ([3, 3], False), ([900], False)])
def test_rate_limit_audit(db_session, delays, success):
    from tts_erp_v2.proxy.errors import RateLimitedError
    from tts_erp_v2.proxy.tts_shop.tracking_pacing import Gate, active, round_gate

    account = _make_account_with_order(db_session)
    _seed_orders_raw_record(db_session, order_id="TEST_SO_L", package_id="TEST_P")
    now = [0.0]

    def sleep(seconds):
        assert not db_session.in_transaction()
        now[0] += seconds

    gate = Gate(lambda: now[0], sleep)

    def proxy(*args, **kwargs):
        assert not db_session.in_transaction()
        active.get().acquire()
        if delays:
            raise RateLimitedError("TEST_LIMIT", retry_after_seconds=delays.pop(0))
        return _tracking_payload()

    marker = round_gate.set(gate)
    try:
        row, result = invoke_seeded_job(
            run_with_sync_job, db_session, job_name="tiktok.logistics",
            extra={"run_id": 10, "attempt": 1, "shop_id": account.shop_id},
            inner=logistics_job.run, inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
        )
        saved = db_session.get(type(row), row.id)
        assert saved.extra["run_id"] == 10
        stats = saved.extra["logisticsV2"]
        assert stats["published"] is success
        assert stats["httpAttempts"] == gate.attempts
        assert stats["retryAttempts"] == gate.attempts - 1
        assert bool(stats["cooldownUntil"]) != success
        assert result.rows_failed == int(not success)
    finally:
        round_gate.reset(marker)


@pytest.mark.parametrize(("count", "size", "expected"), [
    (0,100,0),(1,100,1),(99,100,1),(100,100,1),(101,100,2),(199,100,2),
    (200,100,2),(201,100,3),(300,100,3),(301,100,4),(1000,100,10),
    (1001,100,11),(10001,100,101),(601,1,601),(601,37,17),
    (601,None,3),(601,0,3),(601,-1,3),
])
def test_batch_accounting(db_session, monkeypatch, count, size, expected):
    account = _make_account_with_order(db_session)
    keys = logistics_job.TrackingTargets(exhausted=True)
    keys.extend({"order_pk": i, "reclassified": True} for i in range(count))
    keys.full_snapshot = True
    keys.candidates = keys.packages = count

    def frozen(session, *, account_id, limit):
        assert limit is None
        return keys

    monkeypatch.setattr(logistics_job, "_select_tracking_targets", frozen)
    result = invoke_seeded_job(logistics_job.run, db_session, shop_id=account.shop_id,
                               proxy_call=FakeProxy(), page_size=size)
    stats = result.logistics_summary
    assert stats["plannedBatches"] == stats["visitedBatches"] == expected
    assert stats["published"] and stats["reclassifiedOrders"] == count
    assert stats["lastBatchSize"] == (count - (expected-1)*stats["batchSize"] if count else 0)


@pytest.mark.parametrize("fault", ["missing", "duplicate", "extra"])
def test_reconciliation_rejects_wrong_membership(db_session, monkeypatch, fault):
    account = _make_account_with_order(db_session)
    keys = logistics_job.TrackingTargets(exhausted=True)
    keys.extend({"order_pk": i, "reclassified": True} for i in range(10001))
    keys.full_snapshot = True
    keys.candidates = keys.packages = len(keys)
    monkeypatch.setattr(logistics_job, "_select_tracking_targets", lambda *a, **k: keys)

    def details(session, shop, batch):
        if batch[-1]["order_pk"] != 10000:
            return batch
        if fault == "missing":
            return []
        return [{"order_pk": 0 if fault == "duplicate" else 10001, "reclassified": True}]

    monkeypatch.setattr(logistics_job.logistics_targets, "details", details)
    if fault == "missing":
        result = invoke_seeded_job(logistics_job.run, db_session, shop_id=account.shop_id,
                                   proxy_call=FakeProxy())
        assert result.logistics_summary["unprocessedOrders"] == 1
    else:
        with pytest.raises(RuntimeError, match="membership"):
            invoke_seeded_job(logistics_job.run, db_session, shop_id=account.shop_id,
                              proxy_call=FakeProxy())
    assert not watermarks.get_cursor(db_session, job_name="tiktok.logistics.success",
                                     scope=account.shop_id)


def test_three_shop_missing_to_partial_to_full(db_session):
    from tests._job_invocation import authorize_test_shop
    from tts_erp_v2.reporting.after_sales_monitor import context

    shops = {}
    for size in (113, 178, 176):
        name = f"TEST_RESTORE_{size}"
        account = ChannelAccount(platform="tiktok", shop_id=name, status="active")
        db_session.add(account)
        db_session.flush()
        shops[account.id] = name
        authorize_test_shop(db_session, account.id, name)
        for source in ("orders", "after_sales"):
            watermarks.set_cursor(db_session, job_name=f"tiktok.{source}.success",
                                  scope=name, cursor_epoch_ms=int(datetime.now(UTC).timestamp()*1000))
        for index in range(size):
            oid = f"{name}_{index}"
            order = SalesOrder(shop_pk=account.id, order_id=oid, status="SHIPPED")
            db_session.add(order)
            db_session.flush()
            db_session.add(Shipment(order_pk=order.id, tracking_number=oid,
                                    external_package_id=oid, status="AWAITING_PICKUP"))
    db_session.flush()
    for pk in shops:
        assert context(db_session, pk)[1]["coverage"]["mode"] == "UNAVAILABLE"
    for pk, name in shops.items():
        result = invoke_seeded_job(logistics_job.run, db_session, proxy_call=FakeProxy(), shop_id=name)
        assert result.logistics_summary["published"]
        assert context(db_session, pk)[1]["coverage"]["mode"] == "FULL"
        coverage = context(db_session)[1]["coverage"]
        assert pk in coverage["includedShopPks"]
        if pk != max(shops):
            assert coverage["mode"] == "PARTIAL"
    assert set(shops).issubset(coverage["includedShopPks"])


def test_terminal_recheck_and_new_membership(db_session):
    from tts_erp_v2.jobs.tiktok.logistics_targets import details

    account = _make_account_with_order(db_session)
    _seed_orders_raw_record(db_session, order_id="TEST_SO_L", package_id="TEST_OLD")
    keys = logistics_job._select_tracking_targets(db_session, account_id=account.id, limit=None)
    old = db_session.get(Shipment, keys[0]["shipment_id"])
    old.status = "DELIVERED"
    db_session.flush()
    assert details(db_session, account.id, keys) == [{"reclassified": True}]
    db_session.add(Shipment(order_pk=old.order_pk, external_package_id="TEST_OTHER",
                            tracking_number="TEST_NEW", status="AWAITING_PICKUP"))
    db_session.flush()
    assert details(db_session, account.id, keys) == [{"invalid": True}]
    new = logistics_job._select_tracking_targets(db_session, account_id=account.id, limit=None)
    assert new[0]["shipment_id"] != old.id


def test_replacement_tracking_and_unstubbed_siblings_require_fetch(db_session):
    account = _make_account_with_order(db_session)
    oid = "TEST_SO_L"
    raw = _seed_orders_raw_record(db_session, order_id=oid, package_id="TEST_SINGLE")
    order = db_session.scalar(select(SalesOrder).where(SalesOrder.shop_pk == account.id))
    order.raw_record_id = raw.id
    order.status = "CANCELLED"
    order.cancelled_at = datetime.now(UTC)
    shipment = db_session.scalar(select(Shipment).where(Shipment.order_pk == order.id))
    shipment.status = "AWAITING_PICKUP"
    response = _tracking_payload({"action_code": 110101, "description": "TEST_CANCEL",
                                  "update_time_millis": 1_700_002_100_000})
    proxy = FakeProxy(tracking_by_order={oid: response})

    def sweep():
        return invoke_seeded_job(logistics_job.run, db_session, proxy_call=proxy,
                                  shop_id=account.shop_id).rows_total

    assert sweep() == 1
    assert sweep() == 0
    replacement = _seed_orders_raw_record(db_session, order_id=oid,
                                           package_id="TEST_SINGLE", tracking_number="TEST_NEXT")
    order.raw_record_id = replacement.id
    proxy.tracking_by_order[oid] = _tracking_payload()
    assert sweep() == 1
    assert sweep() == 1
    proxy.tracking_by_order[oid] = response
    assert sweep() == 1
    assert sweep() == 0
    replacement.payload = {**replacement.payload,
                           "packages": [{"id": "TEST_SINGLE"}, {"id": "TEST_SECOND"}]}
    assert sweep() == 1
