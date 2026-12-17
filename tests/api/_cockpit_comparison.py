"""驾驶舱模型对比（comparison）接口测试 — 由 test_bi_cockpit.py 无损拆分而来。"""


from __future__ import annotations


from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability import (
    consistent_read_snapshot,
)


from tests.api._cockpit_shared import (
    SELLER,
    SPU_ID,
    USD_CNY,
    VND_PER_CNY,
    _seed_order,
    _seed_spu,
    money,
)


def test_comparison_prices_variants_by_parent_and_defaults_missing_price(db_engine, seeded):
    from sqlalchemy import event

    from tts_erp_v2.analytics.shop_comparison import read_matrix

    observed = []

    def capture(_conn, _cur, statement, *_args):
        observed.append(statement)

    pk = seeded["shop_pk"]
    params = {"spu": seeded["spu_pk"]}
    shops = [{"shop_pk": pk, "shop_id": SELLER, "shop_alias": "3店-TEST", "account_name": "TEST"}]
    timestamp = datetime(2026, 9, 2, 8, tzinfo=UTC)
    with Session(db_engine) as sess:
        event.listen(sess.connection(), "before_cursor_execute", capture)
        sku = sess.execute(text("INSERT INTO commerce.products_sku (spu_pk, sku_id) "
                                "VALUES (:spu,'TEST_SKU') RETURNING id"), params).scalar_one()
        sess.execute(text("UPDATE commerce.sales_order_lines SET sku_pk=:sku WHERE spu_pk=:spu"),
                     {**params, "sku": sku})
        blue = sess.execute(text("INSERT INTO commerce.products_sku (spu_pk, sku_id) "
                                 "VALUES (:spu, 'TEST_BLUE') RETURNING id"), params).scalar_one()
        sess.execute(text("INSERT INTO commerce.sales_order_lines "
                          "(order_pk, external_line_id, sku_pk, spu_pk, quantity, unit_price, currency) "
                          "SELECT id, 'TEST_BLUE_LINE', :sku, :spu, 1, 500000, 'VND' "
                          "FROM commerce.sales_orders WHERE shop_pk=:shop "
                          "AND order_id='TEST_COCKPIT_ORDER_CURRENT'"), {**params, "sku": blue, "shop": pk})
        sess.execute(text("INSERT INTO procurement.manual_product_costs (spu_pk, unit_cost, currency) "
                          "VALUES (:spu, 25, 'CNY')"), params)
        result = read_matrix(sess, shops, "yesterday", timestamp)["rows"]
        assert [r["shopPk"] for r in result] == [None, pk]
        assert Decimal(result[0]["current"]["procurement"]) == Decimal(75)
        assert result[1]["current"]["orders"] == "1"
        assert Decimal(result[1]["days"][0]["values"]["profit"]) == Decimal(result[1]["current"]["profit"])
        sess.execute(text("UPDATE procurement.manual_product_costs SET valid_to=now() WHERE spu_pk=:spu"), params)
        missing = read_matrix(sess, shops, "yesterday", timestamp)["rows"][0]
        assert missing["current"]["orders"] == "1"
        assert Decimal(missing["current"]["procurement"]) == 120
        assert missing["missingPrices"] == missing["defaultPriceLines"] == 2
        assert money(
            Decimal(result[0]["current"]["profit"]) - Decimal(missing["current"]["profit"])
        ) == money(Decimal(45))
        assert not any("miaoshou.purchase_prices" in sql for sql in observed)


