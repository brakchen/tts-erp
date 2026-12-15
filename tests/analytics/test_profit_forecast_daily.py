"""Real ERP tables through the daily V14/V15 pipeline, using a tiny numerical tree."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from tests._job_invocation import authorize_test_shop
from tests.analytics.test_forecast_settlement import _tx
from tts_erp_v2.analytics.forecast_audit.daily import JOBS, run_daily
from tts_erp_v2.analytics.forecast_audit.pricing import load_prices
from tts_erp_v2.analytics.forecast_audit.review import review_run
from tts_erp_v2.analytics.forecast_audit.serving import NUM, STAGES, STATES
from tts_erp_v2.analytics.forecast_audit.settlement import sync_outcomes
from tts_erp_v2.db.models.after_sales import Case
from tts_erp_v2.db.models.commerce import (
    ChannelAccount,
    ChannelProduct,
    SalesOrder,
    SalesOrderLine,
)
from tts_erp_v2.db.models.fx import ExchangeRate, ExchangeRateSnapshot
from tts_erp_v2.db.models.integration import RawRecord, SyncJob
from tts_erp_v2.db.models.miaoshou import MiaoshouPurchasePrice
from tts_erp_v2.db.models.procurement import ManualProductCost
from tts_erp_v2.db.models.profit_forecast import (
    ProfitForecastPurchaseVersion,
    ProfitForecastRun,
)
from tts_erp_v2.proxy.token_service import upsert_credentials

CUT = datetime(2099, 10, 9, 17, tzinfo=UTC)
HOUR = timedelta(hours=1)


def _add(session, obj):
    session.add(obj)
    session.flush()
    return obj


def _model(shop: int, support: int = 30):
    return {
        "version": "stage-eb-v15",
        "fit_day": "2099-10-07",
        "price_time": (CUT - HOUR).isoformat(),
        "strategy": "age_half",
        "num": NUM,
        "stages": STAGES,
        "shop_order": [shop],
        "shops": {
            shop: {
                "support": support,
                "n": 50,
                "pool": 200,
                "original": "0.70",
                "keep": "0.80",
                "reverse": "-20000",
                "cat_loss": "-5",
                "rates": {k: ["0.1", "0"] for k in STATES},
            }
        },
        "stress_rate": "0.05",
        "risks": {
            i: {
                "app": 10,
                "loss_app": 9,
                "no_app": 30,
                "loss_without_app": 0,
                "p_if_open": "0.9",
            }
            for i in range(16)
        },
        "trees": [{"splits": [[0, 3]], "leaves": [5, -5]}],
        "scale": 1,
        "bias": 0,
    }


@pytest.fixture
def setup(db_session, tmp_path):
    s = db_session
    shop = _add(
        s,
        ChannelAccount(
            platform="tiktok",
            shop_id="TEST_PF_PIPE",
            account_name="TEST_PF_PIPE",
            region="VN",
        ),
    )
    authorize_test_shop(s, shop.id, shop.shop_id)
    product = _add(
        s, ChannelProduct(shop_pk=shop.id, spu_id="TEST_PRODUCT_PF", status="ACTIVATE")
    )
    for name in JOBS:
        _add(
            s,
            SyncJob(
                job_name=name,
                status="succeeded",
                extra={"shop_id": shop.shop_id},
                started_at=CUT - HOUR,
                finished_at=CUT - HOUR / 2,
            ),
        )
    snap = _add(
        s,
        ExchangeRateSnapshot(
            base_code="USD",
            upstream_last_update=CUT - HOUR,
            fetched_at=CUT - HOUR,
            rates_count=2,
        ),
    )
    for code, rate in (("CNY", 7), ("VND", 28000)):
        _add(
            s,
            ExchangeRate(
                snapshot_id=snap.id, base_code="USD", target_code=code, rate=rate
            ),
        )
    for when, to, cost in ((CUT - HOUR, CUT, 30), (CUT, None, 35)):
        _add(
            s,
            ManualProductCost(
                spu_pk=product.id,
                unit_cost=cost,
                currency="CNY",
                valid_from=when,
                valid_to=to,
                created_at=when,
            ),
        )
    path = tmp_path / "bundle.json"

    def publish(model=None, *, intraday=False, now=CUT + HOUR):
        path.write_text(json.dumps(model or _model(shop.id)), encoding="utf8")
        return run_daily(
            s,
            now=now,
            intraday=intraday,
            model_path=path,
            expected_sha256=sha256(path.read_bytes()).hexdigest(),
        )

    def order(key, **kwargs):
        o = _add(
            s,
            SalesOrder(
                shop_pk=shop.id,
                order_id="TEST_PF_" + key,
                currency="VND",
                order_time=kwargs.pop("order_time", CUT - HOUR * 30),
                status="DELIVERED",
                **kwargs,
            ),
        )
        _add(
            s,
            SalesOrderLine(
                order_pk=o.id,
                external_line_id="TEST_LINE_" + key,
                spu_pk=product.id,
                quantity=1,
                currency="VND",
                unit_price=400000,
            ),
        )
        return o

    return shop, publish, order


def test_intraday_freezes_new_orders_and_keeps_close(db_session, setup):
    from tts_erp_v2.analytics.forecast_audit.operating import latest_batch
    from tts_erp_v2.analytics.outstanding_profit import read_snapshot

    shop, publish, order = setup
    fresh = order("fresh", order_time=CUT + HOUR / 4)
    order("later", order_time=CUT + HOUR * 1.2)
    close = publish()
    assert close["order_count"] == 0
    early = publish(intraday=True, now=CUT + HOUR / 2)
    assert early["inserted"] and early["order_count"] == 1
    assert not publish(intraday=True, now=CUT + HOUR * 0.75)["inserted"]
    late = publish(intraday=True, now=CUT + HOUR * 1.4)
    assert late["order_count"] == 2
    assert str(db_session.scalar(latest_batch(CUT + HOUR))) == early["run_id"]
    assert str(db_session.scalar(latest_batch(CUT + HOUR * 2))) == late["run_id"]
    assert publish()["run_id"] == close["run_id"]
    report = review_run(db_session, UUID(early["run_id"]), known_at=CUT + HOUR * 2)
    assert report["orders"][0]["order_pk"] == fresh.id
    snapshot = read_snapshot(
        db_session,
        [{"shop_pk": shop.id, "shop_alias": "test"}],
        as_of_date=(CUT + HOUR * 7).date(),
        run_id=None,
        known_at=CUT + HOUR * 2,
    )
    assert snapshot["run"]["isIntraday"]
    assert snapshot["run"]["runId"] == late["run_id"]
    assert report["orders"][0]["features"]["day_age"] == 0
    _tx(db_session, fresh, CUT + HOUR * 2, 320000)
    sync_outcomes(db_session, observed_at=CUT + HOUR * 3)
    for batch in (early, late):
        settled = review_run(db_session, UUID(batch["run_id"]), known_at=CUT + HOUR * 4)
        assert settled["totals"]["confirmed_count"] == 1
        matched = next(row for row in settled["orders"] if row["order_pk"] == fresh.id)
        assert (
            matched["expected_minus_actual_cny"]
            == matched["expected_cny"] - matched["actual_cny"]
        )


def test_both_paths_and_real_reconciliation(db_session, setup):
    shop, publish, order = setup
    pre = order("early")
    signed = order("signed", delivered_at=CUT - HOUR)
    delayed = order(
        "late", order_time=CUT - 30 * 24 * HOUR, delivered_at=CUT - 17 * 24 * HOUR
    )
    pending = order("book", delivered_at=CUT - 4 * HOUR)
    _tx(db_session, pending, CUT - HOUR, 180000, status="PROCESSING")
    paid = order("closed")
    _tx(db_session, paid, CUT - HOUR, 300000)
    order("future", order_time=CUT)
    order("cancel", cancelled_at=CUT - HOUR)
    result = publish()
    assert result["inserted"] and result["order_count"] == 4
    assert result["as_of_date"] == "2099-10-09"
    assert not publish()["inserted"]
    key = UUID(result["run_id"])
    report = review_run(db_session, key, known_at=CUT + HOUR)
    assert report["run"]["manifest"]["shop_pks"] == [shop.id]
    rows = {r["order_pk"]: r for r in report["orders"]}
    assert rows[pre.id]["selected_model"] == "cat"
    assert rows[pre.id]["expected_cny"] == Decimal("44.2")
    assert Decimal(rows[pre.id]["candidates"]["v14"]["expected_cny"]) == Decimal("32.5")
    assert rows[signed.id]["selected_model"] == "status_mid"
    assert rows[signed.id]["loss_probability"] == Decimal("0.05")
    assert rows[signed.id]["expected_cny"] == Decimal("41.00")
    assert rows[signed.id]["stress_cny"] == 36
    assert rows[delayed.id]["signed_age"] == 16
    assert rows[delayed.id]["selected_model"] == "status"
    assert rows[delayed.id]["loss_probability"] == Decimal("0.1")
    assert "over_21_days" in rows[delayed.id]["features"]["quality_flags"]
    assert rows[pending.id]["expected_cny"] == rows[pending.id]["stress_cny"] == 15
    assert rows[pending.id]["loss_probability"] is None
    _tx(db_session, signed, CUT + HOUR, 320000)
    assert sync_outcomes(db_session, observed_at=CUT + HOUR * 2) == 4
    assert sync_outcomes(db_session, observed_at=CUT + HOUR * 3) == 0
    check = review_run(db_session, key, known_at=CUT + HOUR * 3)
    assert check["totals"]["confirmed_count"] == 1
    assert check["totals"]["actual_cny"] is None
    assert check["totals"]["matched_actual_cny"] == 45
    assert check["totals"]["matched_error_components_cny"]["cost"] == 5


def test_successful_refund_uses_known_vnd_at_close(db_session, setup):
    shop, publish, order = setup
    cases = {}
    for key, amount, currency in (
        ("full", 400000, "VND"),
        ("partial", 100000, "VND"),
        ("missing", None, "VND"),
        ("currency", 400000, "USD"),
    ):
        item = order(key, delivered_at=CUT - 2 * HOUR)
        cases[key] = item.id
        _add(
            db_session,
            Case(
                shop_pk=shop.id,
                order_pk=item.id,
                external_case_id=f"TEST_SUCCESS_{key}",
                case_type="REFUND_ONLY",
                status="RETURN_OR_REFUND_REQUEST_SUCCESS",
                refund_amount=amount,
                currency=currency,
                synced_at=CUT - HOUR,
            ),
        )
    report = review_run(db_session, UUID(publish()["run_id"]), known_at=CUT + HOUR)
    rows = {r["order_pk"]: r for r in report["orders"]}
    full, partial = rows[cases["full"]], rows[cases["partial"]]
    assert full["stage"] == "REFUND" and full["expected_cny"] == -35
    assert partial["stage"] == "PARTIAL"
    assert Decimal(partial["features"]["refund_ratio"]) == Decimal("0.25")
    for key in ("missing", "currency"):
        row = rows[cases[key]]
        assert row["stage"] == "SIGNED" and row["features"]["claim_live"]
        assert "unpriced_refund" in row["features"]["quality_flags"]


def test_processing_full_refund_caps_stale_proceeds_and_retains_fees(db_session, setup):
    shop, publish, order = setup
    orders = {}
    for key, amount, net, posted in (
        ("old_sale", 400000, 320000, 0),
        ("fees", 400000, -8000, -100000),
        ("posted", 400000, 24000, -400000),
        ("partial", 100000, 320000, 0),
    ):
        item = order(key, delivered_at=CUT - 4 * HOUR)
        orders[key] = item.id
        _tx(db_session, item, CUT - 2 * HOUR, net, status="PROCESSING", refund=posted)
        _add(
            db_session,
            Case(
                shop_pk=shop.id,
                order_pk=item.id,
                external_case_id=f"TEST_PROCESSING_{key}",
                case_type="REFUND_ONLY",
                status="RETURN_OR_REFUND_REQUEST_SUCCESS",
                refund_amount=amount,
                currency="VND",
                synced_at=CUT - HOUR,
            ),
        )
    report = review_run(db_session, UUID(publish()["run_id"]), known_at=CUT + HOUR)
    rows = {r["order_pk"]: r for r in report["orders"]}
    for key, original, estimated, profit in (
        ("old_sale", 320000, 0, -30),
        ("fees", -8000, -8000, -32),
    ):
        row = rows[orders[key]]
        assert row["selected_model"] == "processing"
        assert row["expected_cny"] == row["stress_cny"] == profit
        assert row["features"]["routing_reason"] == "full_refund_pending"
        params = row["features"]["parameters"]
        assert Decimal(params["success_refund_vnd"]) == 400000
        assert Decimal(params["statement_net_vnd"]) == original
        assert Decimal(params["estimated_net_vnd"]) == estimated
    # Already-reflected refunds (even with compensation) and partial claims
    # retain the original processing formula, 4000 VND/CNY and cost of 30.
    for key, profit in (("posted", -24), ("partial", 50)):
        row = rows[orders[key]]
        assert row["features"]["routing_reason"] == "visible_statement_net"
        assert row["expected_cny"] == row["stress_cny"] == profit


def test_historical_versions_and_multiple_applications(db_session, setup):
    shop, publish, order = setup
    o = order(
        "history",
        delivered_at=CUT - HOUR,
        order_modify_time=CUT + HOUR,
        cancelled_at=CUT - HOUR,
    )
    _add(
        db_session,
        RawRecord(
            endpoint="/order/202309/orders/search",
            external_id=o.order_id,
            captured_at=CUT - HOUR,
            synced_at=CUT - HOUR,
            payload={
                "id": o.order_id,
                "create_time": int(o.order_time.timestamp()),
                "update_time": int((CUT - HOUR).timestamp()),
                "delivered_time": int((CUT - HOUR).timestamp()),
                "line_items": [
                    {
                        "id": "TEST_LINE_history",
                        "currency": "VND",
                        "sale_price": "400000",
                    }
                ],
            },
        ),
    )
    for key in ("TEST_CASE_WITHDRAWN", "TEST_CASE_ACTIVE"):
        _add(
            db_session,
            Case(
                shop_pk=shop.id,
                order_pk=o.id,
                external_case_id=key,
                case_type="REFUND_ONLY",
                status="RETURN_OR_REFUND_REQUEST_COMPLETE",
                synced_at=CUT - HOUR,
            ),
        )
        for t, state in (
            (CUT - HOUR, "RETURN_OR_REFUND_REQUEST_PENDING"),
            (
                CUT - HOUR / 2 if key.endswith("WITHDRAWN") else CUT,
                "RETURN_OR_REFUND_REQUEST_CANCEL",
            ),
        ):
            _add(
                db_session,
                RawRecord(
                    endpoint="/return_refund/202309/returns/search",
                    external_id=key,
                    captured_at=t,
                    synced_at=t,
                    payload={
                        "order_id": o.order_id,
                        "update_time": int(t.timestamp()),
                        "return_status": state,
                    },
                ),
            )
    _add(
        db_session,
        RawRecord(
            endpoint="/return_refund/202309/returns/search",
            external_id="TEST_CASE_ACTIVE",
            captured_at=CUT - HOUR / 4,
            synced_at=CUT - HOUR / 4,
            payload={
                "order_id": "TEST_OTHER",
                "return_status": "RETURN_OR_REFUND_REQUEST_CANCEL",
            },
        ),
    )
    r = review_run(db_session, UUID(publish()["run_id"]), known_at=CUT)["orders"][0]
    assert r["stage"] == "SIGNED" and r["features"]["claim_live"]
    assert r["loss_probability"] == Decimal("0.9")
    assert r["expected_cny"] == -27


@pytest.mark.parametrize("late_product", [False, True])
def test_line_changed_without_parent_uses_only_pre_close_evidence(
    db_session, setup, late_product
):
    shop, publish, _ = setup
    o = _add(
        db_session,
        SalesOrder(
            shop_pk=shop.id,
            order_id="TEST_PF_LINE_ONLY",
            order_time=CUT - 30 * HOUR,
            order_modify_time=CUT - HOUR,
            delivered_at=CUT - HOUR,
            currency="VND",
            status="DELIVERED",
        ),
    )
    original = db_session.scalar(
        select(ChannelProduct).where(ChannelProduct.shop_pk == shop.id)
    )
    linked = _add(
        db_session,
        ChannelProduct(
            shop_pk=shop.id,
            spu_id="TEST_LATER_LINK",
            status="ACTIVATE",
            synced_at=CUT if late_product else CUT - HOUR,
        ),
    )
    # One case only fills the catalog link. The other also changes the
    # quantity, unit price and product. Neither updates the order header.
    line = _add(
        db_session,
        SalesOrderLine(
            order_pk=o.id,
            external_line_id="TEST_LINE_RELINKED",
            external_product_id_snapshot=linked.spu_id,
            spu_pk=linked.id,
            quantity=2 if late_product else 9,
            currency="VND",
            unit_price=400000 if late_product else 900000,
            synced_at=CUT - HOUR,
            updated_at=CUT,
        ),
    )
    for seen in (CUT - HOUR, CUT):
        _add(
            db_session,
            RawRecord(
                endpoint="/order/202309/orders",
                external_id=o.order_id,
                captured_at=seen,
                synced_at=seen,
                payload={
                    "id": o.order_id,
                    "update_time": int((CUT - HOUR).timestamp()),
                    "line_items": [
                        {
                            "id": line.external_line_id,
                            "product_id": (
                                linked.spu_id
                                if late_product or seen == CUT
                                else original.spu_id
                            ),
                            "quantity": 2 if seen < CUT else 9,
                            "sale_price": "400000" if seen < CUT else "900000",
                            "currency": "VND",
                        }
                    ],
                },
            ),
        )
    row = review_run(db_session, UUID(publish()["run_id"]), known_at=CUT)["orders"][0]
    assert row["stage"] == "SIGNED"
    assert row["gmv_cny"] == 200 and row["cost_cny"] == 60
    recovered = row["features"]["lines"][0]
    assert recovered["qty"] == 2
    assert recovered["spu_pk"] == (None if late_product else original.id)
    assert recovered["source"] == ("shop_median" if late_product else "manual")


def test_changed_line_without_pre_close_evidence_stops_publication(db_session, setup):
    _, publish, order = setup
    o = order("NO_PRE_CLOSE_LINE")
    _add(
        db_session,
        SalesOrderLine(
            order_pk=o.id,
            external_line_id="TEST_UNVERIFIED_LINE",
            quantity=1,
            currency="VND",
            unit_price=900000,
            synced_at=CUT - HOUR,
            updated_at=CUT,
        ),
    )
    with pytest.raises(ValueError, match="missing pre-close price observation"):
        publish()


def test_weak_coverage_and_new_shop(db_session, setup):
    shop, publish, order = setup
    order("signed", delivered_at=CUT - HOUR)
    order("pre")
    job = db_session.scalar(
        select(SyncJob).where(
            SyncJob.job_name == "tiktok.after_sales", SyncJob.started_at == CUT - HOUR
        )
    )
    job.rows_failed = 1
    db_session.flush()
    report = review_run(
        db_session, UUID(publish(_model(shop.id, 29))["run_id"]), known_at=CUT
    )
    assert "claims_incomplete" in report["run"]["manifest"]["data_flags"]
    assert report["totals"]["signed"]["unbilled_full_loss_rate"] == Decimal("0.1")
    assert {o["selected_model"] for o in report["orders"]} == {"status_mid", "v14"}


def test_purchase_price_repeats_and_replacements_preserve_close(
    db_session, setup, monkeypatch
):
    monkeypatch.setenv("TTS_ERP_FERNET_KEY", Fernet.generate_key().decode())
    credential = upsert_credentials(
        db_session,
        provider="miaoshou",
        external_account_id="TEST_PF_PURCHASE_APP",
        plaintext_access_token="TEST_KEY",
        plaintext_refresh_token="TEST_REFRESH",
    )
    shop, _, _ = setup
    product = _add(
        db_session, ChannelProduct(shop_pk=shop.id, spu_id="TEST_PF_PURCHASE")
    )
    price = _add(
        db_session,
        MiaoshouPurchasePrice(
            shop_pk=shop.id,
            spu_id=product.spu_id,
            credential_id=credential.id,
            miaoshou_shop_id="TEST_PF",
            unit_cost=18,
            source_purchase_order_sn="TEST_SN",
            source_item_id="TEST_ITEM",
            source_purchase_at=CUT - 2 * HOUR,
            synced_at=CUT - HOUR,
            resolution_status="matched_shop",
            evidence={},
        ),
    )

    def cost(stamp):
        return load_prices(db_session, [shop.id], stamp).cost(shop.id, product.id)[:2]

    price.synced_at = CUT + HOUR
    db_session.flush()
    assert cost(CUT) == (18, "purchase")
    price.unit_cost = 29
    price.source_purchase_at = CUT - HOUR
    price.synced_at = CUT + 2 * HOUR
    db_session.flush()
    assert cost(CUT + 2 * HOUR) == (18, "purchase")
    assert cost(CUT + 3 * HOUR) == (29, "purchase")
    price.resolution_status = "unmatched_database_shop"
    price.synced_at = CUT + 4 * HOUR
    db_session.flush()
    assert cost(CUT + 5 * HOUR)[1] != "purchase"
    assert cost(CUT) == (18, "purchase")
    assert (
        len(
            list(
                db_session.scalars(
                    select(ProfitForecastPurchaseVersion).where(
                        ProfitForecastPurchaseVersion.purchase_pk == price.id
                    )
                )
            )
        )
        == 3
    )


def test_later_incomplete_finance_blocks_older_success(db_session, setup):
    shop, publish, _ = setup
    _add(
        db_session,
        SyncJob(
            job_name="tiktok.finance",
            status="succeeded",
            rows_failed=1,
            extra={"shop_id": shop.shop_id},
            started_at=CUT - HOUR / 3,
            finished_at=CUT - HOUR / 4,
        ),
    )
    with pytest.raises(ValueError, match="incomplete finance"):
        publish()
    assert db_session.scalar(select(ProfitForecastRun.run_id)) is None
    _add(
        db_session,
        SyncJob(
            job_name="tiktok.finance",
            status="succeeded",
            rows_failed=0,
            extra={"shop_id": shop.shop_id},
            started_at=CUT - HOUR / 5,
            finished_at=CUT - HOUR / 6,
        ),
    )
    assert publish()["inserted"]


def test_empty_pool_and_failed_publication_guards(db_session, setup, tmp_path):
    shop, publish, _ = setup
    bad = _model(shop.id)
    bad["price_time"] = (CUT + HOUR / 2).isoformat()
    waiting = publish(bad)
    assert waiting["pending_first_close"] and not waiting["inserted"]
    assert waiting["run_id"] is None
    assert db_session.scalar(select(ProfitForecastRun.run_id)) is None
    bad["price_time"] = (CUT + HOUR).isoformat()
    with pytest.raises(ValueError, match="later evidence"):
        publish(bad)
    with pytest.raises(ValueError, match="checksum"):
        run_daily(
            db_session,
            now=CUT,
            model_path=tmp_path / "bundle.json",
            expected_sha256="0" * 64,
        )
    job = db_session.scalar(
        select(SyncJob).where(
            SyncJob.job_name == "tiktok.orders", SyncJob.started_at == CUT - HOUR
        )
    )
    job.rows_failed = 1
    db_session.flush()
    with pytest.raises(ValueError, match="orders sync"):
        publish()
    assert not db_session.scalar(
        select(ProfitForecastRun).where(ProfitForecastRun.cutoff_at == CUT)
    )
    job.rows_failed = 0
    db_session.flush()
    result = publish()
    assert result["inserted"] and result["order_count"] == 0
    assert (
        review_run(db_session, UUID(result["run_id"]), known_at=CUT)["totals"][
            "expected_cny"
        ]
        == 0
    )


def test_delivery_day_fifteen_uses_live_risk_and_recent_receipts(db_session, setup):
    from tts_erp_v2.analytics.outstanding_profit import read_snapshot
    from tts_erp_v2.db.models.fulfillment import Shipment, TrackingEvent

    shop, publish, order = setup
    o = order("D15", order_time=CUT - 23 * 24 * HOUR)
    shipment = _add(
        db_session,
        Shipment(
            order_pk=o.id,
            external_package_id="TEST_PF_PACKAGE",
            synced_at=CUT - 20 * 24 * HOUR,
        ),
    )
    for action, seen in ((50101, CUT - 16 * 24 * HOUR), (80101, CUT)):
        _add(
            db_session,
            TrackingEvent(
                shipment_id=shipment.id,
                external_event_key=f"TEST_EVT_{action}",
                action_code=action,
                event_at=seen - HOUR,
                synced_at=seen,
            ),
        )
    result = publish()
    row = review_run(db_session, UUID(result["run_id"]), known_at=CUT)["orders"][0]
    assert row["signed_age"] == 15 and row["stage"] == "SIGNED"
    assert row["features"]["action_codes"] == [50101]
    assert row["loss_probability"] == Decimal("0.05")
    assert row["expected_cny"] == Decimal("45.75")
    response = read_snapshot(
        db_session,
        [{"shop_pk": shop.id, "shop_alias": "TEST_STORE", "account_name": None}],
        as_of_date=None,
        run_id=None,
        known_at=CUT + HOUR,
    )
    assert response["run"]["runId"] == result["run_id"]
    assert response["totals"]["expectedContributionCny"] == "45.75"
    assert response["totals"]["v14ContributionCny"] == "32.50"
    assert response["totals"]["stressContributionCny"] == "40.75"
    assert response["totals"]["actualContributionCny"] is None


def test_v16_keeps_the_official_population_and_uses_only_normal_receipt_delta(
    db_session, setup, monkeypatch
):
    from tts_erp_v2.analytics.forecast_audit import shadow
    from tts_erp_v2.analytics.forecast_audit.receipt import Receipt, Receipts
    from tts_erp_v2.analytics.outstanding_profit import read_snapshot

    shop, publish, order = setup
    before = order("shadow_early")
    signed = order(
        "shadow_signed", delivered_at=CUT - HOUR, order_time=CUT - 20 * 24 * HOUR
    )
    delayed = order(
        "shadow_old", delivered_at=CUT - 16 * 24 * HOUR, order_time=CUT - 21 * 24 * HOUR
    )
    pending = order("shadow_processing", delivered_at=CUT - HOUR)
    _tx(db_session, pending, CUT - HOUR, 180000, status="PROCESSING")
    official = UUID(publish()["run_id"])
    initial = review_run(db_session, official, known_at=CUT)
    product = db_session.scalar(
        select(SalesOrderLine.spu_pk).where(SalesOrderLine.order_pk == signed.id)
    )
    # A new order and a payment after the close must not change the frozen population.
    order("shadow_new", order_time=CUT + HOUR)
    _tx(db_session, signed, CUT + HOUR, 320000)
    calls = []

    def fit(session, shops, cutoff, ids):
        calls.append((shops, cutoff, ids))
        return Receipts(
            "1" * 64,
            {
                (shop.id, signed.id): Receipt(
                    fresh=True,
                    fee_rate=Decimal("0.30"),
                    merchant_vnd=Decimal(420000),
                    sale_vnd=Decimal(400000),
                    rate=Decimal("0.68"),
                    shop_n=45,
                    spu_n=12,
                    spu_pk=product,
                    last_paid_at=CUT - HOUR,
                    fee_on=CUT.date(),
                    fee_available_at=CUT - HOUR,
                )
            },
        )

    monkeypatch.setattr(shadow, "fit_receipts", fit)
    other = shadow.run_shadow(db_session, official, backfill=False)
    assert other.inserted and other.order_count == 4
    assert not shadow.run_shadow(db_session, official).inserted
    assert calls == [([shop.id], CUT, [signed.id])]
    assert review_run(db_session, official, known_at=CUT) == initial
    run = db_session.get(ProfitForecastRun, other.run_id)
    assert (
        set(run.manifest["data_flags"]) & {"production_daily", "shadow_backfill"}
        == set()
    )
    assert f"baseline:{official}" in run.manifest["data_flags"]
    baseline = {r["order_pk"]: r for r in initial["orders"]}
    result = {
        r["order_pk"]: r
        for r in review_run(db_session, other.run_id, known_at=CUT)["orders"]
    }
    assert baseline.keys() == result.keys()
    for pk in result:
        for key in (
            "gmv_cny",
            "cost_cny",
            "fx_vnd_per_cny",
            "loss_probability",
            "bucket",
            "signed_age",
            "stage",
        ):
            assert result[pk][key] == baseline[pk][key]
    for item in (before, delayed, pending):
        for key in ("expected_cny", "stress_cny"):
            assert result[item.id][key] == baseline[item.id][key]
    assert result[delayed.id]["signed_age"] == 15
    assert result[delayed.id]["features"]["routing_reason"] == "v15_signed_tail"
    r = result[signed.id]
    # V15 normal 75, fee 70, product 71.4, residual loss probability 5%.
    assert r["expected_cny"] == Decimal("36.915")
    assert r["stress_cny"] == Decimal("31.915")
    assert r["features"]["routing_reason"] == "v16_both"
    assert Decimal(r["features"]["parameters"]["v16_spu_n"]) == 12
    response = read_snapshot(
        db_session,
        [{"shop_pk": shop.id, "shop_alias": "TEST_SHADOW", "account_name": None}],
        as_of_date=None,
        run_id=None,
        known_at=CUT + 2 * HOUR,
    )
    assert [item["runId"] for item in response["runs"]] == [str(official)]
    assert sync_outcomes(db_session, observed_at=CUT + 2 * HOUR) == 4
    for key in (official, other.run_id):
        assert (
            review_run(db_session, key, known_at=CUT + 3 * HOUR)["totals"][
                "matched_actual_cny"
            ]
            == 45
        )


def test_shadow_missing_or_stale_receipt_and_single_leg_fallback(db_session, setup):
    from tts_erp_v2.analytics.forecast_audit.receipt import Receipt
    from tts_erp_v2.analytics.forecast_audit.shadow import _frozen, predict, run_shadow
    from tts_erp_v2.db.models.profit_forecast import ProfitForecastOrder as Order

    _, publish, order = setup
    signed = order("fallback", delivered_at=CUT - HOUR)
    key = UUID(publish()["run_id"])
    base = _frozen(db_session.get(Order, (key, signed.id)))
    for receipt in [
        Receipt(fresh=True),
        Receipt(fresh=False, fee_rate=Decimal("0.30")),
    ]:
        result = predict(base, receipt)
        assert result.candidates["fresh_guard"] == base.candidates[base.selected_model]
    half = predict(base, Receipt(fresh=True, fee_rate=Decimal("0.30")))
    assert half.candidates["fresh_guard"].expected_cny == Decimal("38.625")
    assert half.features.routing_reason == "v16_fee_half"
    # With no raw history the shadow still archives every order and the cause.
    other = run_shadow(db_session, key)
    assert (
        "shadow_backfill"
        in db_session.get(ProfitForecastRun, other.run_id).manifest["data_flags"]
    )
    assert db_session.get(Order, (other.run_id, signed.id)).expected_cny == 41
    with pytest.raises(ValueError, match="official V15"):
        run_shadow(db_session, other.run_id)


def test_shadow_archives_empty_shop(db_session, setup):
    from tts_erp_v2.analytics.forecast_audit.shadow import run_shadow

    shop, publish, _ = setup
    official = UUID(publish()["run_id"])
    result = run_shadow(db_session, official)
    assert result.order_count == 0 and result.inserted
    assert db_session.get(ProfitForecastRun, result.run_id).manifest["shop_pks"] == [
        shop.id
    ]


def test_vietnam_rollover_retry_and_batch_precedence(
    db_session, setup, monkeypatch, caplog
):
    from tts_erp_v2.analytics.forecast_audit.freshness import source_status
    from tts_erp_v2.analytics.forecast_audit.operating import latest_batch
    from tts_erp_v2.sync_worker.forecast_schedule import JOB, due

    monkeypatch.setenv("TTS_ERP_FORECAST_MODEL_PATH", "TEST_model")
    monkeypatch.setenv("TTS_ERP_FORECAST_MODEL_SHA256", "1" * 64)
    monkeypatch.setenv("TTS_ERP_FORECAST_INTRADAY_ENABLED", "1")
    shop, publish, order = setup
    order("before", order_time=CUT - HOUR)
    prior = publish(intraday=True, now=CUT - HOUR / 4)
    order("after", order_time=CUT + timedelta(minutes=1))
    assert not due(db_session, CUT + timedelta(minutes=4))
    assert str(db_session.scalar(latest_batch(CUT))) == prior["run_id"]
    assert (
        source_status(db_session, shop.id, CUT, None, None)["basis"]
        == "previous_intraday"
    )
    assert db_session.scalar(latest_batch(CUT + 24 * HOUR)) is None
    # A previous tick finishing after midnight cannot suppress the new slot.
    _add(
        db_session,
        SyncJob(
            job_name=JOB,
            started_at=CUT - HOUR / 4,
            finished_at=CUT + timedelta(minutes=6),
            status="succeeded",
            extra={"forecast_enabled": True},
        ),
    )
    start = CUT + timedelta(minutes=5)
    assert due(db_session, start)
    assert "missing completed hours" not in caplog.text
    close = publish(now=start)
    assert str(db_session.scalar(latest_batch(start))) == close["run_id"]
    assert source_status(db_session, shop.id, start, None, None)["basis"] == "daily"
    _add(
        db_session,
        SyncJob(
            job_name=JOB,
            started_at=start,
            finished_at=start + timedelta(minutes=1),
            status="succeeded",
            extra={"forecast_enabled": True},
        ),
    )
    retry = start + timedelta(minutes=5)
    assert due(db_session, retry)
    new = publish(intraday=True, now=retry)
    assert new["order_count"] == 2
    assert not due(db_session, retry + timedelta(minutes=5))
    assert str(db_session.scalar(latest_batch(retry))) == new["run_id"]
    assert due(db_session, CUT + HOUR)
    assert due(db_session, CUT + 2 * HOUR)
    assert "missing completed hours" in caplog.text
    assert "2099-10-10T01+07:00" in caplog.text
    assert not publish(intraday=True, now=retry + timedelta(minutes=20))["inserted"]


def test_queued_forecast_actual_vietnam_dates_and_cutoffs(
    db_session, setup, monkeypatch, tmp_path
):
    from sqlalchemy.orm import sessionmaker

    from tts_erp_v2.jobs import profit_forecast, runner
    from tts_erp_v2.sync_worker import forecast_schedule, queue, scheduler

    class Clock(datetime):
        at = CUT + timedelta(minutes=5)

        @classmethod
        def now(cls, tz):
            return cls.at.astimezone(tz)

    shop, _, order = setup
    order("before", order_time=CUT - HOUR)
    order("after", order_time=CUT + timedelta(minutes=1))
    path = tmp_path / "queued.json"
    path.write_text(json.dumps(_model(shop.id)), encoding="utf8")
    monkeypatch.setenv("TTS_ERP_FORECAST_MODEL_PATH", str(path))
    monkeypatch.setenv(
        "TTS_ERP_FORECAST_MODEL_SHA256", sha256(path.read_bytes()).hexdigest()
    )
    monkeypatch.setenv("TTS_ERP_FORECAST_INTRADAY_ENABLED", "1")
    monkeypatch.setenv("TTS_ERP_FORECAST_V16_ENABLED", "0")
    for mod in (scheduler, profit_forecast, runner):
        monkeypatch.setattr(mod, "datetime", Clock)
    db_session.commit()
    factory = sessionmaker(
        bind=db_session.connection(), join_transaction_mode="create_savepoint"
    )
    monkeypatch.setattr(
        queue.subprocess,
        "run",
        lambda cmd, check: queue.execute(factory, int(cmd[-1]), cmd[-2]),
    )
    monkeypatch.setattr(
        scheduler, "_run_scheduled_job_child", lambda *a: pytest.fail("queue bypassed")
    )
    name = forecast_schedule.JOB

    def fire():
        scheduler._make_executor(queue.JOBS[name], factory)()
        queue.dispatch(factory, name)

    fire()
    Clock.at += timedelta(minutes=5)
    fire()
    Clock.at = CUT + HOUR + timedelta(minutes=2)
    fire()
    with factory() as s:
        audits = s.scalars(
            select(SyncJob).where(SyncJob.job_name == name).order_by(SyncJob.id)
        ).all()
        assert len(audits) == 2
        assert len({a.extra["queue_run_id"] for a in audits}) == 2
        assert audits[0].extra["run_id"] == audits[1].extra["run_id"]
        ids = [
            audits[0].extra["run_id"],
            *(a.extra["intraday"]["run_id"] for a in audits),
        ]
        assert len(set(ids)) == 3
        for index, key in enumerate(ids):
            run = s.get(ProfitForecastRun, UUID(key))
            assert run.model_version == "stage-eb-v15" and run.strategy == "age_half"
            assert run.valuation_basis == "as_of"
            assert run.as_of_date.isoformat() == (
                "2099-10-09" if index == 0 else "2099-10-10"
            )
            assert run.cutoff_at == [CUT, CUT + timedelta(minutes=5), Clock.at][index]
            assert (
                "production_daily" if index == 0 else "production_intraday"
            ) in run.manifest["data_flags"]
