"""V16 receipt fitting uses only information visible at Vietnam close."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from tests.analytics.test_forecast_settlement import CUT, DAY, STATEMENTS, _add, _status
from tts_erp_v2.analytics.forecast_audit.receipt import Receipt, fit_receipts
from tts_erp_v2.db.models.commerce import ChannelAccount, ChannelProduct, SalesOrder
from tts_erp_v2.db.models.finance import SettlementStatement, SettlementTransaction
from tts_erp_v2.db.models.integration import RawRecord
from tts_erp_v2.db.models.reporting import ShopFeeRateEstimate

OLD = CUT - 5 * DAY
BOUNDARY = CUT - 3 * DAY  # Start of Vietnam D-2.


def _shop(session, name):
    return _add(session, ChannelAccount(platform="tiktok", shop_id=f"TEST_{name}")).id


def _product(session, shop, name):
    return _add(session, ChannelProduct(shop_pk=shop, spu_id=f"TEST_{name}"))


def _price(session, order, product, merchant=100, *, at=OLD, source=None, qty=None):
    line = {
        "product_id": product.spu_id,
        "currency": "VND",
        "original_price": str(merchant + 30),
        "seller_discount": "30",
        "platform_discount": "10",
        "sale_price": str(
            merchant - 11
        ),  # Prefer the reported sale over a reconstruction.
    }
    if qty is not None:
        line["quantity"] = qty
    session.add(
        RawRecord(
            endpoint="/order/202309/orders/search",
            external_id=order.order_id,
            captured_at=at,
            synced_at=at,
            payload={
                "id": order.order_id,
                "update_time": int((source or at).timestamp()),
                "line_items": [line],
            },
        )
    )


def _order(session, product, merchant=100, **kwargs):
    order = _add(
        session,
        SalesOrder(
            shop_pk=product.shop_pk,
            order_id=f"TEST_{uuid4().hex}",
            order_time=OLD - DAY,
            synced_at=OLD,
        ),
    )
    _price(session, order, product, merchant, **kwargs)
    return order


def _payment(
    session, order, net=70, *, paid_at=OLD, seen=OLD, state="PAID", fee="-5", refund=0
):
    key = f"TEST_{uuid4().hex}"
    header = _add(
        session,
        SettlementStatement(
            external_statement_id=key, statement_time=OLD, synced_at=OLD, currency="VND"
        ),
    )
    _status(session, header, paid_at, state)
    session.add(
        SettlementTransaction(
            settlement_statement_id=header.id,
            external_transaction_id=key,
            order_pk=order.id,
            synced_at=OLD,
        )
    )
    raw = RawRecord(
        endpoint=f"{STATEMENTS}/{key}/statement_transactions",
        external_id=key,
        captured_at=seen,
        synced_at=seen,
        payload={
            "order_id": order.order_id,
            "transaction_id": key,
            "currency": "VND",
            "settlement_amount": str(net),
            "customer_refund_amount": str(refund),
            "fee_amount": fee,
        },
    )
    session.add(raw)
    return header, raw


def test_amount_weighted_single_unit_fit_and_target_holdout(db_session):
    s = db_session
    shop = _shop(s, "RECEIPT")
    a, b, new = [_product(s, shop, name) for name in ("A", "B", "NEW")]
    target = _order(s, a)
    unseen = _order(s, new)
    bundle = _order(s, b, qty=2)
    ids = [target.id, unseen.id, bundle.id]
    _payment(s, target, 999, paid_at=CUT - DAY)  # Must not affect fit or freshness.
    for _ in range(10):
        _payment(s, _order(s, a), 70)
    for _ in range(19):
        _payment(s, _order(s, b, 200), 170)
    early = fit_receipts(s, [shop], CUT, ids).lookup(shop, target.id)
    assert early.shop_n == 29 and early.rate is None and not early.fresh

    split = _order(s, b, 200)
    _payment(s, split, 50)
    _payment(s, split, 120, paid_at=BOUNDARY)
    _payment(s, _order(s, a, qty=2), 80)
    _payment(s, _order(s, a, merchant=0), 80)
    fitted = fit_receipts(s, [shop], CUT, ids)
    row = fitted.lookup(shop, target.id)
    assert row.fresh and row.last_paid_at == BOUNDARY
    assert (row.shop_n, row.spu_n, row.spu_pk) == (30, 10, a.id)
    assert (row.merchant_vnd, row.sale_vnd) == (100, 89)
    assert row.shop_rate == Decimal("0.82")  # 4100 / 5000
    assert row.rate == Decimal("0.76")  # (10 × .70 + 10 × .82) / 20
    assert fitted.lookup(shop, unseen.id).rate == row.shop_rate
    assert fitted.lookup(shop, bundle.id).rate is None
    assert fitted.lookup(shop + 1, target.id) == Receipt()
    assert fitted.digest == fit_receipts(s, [shop], CUT, ids[::-1]).digest


def test_guard_uses_first_paid_and_tx_seen_and_all_bills_must_be_clean(db_session):
    s = db_session
    shop = _shop(s, "GUARD")
    product = _product(s, shop, "GUARD")
    target = _order(s, product)

    def lookup():
        return fit_receipts(s, [shop], CUT, [target.id]).lookup(shop, target.id)

    before = BOUNDARY - timedelta(microseconds=1)
    header, raw = _payment(s, _order(s, product), paid_at=before)
    _status(s, header, CUT - DAY, "PAID")
    s.add(
        RawRecord(
            endpoint=raw.endpoint,
            external_id=raw.external_id,
            captured_at=CUT - DAY,
            synced_at=CUT - DAY,
            payload=raw.payload,
        )
    )
    for kwargs in (
        {"fee": None},
        {"fee": "0"},
        {"net": -1},
        {"refund": -2},
        {"state": "PROCESSING"},
    ):
        _payment(s, _order(s, product), paid_at=CUT - DAY, **kwargs)
    old = lookup()
    assert old.shop_n == 1 and old.last_paid_at == before and not old.fresh

    mixed = _order(s, product)
    _payment(s, mixed, seen=BOUNDARY, fee={"value": "-3", "currency": "VND"})
    _payment(s, mixed, state="PROCESSING")
    current = lookup()
    assert current.fresh and current.last_paid_at == BOUNDARY
    assert current.shop_n == 1  # One valid transaction opens guard but not training.


def test_future_versions_never_replace_visible_terms_or_refresh_fees(db_session):
    s = db_session
    shop, other = _shop(s, "ONE"), _shop(s, "TWO")
    product = _product(s, shop, "SAME")
    second = _product(s, other, "SAME")
    target, another = _order(s, product), _order(s, second)
    header, raw = _payment(s, _order(s, product))

    def fee(store, days, rate, *, updated=OLD, version="fee-v2"):
        s.add(
            ShopFeeRateEstimate(
                shop_pk=store,
                calculated_on=CUT.date() - days * DAY,
                calculated_at=OLD,
                created_at=OLD,
                updated_at=updated,
                fee_rate=Decimal(rate),
                currency="VND",
                calculation_version=version,
                lookback_days=7,
                kept_order_count=1,
                kept_line_gmv=100,
                window_line_gmv=100,
                kept_share=1,
                total_fee=10,
            )
        )

    fee(shop, 7, "0.17")
    fee(shop, 2, "0.55", version="fee-v1")
    fee(other, 8, "0.20")
    _price(s, target, product, 120, at=OLD + DAY)
    _price(s, target, product, 800, at=OLD + 2 * DAY, source=OLD)

    def fit():
        return fit_receipts(s, [shop, other], CUT, [target.id, another.id])

    baseline = fit()
    # The frozen V15 target survives a later correction of its mutable header.
    target.order_time = CUT + DAY
    target.order_modify_time = CUT + DAY
    target.synced_at = CUT + DAY
    _price(s, target, product, 999, at=CUT)
    _price(s, target, product, 900, at=CUT - DAY, source=CUT)
    _status(s, header, CUT, "FAILED")
    s.add(
        RawRecord(
            endpoint=raw.endpoint,
            external_id=raw.external_id,
            captured_at=CUT - DAY,
            synced_at=CUT,
            payload={**raw.payload, "fee_amount": "0"},
        )
    )
    fee(shop, 0, "0.90", updated=CUT)
    current = fit()
    assert current.digest == baseline.digest
    row = current.lookup(shop, target.id)
    assert (row.merchant_vnd, row.sale_vnd, row.shop_n) == (120, 109, 1)
    assert row.fee_rate == Decimal("0.17")
    assert row.fee_on == CUT.date() - 7 * DAY
    missing = current.lookup(other, another.id)
    assert missing.spu_pk == second.id and missing.shop_n == 0
    assert missing.fee_rate is None and not missing.fresh

    # Never revive a former single-unit price if the latest version is a bundle.
    _price(s, target, product, 200, at=CUT - DAY, qty=2)
    revised = fit().lookup(shop, target.id)
    assert revised.merchant_vnd is None and revised.spu_pk is None
    assert revised.fee_rate == row.fee_rate
