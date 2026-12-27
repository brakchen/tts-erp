"""财务中心读模型、父级范围、并行快照与利润读取路径（由 test_finance_job.py 无损拆分而来）。"""


from __future__ import annotations

import pytest

from tests.jobs_tiktok._finance_fixtures import (
    _make_account,
    _make_sales_order,
    _statement_payload,
    _transaction_202501,
    _transaction_page,
    _transaction_payload,
)
from tts_erp_v2.jobs.tiktok import finance as finance_job


def test_parallel_snapshot_replay(db_session):
    from datetime import UTC, datetime

    from tts_erp_v2.analytics.finance.acceptance import audit
    from tts_erp_v2.analytics.finance.queries import Scope, query
    from tts_erp_v2.jobs.tiktok import finance_snapshots as writer

    shop = _make_account(db_session).id
    scope = Scope((shop,))
    header = {**_statement_payload("TEST_NEXT"), "payment_status": "PROCESSING"}
    item = {"order_create_time": 1700000000, "id":"TEST_TX", "type":"ORDER", "order_id":"TEST_ORDER", "settlement_amount":"0"}
    def publish():
        writer.statement(db_session, shop, header, [item], datetime.now(UTC))
    publish()
    publish()
    assert query(db_session,"statements",scope).one().revision == 1
    assert query(db_session,"orders",scope).one().processing_net == 0
    header.update(payment_status="PAID", payment_id="TEST_PAYOUT")
    item["settlement_amount"]="-11"
    publish()
    assert query(db_session,"statements",scope).one().link_state == "WAITING"
    assert query(db_session,"orders",scope).one().paid_net == -11
    from sqlalchemy import text
    assert not db_session.scalar(text("""
        SELECT count(*) FROM integration.raw_records WHERE external_id IN ('TEST_NEXT','TEST_TX')
        AND endpoint LIKE '/finance/%'"""))
    dated = Scope((shop,), start=datetime(2023, 1, 1, tzinfo=UTC))
    assert query(db_session, "orders", dated).one().paid_net == -11
    assert not writer.capture(db_session, shop, "TEST_NEXT", writer.statement, header, [], datetime.now(UTC))
    assert query(db_session,"statements",scope).one().revision == 2
    assert audit(db_session,(shop,))["counts"]["components"] == 1


