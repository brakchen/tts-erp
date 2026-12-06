"""Unit tests for the DBAPI connect retry in ``tts_erp_v2.db.base``.

The production failure mode these cover is a transient reset during
``psycopg.connect`` (new connection establishment), not a stale pooled
connection. ``pool_pre_ping`` stays off because every ``Session.begin()``
checks a connection out and the production RTT is ~129 ms.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import event

from tts_erp_v2.db import base

pytestmark = pytest.mark.layer_unit


class _FakeOperationalError(Exception):
    """Stands in for ``psycopg.OperationalError``."""


_CONNECT_RESULT: Any = object()


def _fake_dialect(failures: int, *, result: Any = _CONNECT_RESULT):
    calls: list[dict[str, Any]] = []

    def connect(*cargs: Any, **cparams: Any) -> Any:
        calls.append(cparams)
        if len(calls) <= failures:
            raise _FakeOperationalError(f"connect failed {len(calls)}")
        return result

    dialect = SimpleNamespace(
        dbapi=SimpleNamespace(
            connect=connect,
            OperationalError=_FakeOperationalError,
        )
    )
    return dialect, calls, result


def test_connect_retries_twice_then_returns_connection(monkeypatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(base.time, "sleep", sleeps.append)
    dialect, calls, result = _fake_dialect(failures=2)

    connection = base._connect_with_retry(dialect, None, [], {"host": "db"})

    assert connection is result
    assert len(calls) == 3
    assert calls[0] == {"host": "db"}
    assert sleeps == list(base.CONNECT_BACKOFF_S)


def test_connect_raises_last_error_after_all_attempts(monkeypatch) -> None:
    monkeypatch.setattr(base.time, "sleep", lambda _delay: None)
    dialect, calls, _ = _fake_dialect(failures=base.CONNECT_ATTEMPTS)

    with pytest.raises(_FakeOperationalError, match="connect failed 3"):
        base._connect_with_retry(dialect, None, [], {})

    assert len(calls) == base.CONNECT_ATTEMPTS


def test_get_engine_wires_connect_retry_and_args(monkeypatch) -> None:
    """Engine creation must register the retry and pass the libpq options."""
    captured: dict[str, Any] = {}
    real_create_engine = base.create_engine

    def fake_create_engine(*args: Any, **kwargs: Any):
        captured.update(kwargs)
        return real_create_engine(*args, **kwargs)

    monkeypatch.setattr(base, "create_engine", fake_create_engine)
    # Keep the module cache isolated; monkeypatch restores the shared engine
    # afterwards so other tests keep using their real pool.
    monkeypatch.setattr(base, "_engine", None)
    monkeypatch.setattr(base, "_SessionLocal", None)

    engine = base.get_engine("postgresql+psycopg://u:p@127.0.0.1:1/db")

    assert event.contains(engine, "do_connect", base._connect_with_retry)
    assert captured["pool_pre_ping"] is False
    assert captured["connect_args"] == {
        "connect_timeout": base.CONNECT_TIMEOUT_S,
        **base.CONNECT_KEEPALIVE_ARGS,
    }
