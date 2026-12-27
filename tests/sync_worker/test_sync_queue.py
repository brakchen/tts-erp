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
        queue.subprocess, "run", lambda cmd, check: queue.execute(factory, int(cmd[-1]), cmd[-2])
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


FX = "fx.sync"
FEE = "analytics.shop_fee_rate"
PARALLEL = "analytics.profit_parallel"


@pytest.fixture
def pilot(monkeypatch, db_session):
    from dataclasses import replace

    for name in (FX, FEE):
        monkeypatch.setitem(queue.JOBS, name, replace(queue.JOBS[name], queued=True))
    monkeypatch.setattr(
        queue, "_enumerate_tiktok_shops", lambda *a, **kw: pytest.fail("shop lookup")
    )
    factory = sessionmaker(
        bind=db_session.connection(), join_transaction_mode="create_savepoint"
    )
    monkeypatch.setattr(
        queue.subprocess, "run", lambda cmd, check: queue.execute(factory, int(cmd[-1]), cmd[-2])
    )
    return factory


@pytest.mark.parametrize(
    "name,value,status",
    [
        (FX, {"status": "fetched"}, "succeeded"),
        (FX, {"status": "upstream_unchanged"}, "succeeded"),
        (FX, {"status": "skipped", "reason": "fresh"}, "skipped"),
        (FX, {"status": "failed"}, "failed"),
        (FX, ValueError("TEST_invalid"), "failed"),
        (FX, RuntimeError("TEST_uncertain"), "needs_review"),
        (FX, None, "needs_review"),
        (FX, {"status": "other"}, "needs_review"),
        (PARALLEL, {"status": "succeeded"}, "succeeded"),
        (PARALLEL, {"status": "skipped"}, "skipped"),
        (PARALLEL, {"status": "other"}, "needs_review"),
        (PARALLEL, RuntimeError("TEST_uncertain"), "needs_review"),
        (FEE, {"shops_seen": 2, "shops_upserted": 0, "shops_skipped": 2}, "succeeded"),
        (
            FEE,
            {"shops_seen": 2, "shops_upserted": 1, "shops_skipped": 0},
            "needs_review",
        ),
        (
            FEE,
            {"shops_seen": True, "shops_upserted": 1, "shops_skipped": 0},
            "needs_review",
        ),
    ],
)
def test_system_result(pilot, monkeypatch, name, value, status):
    from importlib import import_module

    from tts_erp_v2.jobs.runner import run_job

    spec = queue.JOBS[name]
    with pytest.raises(queue.InvalidScope):
        queue.submit(pilot, name, "manual", "TEST_bad")
    rid = queue.submit(pilot, name, "manual")
    calls = []

    def entry(session):
        calls.append(session)
        with run_job(session, job_name=name) as job:
            with pilot() as reader:
                extra = reader.scalar(
                    text("select extra from integration.sync_jobs where id=:id"),
                    {"id": job.id},
                )
                assert (extra["queue_run_id"], extra["queue_attempt"]) == (rid, 1)
            job.extra = {"run_id": "TEST_business"}
            if isinstance(value, Exception):
                raise value
            if status in ("skipped", "failed"):
                job.status = status
            return value

    monkeypatch.setattr(import_module(spec.module_path), spec.entrypoint, entry)
    queue.dispatch(pilot, name)
    assert len(calls) == 1 and not calls[0].info
    with pilot() as s:
        assert s.execute(
            text(
                "select status,successes,failures,finished_at is null,targets from integration.sync_runs where id=:id"
            ),
            {"id": rid},
        ).one() == (
            status,
            int(status == "succeeded"),
            int(status == "failed"),
            status == "needs_review",
            ["system"],
        )
        assert s.scalars(
            text(
                "select extra from integration.sync_jobs where extra->>'queue_run_id'=:id"
            ),
            {"id": str(rid)},
        ).all() == [
            {"run_id": "TEST_business", "queue_run_id": rid, "queue_attempt": 1}
        ]


