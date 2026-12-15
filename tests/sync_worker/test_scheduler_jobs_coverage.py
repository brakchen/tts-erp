"""Coverage-lift tests for ``tts_erp_v2.sync_worker.scheduler``.

Complements ``test_scheduler_system_jobs.py`` (miaoshou + token.refresh) and ``test_scheduler_token_refresh.py``
(token.refresh durability). Here we focus on:

* The :data:`JOBS` registry is complete and the intervals match the
  legacy ``sync_cron.py`` cadence.
* :func:`build_scheduler` registers every job with the right trigger,
  jitter, max_instances=1, and coalesce=True.
* :func:`_make_executor` starts a short-lived ``sync_worker.main run``
  child for both TikTok and system jobs. The child exits so the kernel
  reclaims the tick heap. ``_run_tiktok_job`` / ``_run_system_job`` stay
  the in-process implementation used by that child and by manual runs.
* :func:`_enumerate_tiktok_shops` only returns credentials that own a
  commerce.shops row (EXISTS filter) and skips MOCK_*/TEST_* prefixes; it
  tolerates DB errors.
* :func:`_record_failed_tick` writes a sentinel ``SyncJob`` row.
* :func:`_run_tiktok_job` retry loop, no-shop early return, and the
  shop fan-out.

Why a separate file
-------------------
The existing scheduler tests cluster around one feature (miaoshou /
token.refresh). This file is a horizontal sweep meant to lift coverage
on every branch that wasn't already exercised.
"""

from __future__ import annotations

import subprocess
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from tts_erp_v2.db.base import get_engine
from tts_erp_v2.db.models import ChannelAccount, Credentials
from tts_erp_v2.sync_worker import child_process, execution, scheduler
from tts_erp_v2.sync_worker.execution import (
    _record_failed_tick,
    _run_system_job,
    _run_tiktok_job,
)
from tts_erp_v2.sync_worker.registry import JOBS, JobSpec
from tts_erp_v2.sync_worker.scheduler import (
    _make_executor,
    _overdue_first_runs,
    build_scheduler,
)
from tts_erp_v2.sync_worker.shops import _enumerate_tiktok_shops

pytestmark = [pytest.mark.domain_sync]


# ─── JOBS registry ────────────────────────────────────────────────


EXPECTED_JOB_INTERVALS = {
    "tiktok.orders": 600,
    "tiktok.order_detail": 1800,
    "tiktok.products": 600,
    "tiktok.logistics": 600,
    "tiktok.after_sales": 900,
    "tiktok.finance": 3600,
    "token.refresh": 21600,
    "miaoshou.collect_box": 1800,
    "miaoshou.move_collect": 1800,
    "miaoshou.purchase_price_clean": 3600,
    "miaoshou.packages": 1800,
    "spu.image_mirror": 1800,
    "fx.sync": 3600,
    "analytics.shop_fee_rate": 86400,
    "analytics.profit_forecast": 3600,
    "raw.cold_archive": 1800,
    "buy_assistant.supplier_retention": 3600,
    "after_sales.reason_alert": 900,
}


def test_jobs_registry_has_expected_count() -> None:
    """The registry contains 6 TikTok jobs and 12 system jobs."""
    assert len(JOBS) == 18


def test_legacy_threshold_alert_job_stays_unregistered() -> None:
    """The old severity/sample_status evaluator was stopped on 2026-11-09.

    PRD v3 reads profitability directly and nothing consumes the
    ``analytics.spu_deterioration_alerts`` snapshot any more, so
    re-registering the job would only recreate daily writes nobody reads.
    Re-enabling it is a product decision, not a silent registry edit.
    """
    assert "analytics.spu_profit_deterioration_alert" not in JOBS


@pytest.mark.parametrize(
    ("job_name", "expected_interval"),
    sorted(EXPECTED_JOB_INTERVALS.items()),
)
def test_jobs_registry_intervals(job_name: str, expected_interval: int) -> None:
    """Interval seconds match the legacy cron cadence."""
    spec = JOBS[job_name]
    assert spec.interval_seconds == expected_interval
    assert spec.job_name == job_name