@pytest.mark.parametrize("has_sample", [True, False])
def test_comparison_missing_model_never_falls_back_to_mature_samples(
    db_engine, seeded, monkeypatch, has_sample
):
    from tests.api.test_spu_roi_api import _seed_case
    from tts_erp_v2.analytics import shop_comparison
    from tts_erp_v2.analytics.spu_profitability import _query_reader

    batches = []
    original = _query_reader.read_batch

    def capture(session, queries):
        if "projection" in queries and "report_day" in str(queries["projection"].statement):
            batches.append(len(queries))
        return original(session, queries)

    monkeypatch.setattr(_query_reader, "read_batch", capture)
    shop_pk, spu_pk = seeded["shop_pk"], seeded["spu_pk"]
    shops = [{"shop_pk": shop_pk, "shop_id": SELLER, "shop_alias": "3店-TEST", "account_name": "TEST"}]
    now = datetime(2026, 9, 2, 8, tzinfo=UTC)
    with Session(db_engine) as session:
        session.execute(text("UPDATE commerce.sales_orders SET status='IN_TRANSIT' WHERE shop_pk=:pk"), {"pk": shop_pk})
        for index in range(30):
            _seed_spu(session, shop_pk, spu_id=f"TEST_COCKPIT_NO_ACTIVITY_{index}")
        if has_sample:
            # A sample-only SPU and a multi-SPU order must not double-count
            # the two mature delivered orders (one kept, one full loss).
            other_spu = _seed_spu(session, shop_pk, spu_id="TEST_COCKPIT_SAMPLE_ONLY")
            for key in ("KEPT", "LOSS"):
                order_id = f"TEST_COCKPIT_SAMPLE_{key}"
                _seed_order(session, shop_pk=shop_pk, spu_pk=spu_pk, order_id=order_id,
                            at=datetime(2026, 8, 10, 8, tzinfo=UTC), qty="1", unit_price="100000")
                order_pk, line_pk = session.execute(text(
                    "SELECT o.id, l.id FROM commerce.sales_orders o JOIN commerce.sales_order_lines l "
                    "ON l.order_pk=o.id WHERE o.shop_pk=:pk AND o.order_id=:oid"
                ), {"pk": shop_pk, "oid": order_id}).one()
                if key == "KEPT":
                    session.execute(text(
                        "INSERT INTO commerce.sales_order_lines "
                        "(order_pk, external_line_id, spu_pk, quantity, unit_price, currency) "
                        "VALUES (:order, 'TEST_COCKPIT_SAMPLE_EXTRA', :spu, 1, 100000, 'VND')"
                    ), {"order": order_pk, "spu": other_spu})
                else:
                    _seed_case(session, shop_pk=shop_pk, order_pk=order_pk,
                               ext_case="TEST_COCKPIT_SAMPLE_REFUND", case_type="RETURN_AND_REFUND",
                               status="RETURN_OR_REFUND_REQUEST_COMPLETE",
                               lines=[(line_pk, "TEST_COCKPIT_SAMPLE_REFUND_LINE", "1", "100000")])
        rows = shop_comparison.read_matrix(session, shops, "week", now)["rows"]
        assert not batches
        for row in rows:  # The all-shop row must retain the daily forecasts.
            assert row["current"]["forecast"] is None
            points = {point["date"]: point["values"] for point in row["days"]}
            for day, revenue_vnd, cost, ads in (
                ("2026-08-31", Decimal(173000), Decimal(40), 5),
                ("2026-09-01", Decimal(692000), Decimal(80), 10),
            ):
                point = points[day]
                assert money(Decimal(point["profit"])) == money(revenue_vnd / VND_PER_CNY - cost - ads * USD_CNY)
                assert point["forecast"] is None
            assert max(points) == "2026-09-02"
        shop_comparison.read_matrix(session, shops, "month", now)
        for row in shop_comparison.read_matrix(session, shops, "all", now)["rows"]:
            assert "previous" not in row and "previousDays" not in row
            all_points = {point["date"]: point["values"] for point in row["days"]}
            for day in ("2026-08-31", "2026-09-01"):
                assert all_points[day]["forecast"] == points[day]["forecast"]
        assert not batches
        # A large inactive catalog must not multiply per-day formula work.
        from tts_erp_v2.analytics.spu_profitability import (
            REPORTING_TIMEZONE,
            _formula_v10,
        )

        calculations = []
        original_calculate = _formula_v10.calculate

        def capture_calculate(inputs):
            calculations.append(1)
            return original_calculate(inputs)

        monkeypatch.setattr(_formula_v10, "calculate", capture_calculate)
        shop_comparison.read_shop_days(
            session, shops[0], start=date(2026, 8, 31), end=date(2026, 9, 1),
            zone=REPORTING_TIMEZONE, now=now, rates=(USD_CNY, VND_PER_CNY),
        )
        assert not calculations


