"""Clear committed sync-worker fixtures between tests in the isolated test clone."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import text

# pi-lens-ignore: python-sql-injection — literal SQL, bound LIKE param only
_WIPE_SYNC_JOBS = text("DELETE FROM integration.sync_jobs WHERE job_name LIKE 'TEST_%'")
# pi-lens-ignore: python-sql-injection — literal SQL, bound LIKE param only
_WIPE_CREDENTIALS_SQL = text(
    "DELETE FROM integration.credentials WHERE external_account_id LIKE 'TEST_%'"
)


def _wipe(db_engine) -> None:
    """Run both wipe statements on a fresh autocommit connection.

    Uses ``engine.begin()`` (NOT the per-test ``db_session`` savepoint)
    so the wipe is visible to *other* connections that may be reading
    between the test commit and the next test's setup — e.g. the
    watchdog if it happens to run during the test suite.
    """
    with db_engine.begin() as conn:
        conn.execute(_WIPE_SYNC_JOBS)
        conn.execute(_WIPE_CREDENTIALS_SQL)


@pytest.fixture(autouse=True)
def _wipe_test_sync_jobs_and_credentials(db_engine) -> Iterator[None]:
    """Wipe TEST_-prefixed sync_jobs + credentials before & after every test.

    Ordering: setup-wipe runs BEFORE the test body (so a leaked row from
    a prior aborted run cannot pollute this test's reads); teardown-wipe
    runs AFTER (so even an exception mid-test cannot leak rows out of
    this test). Engine is the per-test ``db_engine`` fixture from
    ``tests/conftest.py`` so the wipe shares connection-pool lifecycle
    with the rest of the test.
    """
    _wipe(db_engine)
    yield
    _wipe(db_engine)
