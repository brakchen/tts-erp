"""Purchase-price invariants survive retirement of the derived reporting jobs."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from tts_erp_v2.db.models import (
    ChannelAccount,
    ChannelProduct,
    Credentials,
    ManualProductCost,
    MiaoshouPurchasePrice,
)
from tts_erp_v2.reporting.purchase_cost import load_effective_purchase_prices

pytestmark = [pytest.mark.domain_reporting, pytest.mark.layer_integration]
NOW = datetime(2026, 8, 29, tzinfo=UTC)


def _product(session):
    credential = Credentials(
        provider="tiktok", external_account_id="TEST_PRICE_OWNER", ciphertext=b"0" * 32
    )
    session.add(credential)
    session.flush()
    shop = ChannelAccount(
        platform="tiktok", shop_id="TEST_PRICE_OWNER", credential_id=credential.id
    )
    session.add(shop)
    session.flush()
    product = ChannelProduct(
        shop_pk=shop.id, spu_id="TEST_PRICE_SPU", status="ACTIVATE"
    )
    session.add(product)
    session.flush()
    return shop, product


def _verified(session, shop, product, price="27.25", suffix="0", **overrides):
    credential = Credentials(
        provider="miaoshou",
        external_account_id=f"TEST_PRICE_APP_{suffix}",
        ciphertext=b"0" * 32,
    )
    session.add(credential)
    session.flush()
    fields = {
        "credential_id": credential.id,
        "miaoshou_shop_id": f"TEST_PRICE_SHOP_{suffix}",
        "shop_pk": shop.id,
        "spu_id": product.spu_id,
        "unit_cost": Decimal(price),
        "currency": "CNY",
        "source_purchase_order_sn": f"TEST_PRICE_ORDER_{suffix}",
        "source_item_id": "TEST_PRICE_OFFER",
        "source_purchase_at": NOW,
        "resolution_status": "matched_shop",
        "evidence": {},
    }
    fields.update(overrides)
    session.add(MiaoshouPurchasePrice(**fields))
    session.flush()


def test_manual_price_wins_over_verified_history_and_preserves_currency(db_session):
    shop, product = _product(db_session)
    _verified(db_session, shop, product)
    manual = ManualProductCost(
        spu_pk=product.id,
        unit_cost=Decimal("5.50"),
        currency="USD",
        valid_from=NOW,
        valid_to=None,
        created_by="TEST_user",
    )
    db_session.add(manual)
    db_session.flush()
    price = load_effective_purchase_prices(db_session, [product.id])[product.id]
    assert (price.unit_cost, price.currency, price.record_id) == (
        Decimal("5.50"),
        "USD",
        manual.id,
    )


def test_verified_history_is_effective_without_manual_entry(db_session):
    shop, product = _product(db_session)
    _verified(db_session, shop, product)
    price = load_effective_purchase_prices(db_session, [product.id])[product.id]
    assert (price.unit_cost, price.currency, price.record_id) == (
        Decimal("27.25"),
        "CNY",
        None,
    )


def test_conflicting_latest_purchase_prices_are_not_guessed(db_session):
    shop, product = _product(db_session)
    _verified(db_session, shop, product, "21.00", "0")
    _verified(db_session, shop, product, "23.00", "1")
    assert load_effective_purchase_prices(db_session, [product.id]) == {}


def test_closed_manual_entry_is_not_effective(db_session):
    _, product = _product(db_session)
    db_session.add(
        ManualProductCost(
            spu_pk=product.id,
            unit_cost=Decimal("2.00"),
            currency="USD",
            valid_from=datetime(2025, 1, 1, tzinfo=UTC),
            valid_to=datetime(2025, 6, 1, tzinfo=UTC),
            created_by="TEST_user",
        )
    )
    db_session.flush()
    assert load_effective_purchase_prices(db_session, [product.id]) == {}


@pytest.mark.parametrize(
    "overrides",
    [
        {"resolution_status": "unresolved"},
        {"currency": "USD"},
        {"source_purchase_at": None},
    ],
)
def test_unverified_or_incomplete_history_is_not_a_cost(db_session, overrides):
    shop, product = _product(db_session)
    _verified(db_session, shop, product, **overrides)
    assert load_effective_purchase_prices(db_session, [product.id]) == {}


def test_non_positive_purchase_price_is_rejected_by_storage(db_session):
    shop, product = _product(db_session)
    with (
        pytest.raises(IntegrityError, match="ck_miaoshou_purchase_price_positive"),
        db_session.begin_nested(),
    ):
        _verified(db_session, shop, product, unit_cost=Decimal(0))
    assert load_effective_purchase_prices(db_session, [product.id]) == {}


def test_current_value_precision_and_empty_scope_are_preserved(db_session):
    _, product = _product(db_session)
    manual = ManualProductCost(
        spu_pk=product.id,
        unit_cost=Decimal("31.1250"),
        currency="CNY",
        valid_from=NOW,
        valid_to=None,
        created_by="TEST_user",
    )
    db_session.add(manual)
    db_session.flush()
    price = load_effective_purchase_prices(db_session, [product.id])[product.id]
    assert (price.unit_cost, price.currency, price.record_id) == (
        Decimal("31.1250"),
        "CNY",
        manual.id,
    )
    assert load_effective_purchase_prices(db_session, []) == {}