@pytest.mark.parametrize("product_link", ["sku", "snapshot"])
def test_comparison_http_reconciles_ads_sales_costs_and_missing_data(
    api_client, readonly_key, db_engine, seeded, monkeypatch, product_link
):
    from tts_erp_v2.analytics import cockpit

    @contextmanager
    def snapshot_at_seed_date(session):
        with consistent_read_snapshot(session):
            yield datetime(2026, 9, 1, 9, tzinfo=UTC)

    monkeypatch.setattr(cockpit, "consistent_read_snapshot", snapshot_at_seed_date)
    with Session(db_engine) as session:
        shop_pk, spu_pk = seeded["shop_pk"], seeded["spu_pk"]
        session.execute(text("UPDATE commerce.shops SET shop_alias = '3店-TEST' WHERE id = :id"),
                        {"id": shop_pk})
        previous_spu = _seed_spu(session, shop_pk, spu_id="TEST_UNPRICED")
        sku_pk = session.execute(text("INSERT INTO commerce.products_sku (spu_pk, sku_id) "
                                      "VALUES (:spu, 'TEST_COCKPIT_SKU') RETURNING id"),
                                 {"spu": spu_pk}).scalar_one()
        session.execute(text("INSERT INTO procurement.manual_product_costs (spu_pk, unit_cost, currency) "
                             "VALUES (:spu, 25, 'CNY')"), {"spu": spu_pk})
        line_pk = session.execute(text("""
            UPDATE commerce.sales_order_lines l
            SET spu_pk = NULL, sku_pk = :sku, external_product_id_snapshot = :external_product
            FROM commerce.sales_orders o
            WHERE l.order_pk = o.id AND o.shop_pk = :shop AND o.order_id = 'TEST_COCKPIT_ORDER_CURRENT'
            RETURNING l.id
        """), {"shop": shop_pk, "sku": sku_pk if product_link == "sku" else None,
               "external_product": SPU_ID if product_link == "snapshot" else None}).scalar_one()
        session.execute(text("""
            UPDATE commerce.sales_order_lines l SET spu_pk = :spu
            FROM commerce.sales_orders o
            WHERE l.order_pk = o.id AND o.shop_pk = :shop AND o.order_id = 'TEST_COCKPIT_ORDER_PREVIOUS'
        """), {"shop": shop_pk, "spu": previous_spu})
        settled_vnd = Decimal(500000)
        session.execute(text("""
            WITH statement AS (
                INSERT INTO finance.settlement_statements (external_statement_id, statement_time, currency)
                VALUES ('TEST_COCKPIT_STATEMENT', '2026-09-01T08:30:00Z', 'VND') RETURNING id
            ), transaction AS (
                INSERT INTO finance.settlement_transactions
                    (settlement_statement_id, external_transaction_id, order_pk, transaction_time)
                SELECT statement.id, 'TEST_COCKPIT_TRANSACTION', l.order_pk, '2026-09-01T08:30:00Z'
                FROM statement CROSS JOIN commerce.sales_order_lines l WHERE l.id = :line
                RETURNING id
            )
            INSERT INTO finance.settlement_components (transaction_id, component_code, amount, currency)
            SELECT id, 'SETTLEMENT', :settled, 'VND' FROM transaction
        """), {"line": line_pk, "settled": settled_vnd})
        session.execute(text("""
            INSERT INTO plugin.ad_daily
                (seller_id, advertiser_id, campaign_id, product_id, endpoint, day,
                 mixed_real_cost, onsite_roi2_shopping_sku, onsite_roi2_shopping_value,
                 metrics_extra, created_at)
            SELECT seller_id, advertiser_id, candidate.campaign_id, product_id, endpoint, day,
                   candidate.spend, 1, candidate.gmv, '{}'::jsonb, now()
            FROM plugin.ad_daily
            CROSS JOIN (VALUES ('TEST_CAMPAIGN_2026-09-01', 12, 60), ('TEST_LIVE_ONLY', 3, 15))
                AS candidate(campaign_id, spend, gmv)
            WHERE seller_id = :seller AND day = DATE '2026-09-01'
            ON CONFLICT ON CONSTRAINT uq_ad_daily DO UPDATE SET
                mixed_real_cost = EXCLUDED.mixed_real_cost,
                onsite_roi2_shopping_value = EXCLUDED.onsite_roi2_shopping_value
        """), {"seller": SELLER})
        session.commit()

    def get_rows(period):
        result = api_client.get("/v2/bi/shop-comparison", params={"period": period},
                                headers={"X-API-Key": readonly_key})
        assert result.status_code == 200, result.text
        payload = result.json()
        assert payload["defaultPurchaseUnitCost"] == "40"
        return payload["rows"]

    net_revenue = settled_vnd / VND_PER_CNY
    spend = 15 * USD_CNY
    totals = {
        "gmv": Decimal(1000000) / VND_PER_CNY, "orders": 1, "ads": spend,
        "adRoi": 5, "breakeven": 75 * USD_CNY / (net_revenue - 50),
        "procurement": 50, "cost": 50 + spend,
        "profit": net_revenue - 50 - spend,
    }
    for row in get_rows("today"):
        for field, expected in totals.items():
            assert money(Decimal(row["current"][field])) == money(Decimal(expected)), field
        # A SETTLEMENT component alone doesn't prove the statement was PAID.
        assert row["current"]["forecast"] is None
        assert row["missingPrices"] == row["missingSales"] == 0
        assert row["defaultPriceLines"] == 0
        assert row["days"][0]["values"]["profit"] == row["current"]["profit"]

    for period, length in (("week", 7), ("month", 30)):
        row = get_rows(period)[0]
        assert row["current"]["orders"] == "2"
        assert Decimal(row["current"]["ads"]) == 20 * USD_CNY
        assert row["missingPrices"] == row["defaultPriceLines"] == 1
        assert Decimal(row["current"]["procurement"]) == 90
        assert Decimal(row["current"]["cost"]) == 90 + 20 * USD_CNY
        assert row["current"]["profit"] is not None
        assert row["current"]["forecast"] is None
        assert len(row["days"]) == length
        assert row["days"][-1]["date"] == "2026-09-01"
    row = get_rows("all")[0]
    assert row["current"]["orders"] == "2"
    assert Decimal(row["current"]["ads"]) == 20 * USD_CNY
    assert row["missingPrices"] == row["defaultPriceLines"] == 1
    assert Decimal(row["current"]["procurement"]) == 90
    assert Decimal(row["current"]["cost"]) == 90 + 20 * USD_CNY
    assert row["current"]["profit"] is not None
    assert row["current"]["forecast"] is None
    assert get_rows("yesterday")[0]["current"]["orders"] == "1"

    with Session(db_engine) as session:
        session.execute(text("UPDATE commerce.sales_order_lines SET unit_price = NULL WHERE id = :line"),
                        {"line": line_pk})
        session.commit()
    for row in get_rows("today"):
        assert row["current"]["orders"] == "1"
        assert Decimal(row["current"]["procurement"]) == 50
        assert row["missingSales"] == 1
        assert row["current"]["gmv"] is row["current"]["profit"] is None
        assert row["current"]["forecast"] is row["current"]["breakeven"] is None

    with Session(db_engine) as session:
        session.execute(text("UPDATE commerce.sales_order_lines SET quantity = NULL WHERE id = :line"),
                        {"line": line_pk})
        session.commit()
    for row in get_rows("today"):
        assert row["missingSales"] == row["missingPrices"] == 1
        assert row["defaultPriceLines"] == 0
        assert row["current"]["procurement"] is row["current"]["cost"] is None

    with Session(db_engine) as session:
        session.execute(text("""
            UPDATE commerce.sales_order_lines SET quantity = 2, unit_price = 500000,
                sku_pk = NULL, external_product_id_snapshot = NULL WHERE id = :line
        """), {"line": line_pk})
        session.commit()
    for row in get_rows("today"):
        assert row["unlinkedLines"] == row["defaultPriceLines"] == 1
        assert Decimal(row["current"]["procurement"]) == 80
        assert row["current"]["profit"] is row["current"]["forecast"] is None


