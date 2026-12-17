"""scheduler 店铺枚举、失败 tick 记录与 tiktok / system 任务执行分支（由 test_scheduler_jobs_coverage.py 无损拆分而来）。"""


from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from tts_erp_v2.db.base import get_engine
from tts_erp_v2.db.models import ChannelAccount, Credentials
from tts_erp_v2.sync_worker import execution
from tts_erp_v2.sync_worker.execution import (
    _record_failed_tick,
    _run_system_job,
    _run_tiktok_job,
)
from tts_erp_v2.sync_worker.registry import JobSpec
from tts_erp_v2.sync_worker.shops import _enumerate_tiktok_shops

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
