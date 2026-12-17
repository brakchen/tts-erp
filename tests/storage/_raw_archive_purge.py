"""清理确认、护栏与热窗口用例。"""


from __future__ import annotations


from datetime import UTC, date, datetime

import pytest

from tts_erp_v2.jobs import raw_cold_archive as job
from tts_erp_v2.storage.raw_archive import (
    PurgeNotConfirmedError,
    archive_tables,
    assert_purge_confirmed,
    purge_tables,
)


from tests.storage._raw_archive_support import FakeRepo, FakeStore, _payload_row, _seed


# ── purge confirmation and guards ────────────────────────────────────


def test_purge_without_confirmation_raises_and_does_not_null() -> None:
    repo = FakeRepo()
    store = FakeStore()
    with pytest.raises(PurgeNotConfirmedError):
        purge_tables(
            object(),
            store=store,
            repo=repo,
            confirm=False,
            confirm_phrase="",
            allow_env="",
        )
    assert repo.nulled == []


def test_purge_requires_phrase_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(PurgeNotConfirmedError):
        assert_purge_confirmed(confirm=True, confirm_phrase="PURGE_HOT_PAYLOADS", allow_env="")
    with pytest.raises(PurgeNotConfirmedError):
        assert_purge_confirmed(confirm=True, confirm_phrase="wrong", allow_env="CONFIRM")
    assert_purge_confirmed(
        confirm=True, confirm_phrase="PURGE_HOT_PAYLOADS", allow_env="CONFIRM"
    )


def test_purge_skips_rows_still_inside_heat_window() -> None:
    repo = FakeRepo()
    store = FakeStore()
    now = datetime(2026, 8, 20, tzinfo=UTC)
    # intercept window is 7 days; 3 days ago must not purge.
    when = date(2026, 8, 17)
    row = _payload_row(
        "intercepted_requests",
        11,
        when,
        {"request_headers": {"h": 1}, "request_body": {}, "response_headers": {}, "response_body": {}},
        heat_instant=datetime(2026, 8, 17, tzinfo=UTC),
    )
    _seed(repo, "intercepted_requests", row)
    assert archive_tables(object(), store=store, repo=repo, tables=["intercepted_requests"])["rows_inserted"] == 1
    result = purge_tables(
        object(),
        store=store,
        repo=repo,
        tables=["intercepted_requests"],
        now=now,
        confirm=True,
        confirm_phrase="PURGE_HOT_PAYLOADS",
        allow_env="CONFIRM",
    )
    assert result["rows_inserted"] == 0
    assert repo.nulled == []


def test_purge_skips_checksum_mismatch() -> None:
    repo = FakeRepo()
    store = FakeStore()
    now = datetime(2026, 9, 20, tzinfo=UTC)
    when = date(2026, 8, 1)
    row = _payload_row(
        "raw_records",
        12,
        when,
        {"payload": {"ok": True}},
        heat_instant=datetime(2026, 8, 1, tzinfo=UTC),
    )
    _seed(repo, "raw_records", row)
    archive_tables(object(), store=store, repo=repo, tables=["raw_records"])
    # Tamper with the hot payload after upload.
    repo.payloads["raw_records"][12] = _payload_row(
        "raw_records",
        12,
        when,
        {"payload": {"ok": False}},
        heat_instant=datetime(2026, 8, 1, tzinfo=UTC),
    )
    result = purge_tables(
        object(),
        store=store,
        repo=repo,
        tables=["raw_records"],
        now=now,
        confirm=True,
        confirm_phrase="PURGE_HOT_PAYLOADS",
        allow_env="CONFIRM",
    )
    assert result["rows_inserted"] == 0
    assert repo.nulled == []


def test_purge_nulls_only_when_pointer_hash_and_window_pass() -> None:
    repo = FakeRepo()
    store = FakeStore()
    now = datetime(2026, 9, 20, tzinfo=UTC)
    when = date(2026, 8, 1)
    payload = {"hello": "world"}
    from tts_erp_v2.storage.raw_archive import payload_column_hash

    row = _payload_row(
        "package_raw_records",
        13,
        when,
        {"payload": payload},
        payload_hash=payload_column_hash(payload),
        heat_instant=datetime(2026, 8, 1, tzinfo=UTC),
    )
    _seed(repo, "package_raw_records", row)
    archive_tables(object(), store=store, repo=repo, tables=["package_raw_records"])
    result = purge_tables(
        object(),
        store=store,
        repo=repo,
        tables=["package_raw_records"],
        now=now,
        confirm=True,
        confirm_phrase="PURGE_HOT_PAYLOADS",
        allow_env="CONFIRM",
    )
    assert result["rows_inserted"] == 1
    assert repo.nulled == [("package_raw_records", 13)]


def test_run_scheduled_never_calls_purge(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_run_job(session, *, job_name):
        class _Job:
            rows_total = 0
            rows_inserted = 0
            rows_failed = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        assert job_name == job.JOB_NAME
        return _Job()

    def fake_archive(*args, **kwargs):
        calls.append("archive")
        return {"rows_total": 0, "rows_inserted": 0, "rows_failed": 0}

    def fake_purge(*args, **kwargs):
        calls.append("purge")
        raise AssertionError("scheduled path must not purge")

    monkeypatch.setattr(job, "run_job", fake_run_job)
    monkeypatch.setattr(job, "archive_tables", fake_archive)
    monkeypatch.setattr(job, "purge_tables", fake_purge)
    monkeypatch.setattr(job, "MinioRawArchiveStore", type("S", (), {"from_env": staticmethod(lambda: FakeStore())}))

    result = job.run_scheduled(object())
    assert result["rows_total"] == 0
    assert calls == ["archive"]
