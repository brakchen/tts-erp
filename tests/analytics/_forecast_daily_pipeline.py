"""日内冻结、双路径对账与退款口径用例。"""


from __future__ import annotations


from decimal import Decimal
from uuid import UUID

import pytest
from sqlalchemy import select

from tests.analytics.test_forecast_settlement import _tx
from tts_erp_v2.analytics.forecast_audit.daily import run_daily
from tts_erp_v2.analytics.forecast_audit.review import review_run
from tts_erp_v2.analytics.forecast_audit.settlement import sync_outcomes
from tts_erp_v2.db.models.after_sales import Case
from tts_erp_v2.db.models.commerce import (
    ChannelProduct,
    SalesOrder,
    SalesOrderLine,
)
from tts_erp_v2.db.models.integration import RawRecord, SyncJob
from tts_erp_v2.db.models.profit_forecast import ProfitForecastRun


from tests.analytics._forecast_daily_support import CUT, HOUR, _add, _model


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