def test_finance_center_read_models(db_session):
    from datetime import UTC, date, datetime

    from sqlalchemy import text

    from tts_erp_v2.analytics.finance.center import Reader
    from tts_erp_v2.api.v2 import finance_models as m
    from tts_erp_v2.jobs.tiktok import finance_snapshots as writer

    shop = _make_account(db_session).id
    for index, net in enumerate(("190", "110")):
        header = _statement_payload(
            f"TEST_B{index}", payment_id="TEST_PAY", statement_time=1700001000 - index * 86400
        )
        header.update(payment_status="PAID", settlement_amount=net)
        item = {"order_create_time": 1700000000, "id": f"TEST_TX{index}", "type": "ORDER",
                "order_id": "TEST_ORDER", "settlement_amount": net}
        writer.statement(db_session, shop, header, [item], datetime.now(UTC))
    raw_id = db_session.scalar(text(
        "SELECT raw_record_id FROM finance_next.settlement_statements WHERE shop_pk=:pk LIMIT 1"
    ), {"pk": shop})
    money = {"value": "280", "currency": "USD"}
    writer.payout(db_session, shop, {"id": "TEST_PAY", "amount": money, "status": "PAID",
                  "settlement_amount": money, "paid_time": 1700001100}, raw_id, datetime.now(UTC))
    q = {"start": date(2023, 11, 15), "end": date(2023, 11, 15), "resource": "overview",
         "lo": datetime(2023, 11, 14, 17, tzinfo=UTC), "hi": datetime(2023, 11, 15, 17, tzinfo=UTC),
         "currency": "USD", "as_of": db_session.scalar(text("SELECT clock_timestamp()"))}
    # Domain arrays must decode as text[] through the application driver.
    codes = db_session.execute(text(
        "SELECT array_agg(distinct cast(settlement_currency as text)) FROM finance_next.payouts WHERE shop_pk=:pk"
    ), {"pk": shop}).scalar_one()
    assert codes == ["USD"]
    shops = {shop: m.Shop(shopPk=str(shop), label="TEST_store")}
    reader = Reader(db_session, shops, q, 1)
    meta, _ = reader.metadata()
    meta["coverage"] = "OBSERVED"
    result = m.Overview(meta=meta, **reader.overview())
    assert result.totals.billedAmount == "190.0000"
    assert result.totals.signedDelta == "20.0000"
    for kind, model in (("payouts", m.PayoutList), ("statements", m.StatementList),
                        ("transactions", m.TransactionList), ("components", m.ComponentList),
                        ("orders", m.OrderList)):
        assert model(meta=meta, **reader.listing(kind)).total == 1
    q.update(payout_id="TEST_PAY", statement_id="TEST_B0", transaction_id="TEST_TX0",
             order_id="TEST_ORDER", q="TEST_ORDER")
    for kind, model in (("payout", m.PayoutDetail), ("statement", m.StatementDetail),
                        ("transaction", m.TransactionDetail), ("order", m.OrderDetail)):
        model(meta=meta, **reader.detail(kind))
    assert m.HitList(meta=meta, **reader.lookup()).total == 1

    # A wider interval with an additional empty shop keeps one grouped query.
    from datetime import timedelta
    from unittest.mock import patch

    from fastapi import HTTPException

    wide = {**q, "start": q["start"] - timedelta(days=92), "lo": q["lo"] - timedelta(days=92)}
    stores = {**shops, 9223372036854775807: m.Shop(shopPk="9223372036854775807", label="TEST_empty")}
    aggregate = Reader(db_session, stores, wide, 1)
    with patch.object(aggregate, "rows", wraps=aggregate.rows) as execute:
        overview = aggregate.overview()
        assert execute.call_count == 1
    assert len(overview["days"]) == 93
    assert len(overview["byShop"]) == 2
    assert overview["totals"]["signedDelta"] == "20.0000"
    assert overview["totals"]["billedAmount"] == "300.0000"
    all_dates = Reader(db_session, shops, {
        "resource": "overview", "as_of": q["as_of"], "currency": "USD", "all_time": True,
    }, 1)
    history = all_dates.overview()
    assert history["totals"] == overview["totals"]
    assert len(history["days"]) == 2
    assert all_dates.metadata()[0]["bills"] == 2
    assert all_dates.listing("statements")["total"] == 2
    detail_params = {"as_of": q["as_of"], "resource": "payout", "payout_id": "TEST_PAY", "limit": 1}
    first = Reader(db_session, shops, detail_params, 1).detail("payout")
    assert first["total"] == 2
    assert first["item"]["billNet"] == "300.0000"
    more = {**detail_params, "cursor": first["nextCursor"]}
    last = Reader(db_session, shops, more, 1).detail("payout")
    assert last["nextCursor"] is None
    assert first["items"][0]["statementId"] != last["items"][0]["statementId"]
    assert last["item"] == first["item"]
    with pytest.raises(HTTPException) as stale:
        Reader(db_session, shops, more, 2)
    assert stale.value.status_code == 409