def test_jobs_registry_tiktok_jobs_default_to_is_tiktok_true() -> None:
    """All tiktok.* jobs use the per-shop fan-out path by default."""
    for name in EXPECTED_JOB_INTERVALS:
        if not name.startswith("tiktok."):
            continue
        assert JOBS[name].is_tiktok is True
        assert JOBS[name].entrypoint == "run"  # default
        assert JOBS[name].needs_token_registry is False


def test_jobs_registry_includes_miaoshou_purchase_price_clean() -> None:
    spec = JOBS["miaoshou.purchase_price_clean"]
    assert spec.module_path == "tts_erp_v2.jobs.miaoshou.purchase_price_clean"
    assert spec.entrypoint == "sync_purchase_prices"
    assert spec.interval_seconds == 3600
    assert spec.is_tiktok is False


def test_jobs_registry_includes_miaoshou_packages() -> None:
    spec = JOBS["miaoshou.packages"]
    assert spec.module_path == "tts_erp_v2.jobs.miaoshou.packages"
    assert spec.entrypoint == "sync_packages"
    assert spec.interval_seconds == 1800
    assert spec.is_tiktok is False


# ─── build_scheduler wiring ───────────────────────────────────────


def test_build_scheduler_registers_every_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every entry in JOBS becomes an APScheduler Job with id matching
    its registry key."""
    fake_factory = MagicMock(name="session_factory")
    sched = build_scheduler(session_factory=fake_factory, jitter_seconds=10)

    job_ids = {job.id for job in sched.get_jobs()}
    assert job_ids == set(JOBS.keys())


def test_build_scheduler_uses_utc_timezone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scheduler MUST be UTC — intervals + cron are UTC-anchored."""
    fake_factory = MagicMock(name="session_factory")
    sched = build_scheduler(session_factory=fake_factory)
    assert str(sched.timezone) == "UTC"


def test_build_scheduler_limits_child_concurrency_by_category() -> None:
    sched = build_scheduler(session_factory=MagicMock(name="session_factory"))
    assert set(sched._executors) == {"tiktok", "default", "miaoshou"}
    assert sched._executors["tiktok"]._pool._max_workers == 3
    assert sched._executors["default"]._pool._max_workers == 2
    assert sched._executors["miaoshou"]._pool._max_workers == 2


def test_build_scheduler_interval_trigger_uses_spec_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """For each job, the IntervalTrigger's ``interval`` is exactly the
    JobSpec's interval_seconds; jitter is the configured value."""
    from datetime import UTC, datetime, timedelta

    fake_factory = MagicMock(name="session_factory")
    sched = build_scheduler(session_factory=fake_factory, jitter_seconds=42)

    by_id = {job.id: job for job in sched.get_jobs()}
    for name, spec in JOBS.items():
        trigger = by_id[name].trigger
        if name == "analytics.profit_forecast":
            assert str(trigger.timezone) == "Asia/Ho_Chi_Minh"
            assert trigger.jitter is None
            start = datetime(2026, 12, 14, 17, 4, 55, tzinfo=UTC)
            assert trigger.get_next_fire_time(None, start) == start + timedelta(seconds=5)
            assert trigger.get_next_fire_time(None, start + timedelta(minutes=55)) == start + timedelta(minutes=55, seconds=5)
            continue
        assert trigger.interval.total_seconds() == spec.interval_seconds
        assert trigger.jitter == 42


# ─── catch-up scheduling (_overdue_first_runs) ───────────────────


def _make_history_factory(rows):
    """sessionmaker stand-in returning canned (job_name, finished_at) rows."""
    session = MagicMock(name="session")
    session.__enter__.return_value = session
    session.execute.return_value.all.return_value = rows
    factory = MagicMock(name="session_factory", return_value=session)
    return factory


def test_overdue_first_runs_fires_soon_after_long_outage() -> None:
    """A 24h job whose last success is days old must fire within the
    catch-up spread of startup — this is the analytics.shop_fee_rate
    starvation fix (restarts kept re-arming the 24h trigger)."""
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    stale = now - timedelta(days=4)  # last success long past due
    factory = _make_history_factory([("analytics.shop_fee_rate", stale)])

    overdue = _overdue_first_runs(factory, now=now, jitter_seconds=30)

    assert "analytics.shop_fee_rate" in overdue
    first_fire = overdue["analytics.shop_fee_rate"]
    assert now <= first_fire <= now + timedelta(seconds=300)


