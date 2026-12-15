"""Tests for tts_erp_v2.jobs.token_refresh.sync_token_refresh.

Verifies:
* Empty credentials → counters zero, no issues.
* Credentials already-fresh (expires_at far future) → not in due list,
  refresher not called.
* Credentials expiring soon → refresher invoked, row updated.
* Per-row refresh failure → issue counter increments; other rows continue.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from tests._job_invocation import invoke_seeded_job
from tts_erp_v2.db.models.integration import Credentials, SyncJob
from tts_erp_v2.jobs.token_refresh import JOB_NAME, sync_token_refresh

pytestmark = [pytest.mark.domain_token_refresh, pytest.mark.layer_integration]


def _wipe_credentials(session) -> None:
    """Delete all credentials so the test sees a clean slate.

    The outer-transaction rollback in ``db_session`` fixture restores
    production state at teardown — this DELETE is never durable.
    """
    session.execute(text("DELETE FROM integration.credentials"))
    session.commit()  # release savepoint so subsequent SELECTs see the wipe


def _make_credentials(
    session, *, expires_at: datetime | None, provider: str = "tiktok"
) -> Credentials:
    """Insert a Credentials row via the production encryption path
    so refresh_if_needed can decrypt it.
    """
    from tts_erp_v2.proxy.token_service import upsert_credentials

    return upsert_credentials(
        session,
        provider=provider,
        external_account_id=f"TEST_TT_TOKEN_{id(expires_at)}_{provider}",
        plaintext_access_token="seed_access",
        plaintext_refresh_token="seed_refresh",
        plaintext_shop_cipher=None,
        expires_at=expires_at,
    )


class _FakeRefresher:
    """RefresherRegistry stand-in: returns a refresh fn that records
    each call. Supports a sequence of responses via ``responses`` keyed
    by external_account_id, or a single ``default`` response."""

    def __init__(
        self, default: dict | None = None, *, raise_exc: Exception | None = None
    ) -> None:
        self.default = default or {
            "access_token": "new",
            "expires_at": datetime.now(UTC) + timedelta(days=30),
        }
        self.responses: dict[str, dict] = {}
        self.raise_exc = raise_exc
        self.calls: list[str] = []

    def __call__(self, provider: str, external_account_id: str):
        def refresher(view) -> dict:
            eid = view.external_account_id
            self.calls.append(eid)
            if self.raise_exc is not None:
                raise self.raise_exc
            return self.responses.get(eid, self.default)

        return refresher


def test_no_credentials_is_noop(db_session) -> None:
    _wipe_credentials(db_session)
    reg = _FakeRefresher()
    result = invoke_seeded_job(sync_token_refresh, db_session, registry=reg)
    assert result["scanned"] == 0
    assert result["refreshed"] == 0
    assert result["skipped"] == 0
    assert reg.calls == []


def test_already_fresh_skips_refresher(db_session) -> None:
    """expires_at far in the future → outside the refresh window →
    the row is not in the due list, so the refresher is never wired."""
    _wipe_credentials(db_session)
    far_future = datetime.now(UTC) + timedelta(days=30)
    _make_credentials(db_session, expires_at=far_future)
    reg = _FakeRefresher()
    result = invoke_seeded_job(sync_token_refresh, db_session, registry=reg)
    assert result["scanned"] == 0
    assert result["refreshed"] == 0
    assert reg.calls == []


def test_expiring_soon_invokes_refresher(db_session) -> None:
    """expires_at within the default REFRESH_WINDOW → due → refresher called."""
    near_future = datetime.now(UTC) + timedelta(seconds=30)
    cred = _make_credentials(db_session, expires_at=near_future)
    new_expires = datetime.now(UTC) + timedelta(days=30)
    reg = _FakeRefresher(
        default={
            "access_token": "new_access",
            "refresh_token": "new_refresh",
            "expires_at": new_expires,
        }
    )
    result = invoke_seeded_job(sync_token_refresh, db_session, registry=reg)
    assert result["scanned"] >= 1
    assert result["refreshed"] >= 1
    assert reg.calls == [cred.external_account_id]


def test_refresher_failure_increments_issues(db_session) -> None:
    """Refresher raises → counted as 'issue', other rows continue."""
    near_future = datetime.now(UTC) + timedelta(seconds=30)
    _make_credentials(db_session, expires_at=near_future)
    _make_credentials(db_session, expires_at=near_future, provider="miaoshou")
    reg = _FakeRefresher(raise_exc=RuntimeError("upstream 5xx"))
    result = invoke_seeded_job(sync_token_refresh, db_session, registry=reg)
    assert result["scanned"] >= 1
    # The refresher was called and raised; at least one issue was recorded.
    assert result["issues"] >= 1
    assert result["refreshed"] == 0


def test_sync_job_row_recorded(db_session) -> None:
    """After sync_token_refresh returns, a sync_jobs row should exist."""
    near_future = datetime.now(UTC) + timedelta(seconds=30)
    _make_credentials(db_session, expires_at=near_future)
    reg = _FakeRefresher()
    invoke_seeded_job(sync_token_refresh, db_session, registry=reg)
    jobs = db_session.execute(select(SyncJob)).scalars().all()
    assert len(jobs) >= 1
    assert any(j.job_name == JOB_NAME for j in jobs)


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("ok", "succeeded"),
        ("preflight", "failed"),
        ("dns", "failed"),
        ("refused", "failed"),
        ("lost", "needs_review"),
        ("commit", "needs_review"),
    ],
)
def test_refresh_queue_outcomes(db_session, monkeypatch, case, expected):
    import socket

    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import sessionmaker

    from tts_erp_v2.proxy import tiktok_auth, token_service
    from tts_erp_v2.proxy.errors import SigningError
    from tts_erp_v2.sync_worker import queue

    _wipe_credentials(db_session)
    _make_credentials(db_session, expires_at=datetime.now(UTC) - timedelta(hours=1))
    db_session.commit()
    factory = sessionmaker(
        bind=db_session.connection(), join_transaction_mode="create_savepoint"
    )
    secret = "TEST_sensitive"
    failure = {"lost": TimeoutError(secret), "preflight": SigningError(secret), "dns":socket.gaierror(secret),"refused":ConnectionRefusedError(secret)}.get(
        case
    )
    registry = _FakeRefresher(raise_exc=failure)
    monkeypatch.setattr(tiktok_auth, "build_token_registry", lambda **kwargs: registry)
    if case == "commit":

        def broken(*args, **kwargs):
            raise OperationalError("TEST", {}, RuntimeError(secret))

        monkeypatch.setattr(token_service, "upsert_credentials", broken)
    monkeypatch.setattr(
        queue.subprocess,
        "run",
        lambda cmd, check: queue.execute(factory, int(cmd[-1]), cmd[-2]),
    )
    rid = queue.submit(factory, JOB_NAME, "scheduled")
    queue.dispatch(factory, JOB_NAME)
    with factory() as s:
        assert (
            s.scalar(
                text("select status from integration.sync_runs where id=:id"),
                {"id": rid},
            )
            == expected
        )
        audit = s.scalars(
            select(SyncJob).where(SyncJob.extra["queue_run_id"].as_string() == str(rid))
        ).one()
        assert audit.extra["queue_attempt"] == 1
        assert secret not in str((audit.extra, audit.error_message))
        assert audit.status == ("succeeded" if case == "ok" else "failed")
        assert audit.extra["refreshed"] == int(case == "ok")
    if expected == "needs_review":
        with pytest.raises(queue.Busy):
            queue.submit(factory, JOB_NAME, "scheduled")
    assert len(registry.calls) == 1