def test_finance_center_parent_scopes(db_session):
    from datetime import UTC, datetime

    from fastapi import HTTPException
    from sqlalchemy import text

    from tts_erp_v2.analytics.finance.center import Reader
    from tts_erp_v2.api.v2.finance_models import Shop
    from tts_erp_v2.jobs.tiktok import finance_snapshots as writer

    shop = _make_account(db_session).id
    stores = {shop: Shop(shopPk=str(shop), label="TEST_store")}
    now = datetime.now(UTC)
    for index, (payout_id, net) in enumerate(
        (("TEST_PAY_A", "100"), ("TEST_PAY_A", "200"), ("TEST_PAY_B", "300"))
    ):
        header = _statement_payload(f"TEST_SCOPE_B{index}", payment_id=payout_id)
        header.update(payment_status="PAID", settlement_amount=net)
        item = {
            "order_create_time": 1700000000 + index,
            "id": f"TEST_SCOPE_TX{index}",
            "type": "ORDER",
            "order_id": f"TEST_SCOPE_ORDER{index}",
            "settlement_amount": net,
            "fee_amount": f"-{index + 1}",
        }
        writer.statement(db_session, shop, header, [item], now)
    raw_ids = list(
        db_session.scalars(
            text(
                "SELECT raw_record_id FROM finance_next.settlement_statements "
                "WHERE shop_pk=:pk ORDER BY external_statement_id"
            ),
            {"pk": shop},
        )
    )
    for payout_id, amount, raw_id in zip(
        ("TEST_PAY_A", "TEST_PAY_B"), ("300", "300"), raw_ids[:2], strict=True
    ):
        money = {"value": amount, "currency": "USD"}
        writer.payout(
            db_session,
            shop,
            {
                "id": payout_id,
                "amount": money,
                "status": "PAID",
                "settlement_amount": money,
                "paid_time": 1700001100,
            },
            raw_id,
            now,
        )
    as_of = db_session.scalar(text("SELECT clock_timestamp()"))

    def listing(resource: str, **parent):
        return Reader(
            db_session,
            stores,
            {
                "resource": resource,
                "as_of": as_of,
                "currency": "USD",
                "all_time": True,
                **parent,
            },
            1,
        )

    payout = listing("statements", payout_id="TEST_PAY_A")
    assert payout.metadata()[0]["bills"] == 2
    assert payout.listing("statements")["total"] == 2
    assert listing("transactions", payout_id="TEST_PAY_A").listing("transactions")["total"] == 2
    assert listing("orders", payout_id="TEST_PAY_A").listing("orders")["total"] == 2
    components = listing("components", payout_id="TEST_PAY_A").listing("components")
    settlement = next(row for row in components["totals"] if row["code"] == "SETTLEMENT")
    assert settlement["paid"] == "300.0000"

    statement = listing("transactions", statement_id="TEST_SCOPE_B1")
    assert statement.metadata()[0]["bills"] == 1
    assert statement.listing("transactions")["total"] == 1
    assert listing("orders", statement_id="TEST_SCOPE_B1").listing("orders")["total"] == 1
    components = listing("components", statement_id="TEST_SCOPE_B1").listing("components")
    settlement = next(row for row in components["totals"] if row["code"] == "SETTLEMENT")
    assert settlement["paid"] == "200.0000"

    assert listing("statements", payout_id="TEST_PAY_A", status="PAID").listing(
        "statements"
    )["total"] == 2
    assert listing("statements", payout_id="TEST_PAY_A", status="PROCESSING").listing(
        "statements"
    )["total"] == 0
    assert listing(
        "transactions",
        payout_id="TEST_PAY_A",
        component_code="SETTLEMENT",
        nonzero=True,
    ).listing("transactions")["total"] == 2

    first = Reader(
        db_session,
        stores,
        {
            "resource": "statements",
            "as_of": as_of,
            "currency": "USD",
            "all_time": True,
            "payout_id": "TEST_PAY_A",
            "limit": 1,
        },
        1,
    )
    cursor = first.listing("statements")["nextCursor"]
    assert cursor
    paged = Reader(
        db_session,
        stores,
        {**first.q, "cursor": cursor},
        1,
    )
    assert paged.listing("statements")["total"] == 2
    with pytest.raises(HTTPException) as stale:
        Reader(
            db_session,
            stores,
            {**first.q, "payout_id": "TEST_PAY_B", "cursor": cursor},
            1,
        )
    assert stale.value.status_code == 409


def test_transactions_require_transaction_list() -> None:
    from tts_erp_v2.jobs.tiktok.finance._v202501 import fetch_transactions

    first = _transaction_page("TEST_BILL", _transaction_202501("TEST_TX", amount="60"))
    first["data"].update(total_count=2, next_page_token="more")
    second = _transaction_page("TEST_BILL")
    second["data"].update(total_count=2)
    del second["data"]["transactions"]
    pages = iter([first, second])
    with pytest.raises(finance_job.InvalidTransactionPage, match="data.transactions"):
        fetch_transactions(
            lambda *a, **kw: next(pages),
            statement=_statement_payload("TEST_BILL"),
            page_size=1,
        )
    assert not list(pages)


def test_bad_recheck_does_not_block_next(db_session) -> None:
    shop = _make_account(db_session).id
    headers = [_statement_payload(f"TEST_SCAN_{i}") for i in range(2)]
    ids = [finance_job._save_statement_header(
        db_session, finance_job._parse_statement(h, None), h
    ) for h in headers]
    db_session.commit()
    pages = iter([
        {"code": 0, "data": {}},
        _transaction_page("TEST_SCAN_1", _transaction_202501("TEST_SECOND")),
    ])
    result = finance_job._apply_statements(
        db_session, proxy_call=lambda *a, **kw: next(pages), account_id=shop, page_size=100,
        statements=zip(headers, ids, strict=True), watermark_ms=None,
    )
    assert (result.rows_failed, result.rows_inserted) == (1, 1)