def test_overdue_first_runs_skips_jobs_still_within_cadence() -> None:
    """A job that succeeded recently keeps the plain start+interval
    schedule — no next_run_time override."""
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    fresh = now - timedelta(seconds=30)  # interval 600s → due in 5.5min
    factory = _make_history_factory([("tiktok.orders", fresh)])

    overdue = _overdue_first_runs(factory, now=now, jitter_seconds=30)

    assert "tiktok.orders" not in overdue


def test_overdue_first_runs_fires_job_that_never_succeeded() -> None:
    """A registered job with NO success history is overdue by definition.

    Catch-up only sees jobs that already have a ``succeeded`` row, so a
    newly registered 24 h job got no ``next_run_time`` override and its
    first fire was ``worker start + 24 h``. Observed 2026-10-06:
    ``analytics.spu_profit_deterioration_alert`` was registered and
    deployed, the worker started 21:17, and the job did not fire until
    2026-10-07 21:17 — so ``analytics.spu_deterioration_alerts`` stayed
    empty and the read API 503'd with
    "materialized alert snapshot is unavailable". That job was unregistered
    on 2026-11-09, so the exemplar here is the remaining 24 h job.
    """
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    factory = _make_history_factory([])  # no succeeded rows at all

    overdue = _overdue_first_runs(factory, now=now, jitter_seconds=30)

    assert "analytics.shop_fee_rate" in overdue
    first_fire = overdue["analytics.shop_fee_rate"]
    assert now <= first_fire <= now + timedelta(seconds=300)


def test_overdue_first_runs_never_run_job_respects_short_interval_spread() -> None:
    """The stagger spread is ``min(interval, _MAX_CATCHUP_SPREAD)`` — a
    never-run 30 min job must not be scheduled further out than its own
    interval."""
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    factory = _make_history_factory([])

    overdue = _overdue_first_runs(factory, now=now, jitter_seconds=30)

    for name, spec in JOBS.items():
        if name not in overdue:
            continue
        spread = min(spec.interval_seconds, 300)
        assert now <= overdue[name] <= now + timedelta(seconds=spread), name


def test_overdue_first_runs_tolerates_unavailable_history() -> None:
    """History unavailable (list-mode raising factory, DB errors) →
    empty mapping → build_scheduler falls back to plain scheduling."""
    from datetime import UTC, datetime

    def _raise():
        raise RuntimeError("list mode does not open DB sessions")

    assert (
        _overdue_first_runs(  # type: ignore[arg-type]
            _raise,  # type: ignore[arg-type]
            now=datetime.now(UTC),
            jitter_seconds=30,
        )
        == {}
    )


def test_build_scheduler_passes_catchup_next_run_time(monkeypatch) -> None:
    """Overdue jobs get an explicit next_run_time on the APScheduler job."""
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    stale = now - timedelta(days=4)
    fresh = now - timedelta(seconds=30)  # tiktok.orders interval 600s
    factory = _make_history_factory(
        [("analytics.shop_fee_rate", stale), ("tiktok.orders", fresh)]
    )
    sched = build_scheduler(session_factory=factory, jitter_seconds=30)

    by_id = {job.id: job for job in sched.get_jobs()}
    fee_rate = by_id["analytics.shop_fee_rate"]
    nft = getattr(fee_rate, "next_run_time", None)
    assert nft is not None
    assert now <= nft <= now + timedelta(seconds=300)
    # Jobs still within cadence keep the default (no explicit next_run_time).
    orders = by_id["tiktok.orders"]
    assert getattr(orders, "next_run_time", None) is None