def test_comparison_custom_range_uses_the_explicit_window(
    api_client, readonly_key, db_engine, seeded, monkeypatch
):
    """自选区间：各店用同一组绝对日期，不再计算上期。"""
    from tts_erp_v2.analytics import cockpit

    @contextmanager
    def snapshot_at_seed_date(session):
        with consistent_read_snapshot(session):
            yield datetime(2026, 9, 2, 9, tzinfo=UTC)

    monkeypatch.setattr(cockpit, "consistent_read_snapshot", snapshot_at_seed_date)
    with Session(db_engine) as session:
        session.execute(
            text("UPDATE commerce.shops SET shop_alias = '3店-TEST' WHERE id = :id"),
            {"id": seeded["shop_pk"]},
        )
        session.commit()

    headers = {"X-API-Key": readonly_key}
    response = api_client.get(
        "/v2/bi/shop-comparison",
        params={"start_date": "2026-09-01", "end_date": "2026-09-02"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["rangeLabel"] == "2026-09-01 至 2026-09-02 · 本期含今日截至当前"
    row = payload["rows"][0]
    assert [point["date"] for point in row["days"]] == ["2026-09-01", "2026-09-02"]
    # 种子数据：09-01 一单落在本期。
    assert row["current"]["orders"] == "1"

    # 纯历史窗口两端都是完整自然日，不带今日说明。
    past = api_client.get(
        "/v2/bi/shop-comparison",
        params={"start_date": "2026-08-31", "end_date": "2026-09-01"},
        headers=headers,
    )
    assert past.status_code == 200, past.text
    assert past.json()["rangeLabel"] == "2026-08-31 至 2026-09-01"

    for params in (
        {"start_date": "2026-09-01"},
        {"end_date": "2026-09-01"},
        {"start_date": "2026-09-02", "end_date": "2026-09-01"},
    ):
        invalid = api_client.get(
            "/v2/bi/shop-comparison", params=params, headers=headers
        )
        assert invalid.status_code == 422, invalid.text