def test_next_profit_readers(db_session, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import text

    from tts_erp_v2.analytics.finance import source
    from tts_erp_v2.analytics.forecast_audit import receipt, settlement
    from tts_erp_v2.jobs.tiktok import finance_snapshots as writer

    monkeypatch.setattr(settlement, "FINANCE_NEXT_READ", True)
    monkeypatch.setattr(receipt, "FINANCE_NEXT_READ", True)
    shop = _make_account(db_session)
    order = _make_sales_order(db_session, shop, "TEST_READ_ORDER")
    header = {**_statement_payload("TEST_READ"), "currency": "VND", "payment_status": "PROCESSING"}
    row = {"id": "TEST_READ_TX", "type": "ORDER", "order_id": order.order_id,
           "settlement_amount": "100", "fee_amount": "-20", "currency": "VND"}
    now = datetime.now(UTC)
    query = text(f"SELECT id FROM {source._NEXT_TX} st WHERE order_pk=:pk")
    writer.statement(db_session, shop.id, header, [row], now)
    assert db_session.scalar(query, {"pk": order.id}) is None
    header["payment_status"] = "PAID"
    writer.statement(db_session, shop.id, header, [row], now)
    assert db_session.scalar(query, {"pk": order.id})
    cutoff = now + timedelta(days=1)
    assert not settlement.load_ledger(db_session, [order.id], now - timedelta(days=1))
    bill = settlement.load_ledger(db_session, [order.id], cutoff)[order.id]
    assert bill.paid and bill.net_vnd == 100
    assert db_session.execute(source.evidence(bill.transaction_pks)).one()[1] == order.id
    assert next(iter(receipt._payments(db_session, (order.id,), cutoff)))[2] == 100
    original = next(receipt._payments(db_session, (order.id,), cutoff))[1]
    charge = {**row, "id": "TEST_ADJUST", "settlement_amount": "-110"}
    writer.statement(db_session, shop.id, header, [row, charge], now)
    revised = settlement.load_ledger(db_session, [order.id], cutoff)[order.id]
    assert revised.net_vnd == -10
    monkeypatch.setattr(source, "FINANCE_NEXT_READ", True)
    assert source.added_charge(db_session, bill.transaction_pks, revised.transaction_pks)
    assert next(receipt._payments(db_session, (order.id,), cutoff))[1] == original


@pytest.mark.parametrize("promote", [False, True])
def test_finance_split_shipping_statements(db_session, promote):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import text

    from tts_erp_v2.analytics.finance.center import Reader
    from tts_erp_v2.api.v2.finance_models import Shop
    from tts_erp_v2.jobs.tiktok import finance_snapshots as writer

    shop = _make_account(db_session).id
    stores = {shop: Shop(shopPk=str(shop), label="TEST_shop")}
    now = datetime.now(UTC)
    bill = _statement_payload("TEST_DETAIL")
    bill.update(
        revenue_amount="120", net_sales_amount="120", settlement_amount="100",
        adjustment_amount="0", fee_amount="-20", shipping_cost_amount="0",
        payment_status="PROCESSING" if promote else "PAID",
    )
    if not promote:
        bill["payment_id"] = "TEST_PAY"
    tx = {"id": "TEST_TX", "type": "ORDER", "order_id": "TEST_ORDER",
          "order_create_time": 1700000000, "settlement_amount": "100"}
    writer.statement(db_session, shop, bill, [tx], now - timedelta(minutes=1))
    raw_id = db_session.scalar(text(
        "SELECT raw_record_id FROM finance_next.settlement_statements WHERE shop_pk=:pk"
    ), {"pk": shop})
    money = {"value": "100", "currency": "USD"}
    writer.payout(db_session, shop, {"id": "TEST_PAY", "amount": money, "status": "PAID",
                  "settlement_amount": money, "paid_time": 1700001100}, raw_id, now)

    def reader(**params):
        return Reader(db_session, stores, {
            "resource": "overview", "currency": "USD", "all_time": True,
            "as_of": db_session.scalar(text("SELECT clock_timestamp()")), **params,
        }, 1)

    before = reader()
    split = dict(bill, id="TEST_SPLIT", payment_id="TEST_PAY", payment_status="PAID",
                 fee_amount="-15", shipping_cost_amount="-5")
    writer.statement(db_session, shop, split, [], now)
    assert before.listing("statements")["items"][0]["aliasId"] is None
    current = reader()
    assert current.metadata()[0]["bills"] == 1
    assert current.overview()["totals"]["billedAmount"] == "100.0000"
    assert reader(payout_id="TEST_PAY").detail("payout")["total"] == 1
    assert reader(payout_id="TEST_PAY").detail("payout")["item"]["check"] == "MATCH"
    assert current.listing("orders")["items"][0]["paidNet"] == "100.0000"
    for key in ("TEST_DETAIL", "TEST_SPLIT"):
        selected = reader(q=key, statement_id=key)
        assert selected.lookup()["total"] == 1
        for kind in ("statements", "payouts", "transactions"):
            assert selected.listing(kind)["total"] == 1
        detail = selected.detail("statement")
        assert detail["item"]["aliasId"] == "TEST_SPLIT"
        assert detail["item"]["statementId"] == "TEST_DETAIL"
        assert detail["total"] == 1
        assert detail["items"][0]["status"] == "PAID"

    if not promote:
        # Distinct bills are possible even with the same shipping signature.
        double = dict(money, value="200")
        writer.payout(db_session, shop, {"id": "TEST_PAY", "amount": double, "status": "PAID",
                      "settlement_amount": double, "paid_time": 1700001100}, raw_id, now)
        assert reader().listing("statements")["total"] == 2
        assert reader(payout_id="TEST_PAY").detail("payout")["item"]["check"] == "MATCH"
        return

    # A detail with the wrong transaction sum must not block the valid pair.
    writer.statement(db_session, shop, dict(bill, id="TEST_BAD"),
                     [dict(tx, id="TEST_BAD_TX", settlement_amount="90")], now - timedelta(minutes=1))
    assert reader().listing("statements")["total"] == 2
    # A different breakdown with the same date and net is not a format change.
    writer.statement(db_session, shop, dict(split, id="TEST_OTHER", fee_amount="-14", payment_id="TEST_OTHER_PAY"), [], now)
    assert reader().listing("statements")["total"] == 3
    # An unobserved payout is not evidence for a payment status promotion.
    writer.statement(db_session, shop, dict(split, id="TEST_UNKNOWN", payment_id="TEST_MISSING"), [], now)
    assert reader().listing("statements")["total"] == 4
    assert reader(statement_id="TEST_DETAIL").detail("statement")["item"]["status"] == "PAID"
    # A second upstream id for the same settlement is merged on write.
    writer.statement(db_session, shop, dict(split, id="TEST_AMBIGUOUS"), [], now)
    assert reader().listing("statements")["total"] == 4


@pytest.mark.parametrize("status", ["PAID", "PROCESSING"])
def test_finance_shipping_pair_without_reference(db_session, status):
    from datetime import UTC, datetime

    from sqlalchemy import text

    from tts_erp_v2.analytics.finance.queries import Scope, query
    from tts_erp_v2.jobs.tiktok import finance_snapshots as writer

    shop = _make_account(db_session).id
    now = datetime.now(UTC)
    bill = dict(_statement_payload("TEST_ORIGINAL"), payment_status=status,
                revenue_amount="0", net_sales_amount="0", adjustment_amount="0",
                settlement_amount="-5", fee_amount="-5", shipping_cost_amount="0")
    tx = dict(_transaction_payload("TEST_TX"), settlement_amount="-5", type="ORDER")
    writer.statement(db_session, shop, bill, [tx], now)
    split = dict(bill, id="TEST_SHIPPING", fee_amount="0", shipping_cost_amount="-5")
    writer.statement(db_session, shop, split, [], now)
    scope = Scope((shop,), db_session.scalar(text("SELECT clock_timestamp()")))
    row = query(db_session, "statements", scope).one()
    assert row["external_statement_id"] == "TEST_ORIGINAL"
    assert row["alias_id"] == "TEST_SHIPPING"
    assert row["payment_status"] == status
    assert row["link_state"] == "NO_REFERENCE"
