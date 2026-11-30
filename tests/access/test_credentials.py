"""Conditional last_used_at updates on API-key credential lookup."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from tts_erp_v2.access._credentials import (
    _LAST_USED_THROTTLE_UPDATE,
    _db_lookup,
    authenticate_hash,
    clear_credential_cache,
    hash_key,
)
from tts_erp_v2.access._types import Role
from tts_erp_v2.db.models.security import ApiKey

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]

_PLAINTEXT = "TEST_api_keys_last_used_throttle_key"
_KEY_NAME = "TEST_api_keys_last_used_throttle"


@pytest.fixture()
def api_key_hash(db_engine) -> Iterator[str]:
    key_hash = hash_key(_PLAINTEXT)
    clear_credential_cache()
    with Session(db_engine) as session:
        session.execute(delete(ApiKey).where(ApiKey.key_hash == key_hash))
        session.add(
            ApiKey(
                key_hash=key_hash,
                key_prefix=_PLAINTEXT[:16],
                name=_KEY_NAME,
                role="readonly",
                status="active",
            )
        )
        session.commit()
    yield key_hash
    with Session(db_engine) as session:
        session.execute(delete(ApiKey).where(ApiKey.key_hash == key_hash))
        session.commit()
    clear_credential_cache()


def _timestamps(db_engine, key_hash: str) -> tuple[datetime | None, datetime]:
    with Session(db_engine) as session:
        row = session.execute(
            select(ApiKey).where(ApiKey.key_hash == key_hash)
        ).scalar_one()
        return row.last_used_at, row.updated_at


def _set_last_used(db_engine, key_hash: str, last_used_at: datetime | None) -> None:
    with Session(db_engine) as session:
        row = session.execute(
            select(ApiKey).where(ApiKey.key_hash == key_hash)
        ).scalar_one()
        row.last_used_at = last_used_at
        if last_used_at is not None:
            row.updated_at = last_used_at
        session.commit()


def test_lookup_updates_when_last_used_at_is_null(db_engine, api_key_hash: str) -> None:
    last_used, updated_before = _timestamps(db_engine, api_key_hash)
    assert last_used is None

    credential = _db_lookup(api_key_hash)

    assert credential is not None
    assert credential.role is Role.READONLY
    last_used, updated_after = _timestamps(db_engine, api_key_hash)
    assert last_used is not None
    assert updated_after > updated_before
    assert last_used >= updated_before


def test_lookup_updates_when_last_used_at_is_older_than_one_hour(
    db_engine, api_key_hash: str
) -> None:
    stale = datetime.now(UTC) - timedelta(hours=1, minutes=1)
    _set_last_used(db_engine, api_key_hash, stale)

    credential = _db_lookup(api_key_hash)

    assert credential is not None
    last_used, _updated = _timestamps(db_engine, api_key_hash)
    assert last_used is not None
    assert last_used > stale


def test_lookup_does_not_update_within_one_hour(
    db_engine, api_key_hash: str
) -> None:
    recent = datetime.now(UTC) - timedelta(minutes=30)
    _set_last_used(db_engine, api_key_hash, recent)
    before_used, before_updated = _timestamps(db_engine, api_key_hash)
    assert before_used is not None

    credential = _db_lookup(api_key_hash)

    assert credential is not None
    after_used, after_updated = _timestamps(db_engine, api_key_hash)
    assert after_used == before_used
    assert after_updated == before_updated


def test_lookup_skips_locked_row_and_still_authenticates(
    db_engine, api_key_hash: str
) -> None:
    with db_engine.connect() as lock_conn, lock_conn.begin():
        locked = lock_conn.execute(
            text(
                "SELECT id FROM security.api_keys "
                "WHERE key_hash = :key_hash FOR UPDATE"
            ),
            {"key_hash": api_key_hash},
        ).first()
        assert locked is not None

        started = time.monotonic()
        credential = authenticate_hash(api_key_hash)
        elapsed = time.monotonic() - started

        last_used, _updated = _timestamps(db_engine, api_key_hash)

    assert credential is not None
    assert credential.role is Role.READONLY
    assert elapsed < 1.0
    assert last_used is None


def test_lookup_succeeds_when_last_used_update_fails(
    db_engine, api_key_hash: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_execute = Session.execute

    def _boom(self, statement, *args, **kwargs):
        if statement is _LAST_USED_THROTTLE_UPDATE:
            raise RuntimeError("TEST last_used update failed")
        return original_execute(self, statement, *args, **kwargs)

    monkeypatch.setattr(Session, "execute", _boom)

    credential = _db_lookup(api_key_hash)

    assert credential is not None
    assert credential.role is Role.READONLY
    last_used, _updated = _timestamps(db_engine, api_key_hash)
    assert last_used is None
