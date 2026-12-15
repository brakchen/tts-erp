from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from tts_erp_v2.sync_worker import execution, queue


@pytest.mark.parametrize(
    "name",
    [
        "tiktok.orders",
        "tiktok.products",
        "tiktok.logistics",
        "tiktok.after_sales",
        "tiktok.order_detail",
        "tiktok.finance",
    ],
)
def test_single_flight_and_partial_result(db_session, monkeypatch, name):
    factory = sessionmaker(
        bind=db_session.connection(), join_transaction_mode="create_savepoint"
    )
    targets = ["TEST_a", "TEST_b"]
    monkeypatch.setattr(queue, "_enumerate_tiktok_shops", lambda *a, **kw: targets)
    run_id = queue.submit(factory, name, "manual")
    with pytest.raises(queue.Busy):
        queue.submit(factory, name, "scheduled")
    seen = []

    def shop(spec, factory, *, shop_id, run_id):
        seen.append((shop_id, run_id))
        return SimpleNamespace(rows_failed=int(shop_id == "TEST_b"))

    monkeypatch.setattr(execution, "_run_tiktok_job_for_shop", shop)
    monkeypatch.setattr(
        queue.subprocess, "run", lambda cmd, check: queue.execute(factory, int(cmd[-1]))
    )
    queue.dispatch(factory, name)
    queue.dispatch(factory, name)
    assert seen == [(s, run_id) for s in targets]
    with factory() as session:
        assert session.execute(
            text(
                "SELECT status,successes,failures FROM integration.sync_runs WHERE id=:id"
            ),
            {"id": run_id},
        ).one() == ("partial", 1, 1)
    with pytest.raises(queue.InvalidScope):
        queue.submit(factory, name, "manual", "TEST_unknown")


def test_all_shop_schedules_submit_to_worker(monkeypatch):
    from tts_erp_v2.sync_worker import scheduler

    seen = []
    monkeypatch.setattr(scheduler, "_is_job_enabled_in_factory", lambda *_: True)
    monkeypatch.setattr(
        queue, "submit", lambda factory, name, source: seen.append((name, source))
    )
    for spec in queue.JOBS.values():
        if spec.is_tiktok:
            scheduler._make_executor(spec, object())()
    assert seen == [
        (name, "scheduled") for name, spec in queue.JOBS.items() if spec.is_tiktok
    ]
    assert len(seen) == 6


def test_child_failure_blocks_automatic_replay(db_session, monkeypatch):
    factory = sessionmaker(
        bind=db_session.connection(), join_transaction_mode="create_savepoint"
    )
    monkeypatch.setattr(queue, "_enumerate_tiktok_shops", lambda *a, **kw: ["TEST_a"])
    name = "tiktok.products"
    run_id = queue.submit(factory, name, "manual")

    def fail(*args, **kwargs):
        raise OSError("TEST_spawn")

    monkeypatch.setattr(queue.subprocess, "run", fail)
    with pytest.raises(OSError):
        queue.dispatch(factory, name)
    with pytest.raises(queue.Busy):
        queue.submit(factory, name, "scheduled")
    with pytest.raises(RuntimeError, match="needs_review"):
        queue.wait_for_run(factory, run_id)


@pytest.mark.parametrize("field", ["orders", "products"])
def test_search_caller_is_lazy_and_rejects_repeated_tokens(field):
    from tts_erp_v2.jobs.tiktok.pagination import SearchCaller, walk

    calls = []

    def proxy(method, endpoint, *, body):
        calls.append(body)
        return {
            "code": 0,
            "data": {field: [{"id": "TEST_item"}], "next_page_token": "TEST_same"},
        }

    body = {"page_size": 10}
    stream = walk(
        SearchCaller(proxy, "TEST_endpoint", field, body, RuntimeError), RuntimeError
    )
    assert not calls
    assert next(stream) == {"id": "TEST_item"}
    assert calls == [body]
    with pytest.raises(RuntimeError, match="repeated"):
        list(stream)
    assert calls[1]["next_page_token"] == "TEST_same"
    assert body == {"page_size": 10}
