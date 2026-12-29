"""Real-commit coverage for the API fixture's batched isolation boundaries."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import delete, event, insert, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from tts_erp_v2.db.models.commerce import ChannelAccount, ChannelProduct, SalesOrder
from tts_erp_v2.db.models.fx import ExchangeRate, ExchangeRateSnapshot
from tts_erp_v2.db.models.procurement import ManualProductCost

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]


@pytest.fixture
def api_fixtures(request: pytest.FixtureRequest) -> ModuleType:
    # Read pytest's loaded plugin; importing conftest again can create two modules.
    path = Path(__file__).with_name("conftest.py").resolve()
    return next(
        plugin
        for plugin in request.config.pluginmanager.get_plugins()
        if getattr(plugin, "__file__", None) and Path(plugin.__file__).resolve() == path
    )


def _seed_graph(engine: Engine, marker: str) -> tuple[int, int]:
    with engine.begin() as conn:
        shop = conn.scalar(
            insert(ChannelAccount)
            .values(
                platform="tiktok",
                shop_id=marker,
                account_name="TEST_cleanup",
            )
            .returning(ChannelAccount.id)
        )
        spu = conn.scalar(
            insert(ChannelProduct)
            .values(
                shop_pk=shop,
                spu_id=marker,
                title="TEST_cleanup",
            )
            .returning(ChannelProduct.id)
        )
        assert shop is not None and spu is not None
        conn.execute(
            insert(ManualProductCost).values(
                spu_pk=spu,
                unit_cost=1,
                currency="CNY",
                note="TEST_cleanup",
            )
        )
        # Retained historical storage still participates in FK cleanup; it has no ORM.
        conn.execute(
            text(
                "INSERT INTO reporting.product_cost_snapshots "
                "(spu_pk, cost_method, unit_cost, currency) "
                "VALUES (:spu, 'PURCHASE_PRICE', 1, 'CNY')"
            ),
            {"spu": spu},
        )
        conn.execute(
            text("""
            INSERT INTO procurement.spu_images
                (shop_pk, spu_pk, object_key, filename, content_type, size_bytes)
            VALUES (:shop, :spu, :key, 'TEST_cleanup.png', 'image/png', 1)
        """),
            {"shop": shop, "spu": spu, "key": "TEST_cleanup/" + marker},
        )
    return shop, spu


def _has_graph(engine: Engine, ids: tuple[int, int]) -> tuple[bool, ...]:
    shop, spu = ids
    with engine.connect() as conn:
        return (
            conn.scalar(select(ChannelAccount.id).where(ChannelAccount.id == shop))
            is not None,
            conn.scalar(select(ChannelProduct.id).where(ChannelProduct.id == spu))
            is not None,
            conn.scalar(
                select(ManualProductCost.id).where(ManualProductCost.spu_pk == spu)
            )
            is not None,
            conn.scalar(
                text(
                    "SELECT id FROM reporting.product_cost_snapshots WHERE spu_pk = :spu"
                ),
                {"spu": spu},
            )
            is not None,
            conn.scalar(
                text("SELECT id FROM procurement.spu_images WHERE spu_pk = :spu"),
                {"spu": spu},
            )
            is not None,
        )


def _delete_graph(engine: Engine, ids: tuple[int, int]) -> None:
    # Only the explicit test-owned control graph escapes the normal TEST filter.
    shop, spu = ids
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM procurement.spu_images WHERE spu_pk = :spu"), {"spu": spu}
        )
        conn.execute(
            text("DELETE FROM reporting.product_cost_snapshots WHERE spu_pk = :spu"),
            {"spu": spu},
        )
        conn.execute(delete(ManualProductCost).where(ManualProductCost.spu_pk == spu))
        conn.execute(delete(ChannelProduct).where(ChannelProduct.id == spu))
        conn.execute(delete(ChannelAccount).where(ChannelAccount.id == shop))


def test_cleanup_preserves_scope_order_and_one_round_trip(
    db_engine: Engine,
    api_fixtures: ModuleType,
) -> None:
    marker = uuid4().hex
    test_ids = _seed_graph(db_engine, "TEST_cleanup_" + marker)
    control_ids = _seed_graph(db_engine, "control_TEST_cleanup_" + marker)
    statements = []

    def capture(
        _conn: Any,
        _cursor: Any,
        statement: str,
        _parameters: Any,
        _context: Any,
        _many: bool,
    ) -> None:
        statements.append(statement)

    try:
        event.listen(db_engine, "before_cursor_execute", capture)
        try:
            api_fixtures._wipe_test_rows(db_engine)
        finally:
            event.remove(db_engine, "before_cursor_execute", capture)
        # Count database calls, not SQL text: all 16 deletes still execute in PG.
        assert len(statements) == 1
        assert _has_graph(db_engine, test_ids) == (False,) * 5
        assert _has_graph(db_engine, control_ids) == (True,) * 5
        api_fixtures._wipe_test_rows(db_engine)
        assert _has_graph(db_engine, control_ids) == (True,) * 5
    finally:
        _delete_graph(db_engine, control_ids)
        _delete_graph(db_engine, test_ids)


def test_cleanup_keeps_fx_marker_then_orphan_semantics(
    db_engine: Engine,
    api_fixtures: ModuleType,
) -> None:
    marker = uuid4().hex
    with db_engine.begin() as conn:
        snapshots = []
        # The lower-case bases are deliberate nonmatching sentinels, owned here.
        for suffix, target in (
            ("marked", "TEST_rate"),
            ("control", "CNY"),
            ("orphan", None),
        ):
            base = "control_TEST_" + marker + suffix
            snapshot = conn.scalar(
                insert(ExchangeRateSnapshot)
                .values(
                    base_code=base,
                    upstream_last_update=datetime.now(UTC),
                )
                .returning(ExchangeRateSnapshot.id)
            )
            snapshots.append(snapshot)
            if target is not None:
                conn.execute(
                    insert(ExchangeRate).values(
                        snapshot_id=snapshot,
                        base_code=base,
                        target_code=target,
                        rate=1,
                    )
                )
    try:
        api_fixtures._wipe_test_rows(db_engine)
        with db_engine.connect() as conn:
            remaining = list(
                conn.scalars(
                    select(ExchangeRateSnapshot.id).where(
                        ExchangeRateSnapshot.id.in_(snapshots),
                    )
                )
            )
        assert remaining == [snapshots[1]]
    finally:
        with db_engine.begin() as conn:
            conn.execute(
                delete(ExchangeRateSnapshot).where(
                    ExchangeRateSnapshot.id.in_(snapshots)
                )
            )


def test_cleanup_error_rolls_back_earlier_deletes(
    db_engine: Engine,
    api_fixtures: ModuleType,
) -> None:
    marker = "TEST_cleanup_failure_" + uuid4().hex
    ids = _seed_graph(db_engine, marker)
    with db_engine.begin() as conn:
        order = conn.scalar(
            insert(SalesOrder)
            .values(
                shop_pk=ids[0],
                order_id=marker,
            )
            .returning(SalesOrder.id)
        )
    try:
        # This test-owned order is outside the fixture's cleanup table list.
        # Its real FK rejects the shop deletion after earlier deletes succeeded.
        with pytest.raises(IntegrityError):
            api_fixtures._wipe_test_rows(db_engine)
        assert _has_graph(db_engine, ids) == (True,) * 5
    finally:
        with db_engine.begin() as conn:
            conn.execute(delete(SalesOrder).where(SalesOrder.id == order))
        _delete_graph(db_engine, ids)


@contextmanager
def _fixture_lifecycle(
    api_fixtures: ModuleType,
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    scope = api_fixtures._isolate_state.__wrapped__(engine, monkeypatch)
    next(scope)
    try:
        yield
    finally:
        # Pytest advances a yield-fixture finalizer even when the test body fails.
        with pytest.raises(StopIteration):
            next(scope)


@pytest.mark.parametrize("body_fails", [False, True], ids=["success", "failure"])
def test_fixture_cleans_cold_start_body_and_late_teardown(
    db_engine: Engine,
    api_fixtures: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    body_fails: bool,
) -> None:
    marker = "TEST_cleanup_lifecycle_" + uuid4().hex
    cold = _seed_graph(db_engine, marker + "_cold")
    written = None
    try:
        with _fixture_lifecycle(api_fixtures, db_engine, monkeypatch):
            assert _has_graph(db_engine, cold) == (False,) * 5
            written = _seed_graph(db_engine, marker + "_body")
            if body_fails:
                raise RuntimeError("TEST_body_failure")
    except RuntimeError as exc:
        assert body_fails and str(exc) == "TEST_body_failure"
    assert written is not None
    assert _has_graph(db_engine, written) == (False,) * 5
    # Simulate a later fixture's committed teardown after the API wipe finished.
    late = _seed_graph(db_engine, marker + "_late")
    with _fixture_lifecycle(api_fixtures, db_engine, monkeypatch):
        assert _has_graph(db_engine, late) == (False,) * 5


def test_shared_api_client_reset_clears_per_test_state(api_client, api_fixtures):
    api_client.cookies.set("TEST_leak", "1")
    api_client.auth = ("TEST", "credential")
    api_client.follow_redirects = False
    api_client.headers["X-TEST-Leak"] = "1"
    api_client.app.openapi_schema = {"TEST_leak": True}

    api_fixtures._reset_api_client_state(api_client)

    assert not api_client.cookies
    assert api_client.auth is None
    assert api_client.follow_redirects is True
    assert "X-TEST-Leak" not in api_client.headers
    assert api_client.app.openapi_schema is None


def test_readonly_fixture_skips_cleanup_statements(db_engine, api_fixtures, monkeypatch):
    api_fixtures._wipe_test_rows(db_engine)
    statements = []

    def capture(_conn, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(db_engine, "before_cursor_execute", capture)
    try:
        with _fixture_lifecycle(api_fixtures, db_engine, monkeypatch):
            pass
    finally:
        event.remove(db_engine, "before_cursor_execute", capture)
    assert not any("api_test_cleanup" in statement for statement in statements)