def test_parallel_daily_startup_and_retry_use_independent_system_queue(pilot, monkeypatch):
    from datetime import UTC, datetime, timedelta
    from unittest.mock import Mock

    from tts_erp_v2.jobs import profit_parallel
    from tts_erp_v2.sync_worker import scheduler

    now = datetime(2099, 1, 1, 1, 14, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return now.astimezone(tz)

    # This job must never use the official forecast queue's clock or data.
    monkeypatch.setattr(scheduler, "datetime", Clock)
    monkeypatch.setattr(scheduler, "_is_job_enabled_in_factory", lambda *_: True)
    monkeypatch.setattr(
        scheduler.forecast_schedule, "due", lambda *_: pytest.fail("official forecast")
    )
    due = Mock(return_value=True)
    run = Mock(side_effect=[profit_parallel.ParallelError("TEST_retry"), {"status": "succeeded"}])
    monkeypatch.setattr(profit_parallel, "due", due)
    monkeypatch.setattr(profit_parallel, "run", run)

    def runs():
        with pilot() as session:
            return session.execute(
                text("SELECT source, status, targets FROM integration.sync_runs "
                     "WHERE job_name=:job ORDER BY id"),
                {"job": PARALLEL},
            ).all()

    tick = scheduler._make_executor(queue.JOBS[PARALLEL], pilot)
    tick()
    due.assert_not_called()
    assert not runs()
    now += timedelta(minutes=1)  # 09:15 in Beijing
    tick()
    assert due.call_args.args[1] == now
    tick()
    assert runs() == [("scheduled", "queued", ["system"])]
    queue.dispatch(pilot, PARALLEL)
    assert runs() == [("scheduled", "failed", ["system"])]

    now += timedelta(minutes=7)
    restart = scheduler.build_scheduler(pilot).get_job(PARALLEL)
    assert restart.next_run_time == now
    restart.func()
    queue.dispatch(pilot, PARALLEL)
    assert runs()[-1] == ("scheduled", "succeeded", ["system"])
    due.return_value = False
    now += timedelta(minutes=8)
    tick()
    assert len(runs()) == 2
    assert run.call_count == 2


@pytest.mark.parametrize(
    "error,delay,exhaust",
    [
        (execution.TransientProxyError, 5, False),
        (execution.RateLimitedError, 60, True),
    ],
)
def test_retry_audit(pilot, monkeypatch, error, delay, exhaust):
    from importlib import import_module

    from tts_erp_v2.jobs.runner import run_job

    spec = queue.JOBS[FX]
    sessions = []
    waits = []

    def entry(session):
        sessions.append(session)
        with run_job(session, job_name=FX) as job:
            job.extra = {"run_id": "TEST_id"}
            if exhaust or len(sessions) == 1:
                raise error("TEST_transient")
            return {"status": "fetched"}

    monkeypatch.setattr(import_module(spec.module_path), spec.entrypoint, entry)
    monkeypatch.setattr(execution.time, "sleep", waits.append)
    rid = queue.submit(pilot, FX, "cli")
    queue.dispatch(pilot, FX)
    assert waits == [delay] and len(set(sessions)) == 2
    assert all(not s.info for s in sessions)
    with pilot() as s:
        assert s.execute(
            text(
                "select status, extra->>'queue_attempt' from integration.sync_jobs where extra->>'queue_run_id'=:id order by id"
            ),
            {"id": str(rid)},
        ).all() == [("failed", "1"), ("failed" if exhaust else "succeeded", "2")]
        assert s.scalar(
            text("select status from integration.sync_runs where id=:id"), {"id": rid}
        ) == ("failed" if exhaust else "succeeded")


def test_corrupt_target(pilot):
    rid = queue.submit(pilot, FX, "manual")
    with pilot.begin() as s:
        s.execute(
            text(
                "update integration.sync_runs set targets=ARRAY['system','system'] where id=:id"
            ),
            {"id": rid},
        )
    queue.dispatch(pilot, FX)
    with pytest.raises(queue.Busy):
        queue.submit(pilot, FX, "manual")
    with pytest.raises(RuntimeError, match="needs_review"):
        queue.wait_for_run(pilot, rid)


@pytest.mark.parametrize("job_name", [FEE, "after_sales.reason_alert"])
def test_concurrent_system(db_engine, monkeypatch, job_name):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    factory = sessionmaker(bind=db_engine)
    barrier = Barrier(2)

    def submit(source):
        with db_engine.connect() as conn:
            barrier.wait(timeout=10)
            try:
                return queue.submit(sessionmaker(bind=conn), job_name, source)
            except queue.Busy:
                return None

    calls = []

    def child(cmd, check):
        calls.append(int(cmd[-1]))
        with factory.begin() as s:
            s.execute(
                text(
                    "update integration.sync_runs set status='succeeded',finished_at=now() where id=:id and status='running'"
                ),
                {"id": calls[-1]},
            )

    monkeypatch.setattr(queue.subprocess, "run", child)

    def dispatch(_):
        with db_engine.connect() as conn:
            barrier.wait(timeout=10)
            queue.dispatch(sessionmaker(bind=conn), job_name)

    with ThreadPoolExecutor(2) as pool:
        ids = list(filter(None, pool.map(submit, ["manual", "scheduled"])))
        assert len(ids) == 1
        with pytest.raises(queue.Busy):
            queue.submit(factory, job_name, "cli")
        list(pool.map(dispatch, range(2)))
        assert calls == ids
        queue.wait_for_run(factory, ids[0], 1)


@pytest.mark.parametrize("name", [FX, FEE])
def test_system_switch_and_manual_cli(pilot, monkeypatch, name):
    from tts_erp_v2.sync_worker import main, scheduler

    monkeypatch.setattr(scheduler, "_is_job_enabled_in_factory", lambda *_: False)
    scheduler._make_executor(queue.JOBS[name], pilot)()
    monkeypatch.setattr("tts_erp_v2.db.base.get_session_factory", lambda: pilot)
    wait = queue.wait_for_run

    def timeout(factory, rid):
        wait(factory, rid, timeout=0)

    monkeypatch.setattr(queue, "wait_for_run", timeout)
    assert main._run_one_job(name) == 1
    with pilot() as s:
        assert s.execute(
            text(
                "select source,status from integration.sync_runs where job_name=:name and status='queued'"
            ),
            {"name": name},
        ).one() == ("cli", "queued")


@pytest.mark.parametrize(
    "status,code",
    [("succeeded", 0), ("skipped", 0), ("failed", 1), ("needs_review", 1), ("cancelled", 1)],
)
def test_cli_wait(pilot, monkeypatch, status, code):
    from tts_erp_v2.sync_worker import main

    monkeypatch.setattr("tts_erp_v2.db.base.get_session_factory", lambda: pilot)
    submit = queue.submit

    def finish(factory, name, source):
        rid = submit(factory, name, source)
        with factory.begin() as s:
            s.execute(
                text("update integration.sync_runs set status=:status where id=:id"),
                {"id": rid, "status": status},
            )
        return rid

    monkeypatch.setattr(queue, "submit", finish)
    assert main._run_one_job(FX) == code


def test_shop_eligibility_changes(db_session, monkeypatch):
    factory = sessionmaker(
        bind=db_session.connection(), join_transaction_mode="create_savepoint"
    )
    shops = []
    monkeypatch.setattr(queue, "_enumerate_tiktok_shops", lambda *a, **kw: shops)
    monkeypatch.setattr(
        queue.subprocess, "run", lambda cmd, check: queue.execute(factory, int(cmd[-1]), cmd[-2])
    )
    monkeypatch.setattr(
        execution, "_run_tiktok_job_for_shop", lambda *a, **kw: pytest.fail("revoked")
    )
    name = "tiktok.orders"
    empty = queue.submit(factory, name, "scheduled")
    shops.append("TEST_revoked")
    revoked = queue.submit(factory, name, "manual", shops[0])
    shops.clear()
    queue.dispatch(factory, name)
    with factory() as s:
        assert s.scalars(
            text(
                "select status from integration.sync_runs where id in (:a,:b) order by id"
            ),
            {"a": empty, "b": revoked},
        ).all() == ["skipped", "failed"]


def test_unrelated_audit_has_no_link(pilot):
    from tts_erp_v2.jobs.runner import run_job

    with pilot() as s:
        for context in ({}, {"job_name": FEE, "queue_run_id": 42, "queue_attempt": 1}):
            s.info["system_queue"] = context
            with run_job(s, job_name=FX, extra={"run_id": "TEST_only"}) as job:
                assert job.extra == {"run_id": "TEST_only"}
            assert job.extra == {"run_id": "TEST_only"}


def test_real_fx_configuration_failure(pilot, monkeypatch):
    from tts_erp_v2.jobs.exchangerate.sync import ENV_API_KEY

    monkeypatch.delenv(ENV_API_KEY, raising=False)
    rid = queue.submit(pilot, FX, "scheduled")
    queue.dispatch(pilot, FX)
    with pilot() as s:
        assert s.execute(
            text(
                "select status,extra->>'queue_attempt' from integration.sync_jobs where extra->>'queue_run_id'=:id"
            ),
            {"id": str(rid)},
        ).all() == [("failed", "1")]
        assert (
            s.scalar(
                text("select status from integration.sync_runs where id=:id"),
                {"id": rid},
            )
            == "failed"
        )
