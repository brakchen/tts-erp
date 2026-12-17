"""Query budgets and unchanged financial contracts for SPU ROI reads.

These integration tests must run through scripts/test_isolated.sh. SQL listeners
surround HTTP reads only; all TEST_ fixtures are written to the ephemeral clone.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from tests.api import test_spu_roi_api as seeds
from tts_erp_v2.analytics.spu_profitability import (
    _formula_v10,
    _query_reader,
    _snapshot,
    _sql,
)

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]

_FACT_QUERIES = (
    "_SQL_ROI_AD",
    "_SQL_ROI_AD_STATUS",
    "_SQL_ROI_SALES",
    "_SQL_ROI_ROW_STATUS",
    "_SQL_ROI_REFUNDS",
    "_SQL_ROI_PROJECTION",
    "_SQL_ROI_ORDER_SCOPE",
    "_SQL_ROI_REFUND_SCOPE",
)


@pytest.fixture(autouse=True)
def _roi_state(db_engine, _isolate_state, monkeypatch):
    seeds._wipe(db_engine)
    seeds._seed_fx(db_engine)
    monkeypatch.setattr(_snapshot, "datetime", seeds._FrozenDateTime)
    try:
        yield
    finally:
        seeds._wipe(db_engine)
        seeds._del_fx(db_engine)


@contextmanager
def _queries(engine: Engine) -> Iterator[list[tuple[str, dict[str, Any]]]]:
    names = {getattr(_sql, name).text: name for name in _FACT_QUERIES}
    calls: list[tuple[str, dict[str, Any]]] = []

    def record(_conn, _cursor, statement, _params, context, _executemany):
        compiled = context.compiled
        sql = getattr(compiled.statement, "text", None) if compiled else None
        parameters = getattr(context, "compiled_parameters", None)
        calls.append(
            (names.get(sql, statement), dict(parameters[0]) if parameters else {})
        )

    event.listen(engine, "before_cursor_execute", record)
    read_batch = _query_reader.read_batch

    def record_batch(session, queries):
        calls.extend(
            (names.get(query.statement.text, query.statement.text), dict(query.params))
            for query in queries.values()
        )
        return read_batch(session, queries)

    try:
        with patch.object(_query_reader, "read_batch", record_batch):
            yield calls
    finally:
        event.remove(engine, "before_cursor_execute", record)


@pytest.fixture
def selected_scope(db_engine):
    with Session(db_engine) as session:
        x, y = seeds._seed_cross_spu_orders(session)
        shop_pk = session.execute(
            text("SELECT shop_pk FROM commerce.products_spu WHERE id = :pk"),
            {"pk": x},
        ).scalar_one()
        historical = seeds._seed_spu(session, shop_pk, "TEST_ROI_SPU_HISTORICAL")
        seeds._seed_order_line(
            session,
            shop_pk=shop_pk,
            spu_pk=historical,
            order_id="TEST_ORDER_EFFICIENCY_HISTORICAL",
            status="DELIVERED",
            line_ext="TEST_LINE_EFFICIENCY_HISTORICAL",
            qty="1",
            unit_price="100000",
            paid=True,
            order_iso="2026-08-01T08:00:00+00:00",
        )
        session.commit()
    return shop_pk, (x, y, historical)


def _overview(api_client, key: str, shop_pk: int, **view: Any) -> dict[str, Any]:
    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {key}"},
        params={
            "shop_pk": shop_pk,
            "w_start": "2026-09-01",
            "w_end": "2026-09-30",
            "profit_basis": "model",
            "projection_lookback_days": 90,
            **view,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def _assert_scope(data: dict[str, Any], selected_pks: tuple[int, ...]) -> None:
    assert {item["spu_pk"] for item in data["items"]} == set(selected_pks[:2])
    assert sum(item["order_count"] for item in data["items"]) == 2
    totals = data["totals"]
    assert totals["order_count"] == 1
    assert totals["cancelled_order_count"] == 1
    assert totals["sales"] == seeds.cny4_from_usd("20")
    assert totals["gmv"] == seeds.cny4_from_usd("30")
    assert totals["projection_completed_basis_order_count"] == 3
    # 送达样本只含有送达证据的两单（DELIVERED 有效单与历史 DELIVERED 单）；
    # 已付款国内取消单无送达证据，保留在旧 completed 口径中。
    assert totals["projection_delivered_basis_order_count"] == 2
    # 2026-12-13 统计投影下线（逻辑保留待恢复）：
    # 原断言 data["meta"]["projection"]["basis_order_count"] == 2
    assert data["meta"]["projection"]["status"] == "offline"


def test_overview_reads_each_fact_once_without_losing_historical_sample(
    api_client, readonly_key, db_engine, selected_scope
):
    shop_pk, selected_pks = selected_scope
    with _queries(db_engine) as calls:
        data = _overview(api_client, readonly_key, shop_pk)
    _assert_scope(data, selected_pks)
    counts = Counter(name for name, _ in calls if name in _FACT_QUERIES)
    assert counts == Counter({name: 1 for name in _FACT_QUERIES}), counts
    # scope 计数与 per-SPU 投影现在由同一条合并语句一次算出（totals 的 scope
    # 计数取这条语句的全范围行），所以这条语句的选择集合必须覆盖全部范围内
    # 的 SPU，且它只发一次。
    params = next(
        params for name, params in calls if name == "_SQL_ROI_PROJECTION"
    )
    assert set(params["selected_pks"]) == set(selected_pks)


@pytest.mark.parametrize(
    "view",
    [
        {},
        {"limit": 1, "offset": 1, "sort": "spend", "order": "desc"},
        {"q": "TEST_NO_MATCH"},
        {"sort": "paidPriceMean"},
        {"projection_lookback_days": 30},
        {"scope": "focused"},
    ],
)
def test_pipeline_payload_matches_sequential_reads(
    api_client, readonly_key, selected_scope, monkeypatch, view
):
    shop_pk, _ = selected_scope
    actual = _overview(api_client, readonly_key, shop_pk, **view)

    def sequential(session, queries):
        return {
            name: list(session.execute(query.statement, query.params).mappings())
            for name, query in queries.items()
        }

    monkeypatch.setattr(_query_reader, "read_batch", sequential)
    expected = _overview(api_client, readonly_key, shop_pk, **view)
    assert actual == expected


def test_overview_collects_catalog_cost_and_prices_in_three_batches(
    api_client, readonly_key, selected_scope, monkeypatch
):
    batches = []
    read_batch = _query_reader.read_batch

    def record_batch(session, queries):
        if queries:
            batches.append(set(queries))
        return read_batch(session, queries)

    monkeypatch.setattr(_query_reader, "read_batch", record_batch)
    shop_pk, _ = selected_scope
    _overview(api_client, readonly_key, shop_pk)
    assert len(batches) == 3
    assert {"catalog", "fee_table", "price_table", "shop"} <= batches[0]
    assert {"sales", "costs", "prices", "fees", "projection"} <= batches[1]
    assert {"orders", "refunds"} <= batches[2]
    # 合并后 scope 计数不再单独发一条投影语句。
    assert "projection" not in batches[2]


def test_overview_calculates_current_once_per_selected_spu_and_one_dashboard(
    api_client, readonly_key, selected_scope, monkeypatch
):
    shop_pk, selected_pks = selected_scope
    current_inputs = []
    projection_inputs = []
    current = _formula_v10.calculate
    projection = _formula_v10.calculate_projection

    def record_current(inputs):
        current_inputs.append(inputs)
        return current(inputs)

    def record_projection(inputs):
        projection_inputs.append(inputs)
        return projection(inputs)

    monkeypatch.setattr(_formula_v10, "calculate", record_current)
    monkeypatch.setattr(_formula_v10, "calculate_projection", record_projection)
    data = _overview(api_client, readonly_key, shop_pk)
    _assert_scope(data, selected_pks)
    assert len(current_inputs) == len(selected_pks)
    # 2026-12-13 统计投影下线（逻辑保留待恢复）：
    # 原断言 len(projection_inputs) == len(data["items"]) + 1
    assert projection_inputs == []


def test_overview_paging_and_search_keep_the_complete_totals(
    api_client, readonly_key, selected_scope
):
    shop_pk, selected_pks = selected_scope
    complete = _overview(api_client, readonly_key, shop_pk)
    _assert_scope(complete, selected_pks)
    for view in ({"limit": 1, "offset": 1}, {"q": "TEST_ROI_SPU_X"}):
        partial = _overview(api_client, readonly_key, shop_pk, **view)
        assert len(partial["items"]) == 1
        assert partial["totals"] == complete["totals"]
        assert partial["meta"] == complete["meta"]
