"""The two named effective-price reads stay distinct, and the join predicate carries them."""

from __future__ import annotations

import pytest

from tts_erp_v2.analytics.forecast_audit.cohort import _ORDER_QUERY
from tts_erp_v2.reporting.purchase_cost import (
    cny_positive_prices_query,
    effective_purchase_prices_query,
    open_row_prices_query,
    purchase_price_on,
)

pytestmark = [pytest.mark.domain_reporting, pytest.mark.layer_unit]


def test_open_row_read_keeps_any_currency_and_amount():
    statement, params = open_row_prices_query([7])
    assert params == {"spu_pks": [7]}
    assert statement.text == (
        "SELECT m.spu_pk, m.id AS record_id, m.unit_cost, m.currency "
        "FROM procurement.manual_product_costs m "
        "WHERE m.valid_to IS NULL AND m.spu_pk = ANY(CAST(:spu_pks AS bigint[]))"
    )


def test_cny_positive_read_keeps_only_positive_cny():
    statement, params = cny_positive_prices_query([7])
    assert params == {"spu_pks": [7]}
    assert statement.text == (
        "SELECT spu_pk, unit_cost, currency, id AS record_id "
        "FROM procurement.manual_product_costs WHERE valid_to IS NULL "
        "AND currency = 'CNY' AND unit_cost > 0 AND spu_pk = ANY(CAST(:spu_pks AS bigint[]))"
    )


def test_legacy_name_is_the_open_row_read():
    assert (
        effective_purchase_prices_query([7])[0].text
        == open_row_prices_query([7])[0].text
    )


def test_join_predicate_carries_one_read_s_filter_each():
    assert purchase_price_on("cp.id", cny_positive=False) == (
        "m.spu_pk = cp.id AND m.valid_to IS NULL"
    )
    assert purchase_price_on("cp.id", cny_positive=True) == (
        "m.spu_pk = cp.id AND m.valid_to IS NULL "
        "AND m.currency = 'CNY' AND m.unit_cost > 0"
    )


def test_forecast_cohort_keeps_the_filter_in_the_left_join_on_clause():
    assert _ORDER_QUERY.count("procurement.manual_product_costs") == 1
    assert (
        "LEFT JOIN procurement.manual_product_costs m ON "
        + purchase_price_on("coalesce(product.id, snapshot.id)", cny_positive=True)
        + "\n"
    ) in _ORDER_QUERY