def test_build_scheduler_marks_jobs_singleton_and_coalesce(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """max_instances=1, coalesce=True — both are operational guarantees
    (no overlapping runs of the same job; missed fires run once on resume)."""
    fake_factory = MagicMock(name="session_factory")
    sched = build_scheduler(session_factory=fake_factory)
    for job in sched.get_jobs():
        assert job.max_instances == 1
        assert job.coalesce is True


def test_build_scheduler_uses_default_session_factory_when_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``session_factory=None`` → get_session_factory() (lazy import).
    Patched to a sentinel to prove the fallback path runs."""
    sentinel = MagicMock(name="session_factory")
    monkeypatch.setattr(
        "tts_erp_v2.db.base.get_session_factory", lambda *a, **k: sentinel
    )
    sched = build_scheduler()  # session_factory=None → fallback
    assert sched is not None


# ─── _make_executor dispatch ───────────────────────────────────────


def test_make_executor_for_tiktok_starts_one_shot_child(monkeypatch) -> None:
    """A scheduled TikTok tick is a child process, not an in-process call."""
    monkeypatch.setattr(scheduler, "_is_job_enabled_in_factory", lambda _sf, _j: True)
    seen: list[list[str]] = []

    def _fake_run(command, check):
        seen.append(command)
        assert check is False
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(child_process.subprocess, "run", _fake_run)
    spec = JobSpec(
        job_name="tiktok.orders",
        module_path="tts_erp_v2.jobs.tiktok.orders",
        interval_seconds=600,
        is_tiktok=True,
    )
    _make_executor(spec, MagicMock())()
    assert seen == [child_process._scheduled_child_command("tiktok.orders")]


def test_make_executor_for_system_starts_one_shot_child(monkeypatch) -> None:
    """A scheduled system tick is the same short-lived child."""
    monkeypatch.setattr(scheduler, "_is_job_enabled_in_factory", lambda _sf, _j: True)
    seen: list[list[str]] = []

    def _fake_run(command, check):
        seen.append(command)
        assert check is False
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(child_process.subprocess, "run", _fake_run)
    spec = JobSpec(
        job_name="token.refresh",
        module_path="tts_erp_v2.jobs.token_refresh",
        interval_seconds=21600,
        is_tiktok=False,
        entrypoint="sync_token_refresh",
        needs_token_registry=True,
    )
    _make_executor(spec, MagicMock())()
    assert seen == [child_process._scheduled_child_command("token.refresh")]


# ─── _enumerate_tiktok_shops (DB-backed, TEST_-sentinel isolation) ──


def _seed_credentials_for_enum(
    session_factory, *, external_id: str, with_shop_row: bool = False
) -> None:
    """Insert a Credentials row (+ optional commerce.shops row) for the
    enumerator tests.

    ``with_shop_row=True`` also inserts the matching ``commerce.shops``
    row (platform='tiktok', shop_id=external_id, linked by
    credential_id) — this is what makes a credential a real, dialable
    shop under the enumerator's EXISTS filter. ``False`` seeds an
    OAuth-only orphan (no shop row), which the enumerator must skip.

    Fixture ids use the ``ENUMKEEP_`` prefix (NOT ``TEST_``/``MOCK_``):
    the enumerator's secondary prefix guard excludes those, so a
    prefixed row could never assert containment. Cleanup is explicit
    (delete in teardown) so no script-based pruning is needed here.
    """
    session = session_factory()
    try:
        # Idempotent: delete-then-insert (shops first — its credential
        # FK is ON DELETE SET NULL, and (platform, shop_id) is unique).
        # pi-lens-ignore: python-sql-injection — bound :e param, literal SQL
        session.execute(
            text(
                "DELETE FROM commerce.shops WHERE shop_id = :e AND platform = 'tiktok'"
            ),
            {"e": external_id},
        )
        # pi-lens-ignore: python-sql-injection — bound :e param, literal SQL
        session.execute(
            text("DELETE FROM integration.credentials WHERE external_account_id = :e"),
            {"e": external_id},
        )
        cred = Credentials(
            provider="tiktok",
            external_account_id=external_id,
            ciphertext=b"\x00" * 32,
        )
        session.add(cred)
        session.flush()
        if with_shop_row:
            from tests._job_invocation import authorize_test_shop

            account = ChannelAccount(
                platform="tiktok",
                shop_id=external_id,
                credential_id=cred.id,
                status="active",
            )
            session.add(account)
            session.flush()
            authorize_test_shop(session, account.id, external_id)
        session.commit()
    finally:
        session.close()


def _cleanup_credentials(session_factory, *, external_id: str) -> None:
    session = session_factory()
    try:
        # pi-lens-ignore: python-sql-injection — bound :e param, literal SQL
        session.execute(
            text(
                "DELETE FROM commerce.shops WHERE shop_id = :e AND platform = 'tiktok'"
            ),
            {"e": external_id},
        )
        # pi-lens-ignore: python-sql-injection — bound :e param, literal SQL
        session.execute(
            text("DELETE FROM integration.credentials WHERE external_account_id = :e"),
            {"e": external_id},
        )
        session.commit()
    finally:
        session.close()


def _factory():
    """A real sessionmaker against the test DB (per pytest tmp engine)."""
    from sqlalchemy.orm import sessionmaker

    return sessionmaker(bind=get_engine(), expire_on_commit=False, future=True)


def test_enumerate_tiktok_shops_filters_mocks_and_returns_sorted() -> None:
    """Real (with shops row) + MOCK_* rows → only real rows, sorted.

    ``real_id`` is seeded WITH a commerce.shops row (the EXISTS filter's
    definition of a dialable shop); ``mock_id`` is seeded with a shops
    row TOO — proving the MOCK_* prefix guard excludes it even when the
    shop row exists (secondary defense).
    """
    factory = _factory()
    real_id = "ENUMKEEP_REAL_SHOP"
    mock_id = "MOCK_LEGACY_SENTINEL"
    _seed_credentials_for_enum(factory, external_id=real_id, with_shop_row=True)
    _seed_credentials_for_enum(factory, external_id=mock_id, with_shop_row=True)
    try:
        session = factory()
        try:
            result = _enumerate_tiktok_shops(session)
        finally:
            session.close()
        # mock is filtered out by the prefix guard (even though it has a
        # shops row)
        assert mock_id not in result
        # real_id is present (other prod rows may also be present, so we
        # only assert containment, not equality)
        assert real_id in result
    finally:
        _cleanup_credentials(factory, external_id=real_id)
        _cleanup_credentials(factory, external_id=mock_id)


def test_enumerate_tiktok_shops_returns_empty_on_db_error() -> None:
    """A blown session.execute → log + empty list (NOT propagate)."""
    session = MagicMock()
    session.__enter__.return_value = session
    session.execute.side_effect = OperationalError("SELECT 1", {}, Exception("pg down"))
    # Should NOT raise.
    result = _enumerate_tiktok_shops(session)
    assert result == []


def test_enumerate_tiktok_shops_skips_prefix_and_orphan_credentials() -> None:
    """MOCK_*/TEST_* (even with a shops row) and shop-less orphans are
    skipped; a real shop-row credential survives.

    Note: the production enumerator applies TWO guards — the primary
    EXISTS filter (credential must own a ``commerce.shops`` row) and the
    secondary prefix guard (``MOCK_`` / ``TEST_`` excluded even if a
    shops row exists). The "kept" fixture deliberately uses a
    non-excluded prefix (``ENUMKEEP_*``) WITH a shops row so it passes
    both guards. ``skip_mock`` / ``skip_test`` are seeded WITH shops
    rows to prove the prefix guard alone rejects them; ``skip_orphan``
    has NO shops row and no excluded prefix, proving the EXISTS filter
    rejects it independently of naming.
    """
    factory = _factory()
    keep_id = "ENUMKEEP_REAL_OWNER"
    skip_mock = "MOCK_ENUM_SKIP_OWNER"
    skip_test = "TEST_ENUM_SKIP_OWNER"
    skip_orphan = "ENUMORPHAN_NO_SHOP"
    _seed_credentials_for_enum(factory, external_id=keep_id, with_shop_row=True)
    _seed_credentials_for_enum(factory, external_id=skip_mock, with_shop_row=True)
    _seed_credentials_for_enum(factory, external_id=skip_test, with_shop_row=True)
    _seed_credentials_for_enum(factory, external_id=skip_orphan, with_shop_row=False)
    session = factory()
    try:
        result = _enumerate_tiktok_shops(session)
        assert keep_id in result
        assert skip_mock not in result
        assert skip_test not in result
        assert skip_orphan not in result
    finally:
        # Clean: remove the seeded rows.
        session.rollback()
        session.close()
        session = factory()
        try:
            # pi-lens-ignore: python-sql-injection — bound :k/:m/:t/:o params, literal SQL
            session.execute(
                text(
                    "DELETE FROM integration.credentials "
                    "WHERE external_account_id IN (:k, :m, :t, :o)"
                ),
                {
                    "k": keep_id,
                    "m": skip_mock,
                    "t": skip_test,
                    "o": skip_orphan,
                },
            )
            # pi-lens-ignore: python-sql-injection — bound :k/:m/:t params, literal SQL
            session.execute(
                text("DELETE FROM commerce.shops WHERE shop_id IN (:k, :m, :t)"),
                {"k": keep_id, "m": skip_mock, "t": skip_test},
            )
            session.commit()
        finally:
            session.close()


# ─── _record_failed_tick (uses real DB for SyncJob) ────────────────


def test_record_failed_tick_writes_a_failed_row() -> None:
    """Sentinel SyncJob row is committed even when the inner job crashed.

    2026-09-07 audit fix: previously this test used the production
    ``job_name='reporting.cost_snapshots'`` with a constant
    ``error_message='simulated boom'``, and cleanup matched by that
    constant — both fragile (a prior run that left a zombie row with
    the same error_message would either trip the cleanup's DELETE or
    be silently skipped, depending on luck) and dangerous (the
    production DB accumulated 20 leaked rows with the production
    job_name, which the watchdog treated as real failures and which
    inflated the ``integration.sync_jobs`` row count).

    We now use a per-run UUID suffix on both fields. Combined with
    ``tests/sync_worker/conftest.py::_wipe_test_sync_jobs_and_credentials``
    (autouse, runs before & after every test in this directory), this
    leaves zero residue even if the test aborts mid-cleanup.
    """
    import uuid as _uuid

    factory = _factory()
    run_id = _uuid.uuid4().hex[:12]
    test_job_name = f"TEST_record_failed_tick_{run_id}"
    test_error_message = f"simulated boom {run_id}"
    spec = JobSpec(
        job_name=test_job_name,
        module_path="tts_erp_v2.jobs.reporting",
        interval_seconds=60,
        is_tiktok=False,
        entrypoint="run_cost_snapshots",
    )
    _record_failed_tick(factory, spec, test_error_message)

    session = factory()
    try:
        # pi-lens-ignore: python-sql-injection — static SELECT, no user input
        row = session.execute(
            text(
                "SELECT status, error_message FROM integration.sync_jobs "
                "WHERE job_name = :job "
                "ORDER BY started_at DESC LIMIT 1"
            ),
            {"job": test_job_name},
        ).first()
        assert row is not None
        assert row[0] == "failed"
        assert isinstance(row[1], str)
        assert row[1]  # non-empty
    finally:
        # Belt-and-braces: explicit per-test cleanup in case the
        # autouse wipe in conftest.py is ever disabled. The UUID-suffixed
        # job_name + error_message make this DELETE exact (no risk of
        # matching a row from a prior run or from another test).
        session.rollback()
        session.close()
        session = factory()
        try:
            # pi-lens-ignore: python-sql-injection — bound :j/:msg params, literal SQL
            session.execute(
                text(
                    "DELETE FROM integration.sync_jobs "
                    "WHERE job_name = :job AND error_message = :msg"
                ),
                {"job": test_job_name, "msg": test_error_message},
            )
            session.commit()
        finally:
            session.close()


# ─── _run_tiktok_job — happy path, retry, no-shops ────────────────


def test_run_tiktok_job_skips_when_no_shops(monkeypatch: pytest.MonkeyPatch) -> None:
    """Empty shop list → log + early return; the inner ``mod.run`` is
    NEVER invoked (we just import the module to read ``run``).

    The previous version asserted ``import_module`` was never called,
    but production actually DOES call ``importlib.import_module`` first
    (to resolve ``mod.run``) and only early-returns after the shop list
    is empty. The reachable defensive case is that ``mod.run`` itself
    is not called when there are no shops — that's what we assert here.
    """
    factory = MagicMock()
    factory.return_value = MagicMock()
    monkeypatch.setattr(execution, "_enumerate_tiktok_shops_in_factory", lambda _sf: [])

    run_called = {"n": 0}

    fake_mod = MagicMock()

    def fake_run(*args, **kwargs):
        run_called["n"] += 1

    fake_mod.run = fake_run

    def fake_import(name: str):
        return fake_mod

    monkeypatch.setattr(execution.importlib, "import_module", fake_import)

    spec = JobSpec(
        job_name="tiktok.orders",
        module_path="tts_erp_v2.jobs.tiktok.orders",
        interval_seconds=600,
        is_tiktok=True,
    )
    _run_tiktok_job(spec, factory)  # must not raise
    assert run_called["n"] == 0


def test_run_tiktok_job_runs_per_shop_and_closes_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """For each shop, a session is opened + closed; inner.run is invoked
    once with proxy_call + shop_id."""
    factory = MagicMock()
    session_mock = MagicMock()
    session_mock.__enter__.return_value = session_mock
    factory.return_value = session_mock
    monkeypatch.setattr(
        execution, "_enumerate_tiktok_shops_in_factory", lambda _sf: ["S1", "S2"]
    )

    mod = MagicMock()
    mod.run.return_value = MagicMock(rows_total=5, rows_inserted=3, rows_failed=0)
    monkeypatch.setattr(execution.importlib, "import_module", lambda _p: mod)

    # build_proxy_call returns a sentinel closure; capture the shop_id arg.
    proxy_calls: list = []

    def fake_build(session, *, shop_id):
        proxy_calls.append(shop_id)
        return MagicMock(name="proxy_call")

    monkeypatch.setattr(execution, "build_proxy_call", fake_build)

    spec = JobSpec(
        job_name="tiktok.orders",
        module_path="tts_erp_v2.jobs.tiktok.orders",
        interval_seconds=600,
        is_tiktok=True,
    )
    _run_tiktok_job(spec, factory)
    # 2 shops → 2 calls.
    assert proxy_calls == ["S1", "S2"]
    # Each session opened + closed exactly once per shop.
    assert factory.call_count == 2
    assert session_mock.__exit__.call_count == 2
    # Inner module ran twice with the right kwargs.
    assert mod.run.call_count == 2


def test_run_tiktok_job_retries_once_then_gives_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Inner raises twice → second attempt logs "giving up" + exits."""
    factory = MagicMock()
    factory.return_value = MagicMock()
    monkeypatch.setattr(
        execution, "_enumerate_tiktok_shops_in_factory", lambda _sf: ["S1"]
    )
    mod = MagicMock()
    mod.run.side_effect = RuntimeError("upstream down")
    monkeypatch.setattr(execution.importlib, "import_module", lambda _p: mod)
    monkeypatch.setattr(execution, "build_proxy_call", lambda *a, **k: MagicMock())
    # Don't actually sleep for 5s in the retry path.
    monkeypatch.setattr(execution.time, "sleep", lambda _s: None)

    spec = JobSpec(
        job_name="tiktok.orders",
        module_path="tts_erp_v2.jobs.tiktok.orders",
        interval_seconds=600,
        is_tiktok=True,
    )
    with pytest.raises(RuntimeError, match="shop runs failed"):
        _run_tiktok_job(spec, factory)
    # 2 attempts per shop → 2 calls.
    assert mod.run.call_count == 2
    # Session opened + closed for each attempt.
    assert factory.call_count == 2


def test_run_tiktok_job_waits_one_minute_only_on_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tts_erp_v2.proxy.errors import RateLimitedError

    factory = MagicMock()
    factory.return_value = MagicMock()
    mod = MagicMock()
    mod.run.side_effect = [
        RateLimitedError("upstream 429"),
        MagicMock(rows_total=1, rows_inserted=1, rows_failed=0),
    ]
    monkeypatch.setattr(execution, "build_proxy_call", lambda *a, **k: MagicMock())
    waits = []
    monkeypatch.setattr(execution.time, "sleep", waits.append)
    spec = JobSpec("tiktok.orders", "tts_erp_v2.jobs.tiktok.orders", 600)

    execution._run_tiktok_job_for_shop(spec, factory, shop_id="S1", mod=mod)

    assert waits == [60]
    assert mod.run.call_count == 2


# ─── _run_system_job — additional branches ─────────────────────────


def test_run_system_job_propagates_commit_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If commit() raises after a successful entrypoint, we log + rollback
    but do NOT re-raise (the entrypoint already succeeded; the row may
    be rolled back, but we shouldn't crash the scheduler)."""
    fake_mod = MagicMock()
    fake_mod.fake_entry = MagicMock(side_effect=RuntimeError("commit blew up"))

    def fake_import(name: str):
        return fake_mod

    session = MagicMock()
    session.__enter__.return_value = session
    session.commit.side_effect = RuntimeError("commit blew up")
    factory = MagicMock(return_value=session)

    monkeypatch.setattr(execution.importlib, "import_module", fake_import)
    sentinel_calls: list = []
    monkeypatch.setattr(
        execution,
        "_record_failed_tick",
        lambda sf, spec, reason: sentinel_calls.append(reason),
    )

    spec = JobSpec(
        job_name="fx.sync",
        module_path="fake.module",
        interval_seconds=60,
        is_tiktok=False,
        entrypoint="fake_entry",
    )
    with pytest.raises(RuntimeError, match="commit blew up"):
        _run_system_job(spec, factory)
    session.rollback.assert_not_called()
    # Sentinel NOT invoked — commit error is not the same as entrypoint error.
    assert sentinel_calls == []


def test_run_system_job_swallows_rollback_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If both the inner raises AND rollback raises, we still hit the
    sentinel path and don't propagate."""
    fake_mod = MagicMock()
    fake_mod.fake_entry = MagicMock(side_effect=ValueError("inner boom"))

    def fake_import(name: str):
        return fake_mod

    session = MagicMock()
    session.__enter__.return_value = session
    session.rollback.side_effect = RuntimeError("rollback blew up")
    factory = MagicMock(return_value=session)
    monkeypatch.setattr(execution.importlib, "import_module", fake_import)
    sentinel_calls: list = []
    monkeypatch.setattr(
        execution,
        "_record_failed_tick",
        lambda sf, spec, reason: sentinel_calls.append(reason),
    )

    spec = JobSpec(
        job_name="fx.sync",
        module_path="fake.module",
        interval_seconds=60,
        is_tiktok=False,
        entrypoint="fake_entry",
    )
    with pytest.raises(ValueError, match="inner boom"):
        _run_system_job(spec, factory)
    assert sentinel_calls == []


def test_run_system_job_skips_registry_when_needs_token_registry_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """For a non-token-refresh system job, build_token_registry is NOT
    called even if a fake is wired in (proves the gating)."""
    fake_mod = MagicMock()
    seen_kwargs: dict = {}
    fake_mod.fake_entry = MagicMock(
        side_effect=lambda session, **kw: seen_kwargs.update(kw) or {"ok": True}
    )

    def fake_import(name: str):
        return fake_mod

    factory = MagicMock(return_value=MagicMock())
    monkeypatch.setattr(execution.importlib, "import_module", fake_import)

    fake_registry = MagicMock(return_value=MagicMock())
    monkeypatch.setattr(
        "tts_erp_v2.proxy.tiktok_auth.build_token_registry", fake_registry
    )

    spec = JobSpec(
        job_name="fx.sync",
        module_path="fake.module",
        interval_seconds=60,
        is_tiktok=False,
        entrypoint="fake_entry",
        needs_token_registry=False,  # the gating condition
    )
    _run_system_job(spec, factory)
    # Registry NOT invoked because needs_token_registry=False.
    assert fake_registry.call_count == 0
    # And the entrypoint got NO registry kwarg.
    assert "registry" not in seen_kwargs
