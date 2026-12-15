"""TDD tests for jobs.tiktok.spu_image_mirror — mirror TikTok CDN main
image URLs into local MinIO.

Design (user-approved, minimal):
* Storage = ONE column ``products_spu.mirror_object_key`` (no status
  state machine, no multi-row history, no separate source-hash column).
* Dedupe: object key embeds ``sha1(main_image_url)[:16]`` so the key
  itself IS the dedupe — unchanged URL → key matches → skipped; changed
  URL → key differs → re-download + re-put + UPDATE the column.
* Failure → SyncIssue; column keeps its old value; next run retries.
"""

from __future__ import annotations

import io

import pytest
from sqlalchemy import select

from tests._job_invocation import invoke_seeded_job
from tts_erp_v2.db.models import (
    ChannelAccount,
    ChannelProduct,
    Credentials,
    SyncIssue,
    SyncJob,
)
from tts_erp_v2.jobs.tiktok import spu_image_mirror as mirror
from tts_erp_v2.sync_worker.job_runner import run_with_sync_job

pytestmark = [pytest.mark.domain_commerce, pytest.mark.layer_integration]

URL_A = "https://p16.example.com/tos-aaa/orig-a.jpeg?x=1"
URL_B = "https://p16.example.com/tos-aaa/orig-b.jpeg?x=1"


def _make_account(session) -> ChannelAccount:
    cred = Credentials(
        provider="tiktok",
        external_account_id="TEST_TT_MIRROR_SHOP",
        ciphertext=b"\x00" * 32,
    )
    session.add(cred)
    session.flush()
    acct = ChannelAccount(
        platform="tiktok",
        shop_id="TEST_TT_MIRROR_SHOP",
        credential_id=cred.id,
        status="active",
    )
    session.add(acct)
    session.flush()
    return acct


def _make_spu(session, *, account: ChannelAccount, spu_id: str, url: str | None) -> int:
    spu = ChannelProduct(
        shop_pk=account.id,
        spu_id=spu_id,
        title=f"TEST {spu_id}",
        status="ACTIVATE",
        main_image_url=url,
    )
    session.add(spu)
    session.flush()
    return spu.id


def _mirror_key_of(session, spu_pk: int) -> str | None:
    return session.execute(
        select(ChannelProduct.mirror_object_key).where(ChannelProduct.id == spu_pk)
    ).scalar_one()


class FakeDownloader:
    """Deterministic bytes; records requested URLs; can fail one URL."""

    def __init__(self, *, fail_url: str | None = None):
        self.calls: list[str] = []
        self.fail_url = fail_url

    def __call__(self, url: str) -> tuple[bytes, str]:
        self.calls.append(url)
        if self.fail_url and url == self.fail_url:
            raise RuntimeError(f"download failed for {url}")
        return b"\xff\xd8\xff" + url.encode()[:16], "image/jpeg"


class FakeMinio:
    def __init__(self):
        self.puts: list[tuple[str, bytes, str]] = []
        self.bucket_ensured = False

    def stat(self, object_key):
        from tts_erp_v2.storage.minio_client import ObjectNotFound

        for key, data, content_type in self.puts:
            if key == object_key:
                return {"size": len(data), "content_type": content_type}
        raise ObjectNotFound(object_key)

    def put_bytes(self, object_key: str, data: bytes, content_type: str) -> None:
        self.puts.append((object_key, data, content_type))

    def ensure_bucket(self) -> None:
        self.bucket_ensured = True


def test_object_key_embeds_url_hash() -> None:
    """mirror/<spu>/<sha1(url)[:16]>.jpg — URL change → key change."""
    k1 = mirror._object_key_for(spu_pk=42, url=URL_A)
    k2 = mirror._object_key_for(spu_pk=42, url=URL_B)
    k3 = mirror._object_key_for(spu_pk=43, url=URL_A)
    assert k1.startswith("mirror/42/")
    assert k1.endswith(".jpg")
    assert k1 != k2, "URL change must change the key (that IS the dedupe)"
    assert k1 != k3, "different SPU must not collide"
    assert mirror._object_key_for(spu_pk=42, url=URL_A) == k1, "deterministic"


def test_default_downloader_streams_without_accessing_response_content(monkeypatch) -> None:
    import httpx

    class Response:
        def __init__(self):
            self.headers = {"content-type": "image/jpeg"}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def raise_for_status(self):
            pass

        def iter_bytes(self, *, chunk_size):
            assert chunk_size <= 64 * 1024
            yield b"a" * chunk_size
            yield b"b" * 3

        @property
        def content(self):
            raise AssertionError("response.content would buffer the whole image")

    class Client:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def stream(self, method, url):
            assert (method, url) == ("GET", URL_A)
            return Response()

    monkeypatch.setattr(httpx, "Client", Client)
    stream, length, content_type = mirror._default_downloader()(URL_A)
    try:
        assert length == 64 * 1024 + 3
        assert content_type == "image/jpeg"
        assert stream.read() == b"a" * (64 * 1024) + b"b" * 3
    finally:
        stream.close()


def test_spu_scan_uses_bounded_keyset_pages(db_session) -> None:
    account = _make_account(db_session)
    for index in range(mirror.SCAN_BATCH_SIZE + 1):
        _make_spu(
            db_session, account=account, spu_id=f"TEST_PAGE_{index}", url=URL_A
        )
    db_session.flush()

    first = mirror._next_spu_batch(db_session, 0)
    second = mirror._next_spu_batch(db_session, first[-1].id)
    assert len(first) == mirror.SCAN_BATCH_SIZE
    assert len(second) == 1
    assert first[-1].id < second[0].id


def test_stream_upload_closes_downloaded_file(db_session) -> None:
    account = _make_account(db_session)
    spu_pk = _make_spu(db_session, account=account, spu_id="STREAM", url=URL_A)
    stream = io.BytesIO(b"image")

    class StreamMinio(FakeMinio):
        def put_stream(self, key, body, length, content_type):
            assert length == 5
            assert body.read() == b"image"
            self.puts.append((key, b"image", content_type))

    minio = StreamMinio()
    result = invoke_seeded_job(
        mirror.run,
        db_session,
        downloader=lambda _url: (stream, 5, "image/jpeg"),
        minio=minio,
        spu_pks=[spu_pk],
    )
    assert result.rows_inserted == 1
    assert stream.closed
    assert len(minio.puts) == 1


def test_first_mirror_sets_column_and_puts(db_session) -> None:
    account = _make_account(db_session)
    spu_pk = _make_spu(db_session, account=account, spu_id="SPU1", url=URL_A)
    dl = FakeDownloader()
    m = FakeMinio()

    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name=mirror.JOB_NAME,
        inner=mirror.run,
        inner_kwargs={"downloader": dl, "minio": m, "spu_pks": [spu_pk]},
    )
    assert result.rows_total == 1
    assert result.rows_inserted == 1
    assert dl.calls == [URL_A]
    assert len(m.puts) == 1
    assert m.bucket_ensured

    key = m.puts[0][0]
    assert _mirror_key_of(db_session, spu_pk) == key
    # content-type sniffed from the URL (jpeg).
    assert m.puts[0][2] == "image/jpeg"


def test_unchanged_url_is_skipped(db_session) -> None:
    account = _make_account(db_session)
    spu_pk = _make_spu(db_session, account=account, spu_id="SPU1", url=URL_A)
    dl = FakeDownloader()
    m = FakeMinio()
    invoke_seeded_job(mirror.run, db_session, downloader=dl, minio=m, spu_pks=[spu_pk])
    db_session.commit()
    assert len(m.puts) == 1

    # Same URL → derived key matches the stored column → no re-download.
    dl2 = FakeDownloader()
    m2 = FakeMinio()
    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name=mirror.JOB_NAME,
        inner=mirror.run,
        inner_kwargs={"downloader": dl2, "minio": m2, "spu_pks": [spu_pk]},
    )
    assert result.rows_total == 1
    assert result.rows_inserted == 0
    assert dl2.calls == []
    assert m2.puts == []


def test_changed_url_remirrors_and_updates_column(db_session) -> None:
    account = _make_account(db_session)
    spu_pk = _make_spu(db_session, account=account, spu_id="SPU1", url=URL_A)
    dl = FakeDownloader()
    m = FakeMinio()
    invoke_seeded_job(mirror.run, db_session, downloader=dl, minio=m, spu_pks=[spu_pk])
    db_session.commit()
    old_key = m.puts[0][0]

    # URL changes on the upstream product → new derived key.
    spu = db_session.execute(
        select(ChannelProduct).where(ChannelProduct.id == spu_pk)
    ).scalar_one()
    spu.main_image_url = URL_B
    db_session.commit()

    dl2 = FakeDownloader()
    m2 = FakeMinio()
    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name=mirror.JOB_NAME,
        inner=mirror.run,
        inner_kwargs={"downloader": dl2, "minio": m2, "spu_pks": [spu_pk]},
    )
    assert result.rows_inserted == 1
    assert dl2.calls == [URL_B]
    new_key = m2.puts[0][0]
    assert new_key != old_key
    # Column now points at the new mirror (single value, no history rows).
    assert _mirror_key_of(db_session, spu_pk) == new_key


def test_failure_writes_sync_issue_keeps_old_value(db_session) -> None:
    account = _make_account(db_session)
    spu_ok = _make_spu(db_session, account=account, spu_id="OK", url=URL_A)
    spu_bad = _make_spu(db_session, account=account, spu_id="BAD", url=URL_B)
    dl = FakeDownloader(fail_url=URL_B)
    m = FakeMinio()

    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name=mirror.JOB_NAME,
        inner=mirror.run,
        inner_kwargs={
            "downloader": dl,
            "minio": m,
            "spu_pks": [spu_ok, spu_bad],
        },
    )
    assert result.rows_total == 2
    assert result.rows_inserted == 1  # good SPU mirrored
    assert result.rows_failed == 1  # bad SPU failed
    assert len(m.puts) == 1
    assert _mirror_key_of(db_session, spu_ok) is not None
    assert _mirror_key_of(db_session, spu_bad) is None  # column stays NULL

    issues = db_session.execute(
        select(SyncIssue).where(
            SyncIssue.job_name == mirror.JOB_NAME,
            SyncIssue.issue_type == "MIRROR_DOWNLOAD_FAILED",
        )
    ).scalars().all()
    assert len(issues) == 1
    assert issues[0].external_id == "BAD"


def test_spu_without_main_image_is_skipped(db_session) -> None:
    account = _make_account(db_session)
    spu_pk = _make_spu(db_session, account=account, spu_id="NOIMG", url=None)
    dl = FakeDownloader()
    m = FakeMinio()
    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name=mirror.JOB_NAME,
        inner=mirror.run,
        inner_kwargs={"downloader": dl, "minio": m, "spu_pks": [spu_pk]},
    )
    assert result.rows_total == 0
    assert dl.calls == []
    assert m.puts == []


def test_run_scheduled_writes_sync_jobs_row(db_session) -> None:
    """Scheduler entrypoint leaves a durable sync_jobs run record.

    Mirrors the miaoshou.* / reporting.* system-job convention: the job
    body runs inside run_job, so operators can see every tick (status +
    counters) instead of only a bare scheduler commit. The scheduled
    path does a full-DB scan by design, so we mock ``run`` itself and
    assert the lifecycle wrapper behaviour, not real mirroring.
    """
    import tts_erp_v2.jobs.tiktok.spu_image_mirror as mirror_mod
    from tts_erp_v2.sync_worker.job_runner import JobResult as _JR

    calls = []
    real_run = mirror_mod.run

    def _fake_run(session):
        calls.append(session)
        return _JR(rows_total=7, rows_inserted=5, rows_failed=2)

    mirror_mod.run = _fake_run
    try:
        out = invoke_seeded_job(mirror.run_scheduled, db_session)
    finally:
        mirror_mod.run = real_run
    assert out == {"rows_total": 7, "rows_inserted": 5, "rows_failed": 2}
    assert len(calls) == 1

    rows = db_session.execute(
        select(SyncJob)
        .where(SyncJob.job_name == mirror.JOB_NAME)
        .order_by(SyncJob.id.desc())
        .limit(1)
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].status == "succeeded"
    assert rows[0].rows_total == 7
    assert rows[0].rows_inserted == 5
    assert rows[0].rows_failed == 2


def test_record_sync_issue_dedupes_across_ticks(db_session) -> None:
    """A persistently failing URL updates the open issue, not a new row."""
    account = _make_account(db_session)
    spu_pk = _make_spu(db_session, account=account, spu_id="BAD2", url=URL_A)
    dl = FakeDownloader(fail_url=URL_A)
    m = FakeMinio()

    for _ in range(2):  # two ticks against the same failing SPU
        _, result = invoke_seeded_job(run_with_sync_job,
            db_session,
            job_name=mirror.JOB_NAME,
            inner=mirror.run,
            inner_kwargs={"downloader": dl, "minio": m, "spu_pks": [spu_pk]},
        )
        assert result.rows_failed == 1

    issues = db_session.execute(
        select(SyncIssue)
        .where(
            SyncIssue.job_name == mirror.JOB_NAME,
            SyncIssue.issue_type == "MIRROR_DOWNLOAD_FAILED",
            SyncIssue.external_id == "BAD2",
        )
    ).scalars().all()
    assert len(issues) == 1, "same open failure must not append a new row"


def test_success_after_failure_resolves_open_issue(db_session) -> None:
    """A URL that failed on earlier ticks and then mirrors closes the issue.

    Otherwise a transient outage would leave a permanently-open
    MIRROR_DOWNLOAD_FAILED row on the ops dashboard.
    """
    account = _make_account(db_session)
    spu_pk = _make_spu(db_session, account=account, spu_id="RECOVER", url=URL_A)

    # Tick 1: fail (issue opens).
    dl_fail = FakeDownloader(fail_url=URL_A)
    m = FakeMinio()
    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name=mirror.JOB_NAME,
        inner=mirror.run,
        inner_kwargs={"downloader": dl_fail, "minio": m, "spu_pks": [spu_pk]},
    )
    assert result.rows_failed == 1

    # Tick 2: same URL now succeeds.
    dl_ok = FakeDownloader()
    m2 = FakeMinio()
    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name=mirror.JOB_NAME,
        inner=mirror.run,
        inner_kwargs={"downloader": dl_ok, "minio": m2, "spu_pks": [spu_pk]},
    )
    assert result.rows_inserted == 1

    open_issues = db_session.execute(
        select(SyncIssue)
        .where(
            SyncIssue.job_name == mirror.JOB_NAME,
            SyncIssue.issue_type == "MIRROR_DOWNLOAD_FAILED",
            SyncIssue.external_id == "RECOVER",
            SyncIssue.resolved_at.is_(None),
        )
    ).scalars().all()
    assert open_issues == [], "successful mirror must resolve the open issue"


def test_empty_string_main_image_is_skipped(db_session) -> None:
    """An empty-string main_image_url must not be downloaded each tick."""
    account = _make_account(db_session)
    spu_pk = _make_spu(db_session, account=account, spu_id="EMPTYURL", url="")
    dl = FakeDownloader()
    m = FakeMinio()
    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name=mirror.JOB_NAME,
        inner=mirror.run,
        inner_kwargs={"downloader": dl, "minio": m, "spu_pks": [spu_pk]},
    )
    assert result.rows_total == 0
    assert dl.calls == []
    assert m.puts == []


def test_reuse_after_writeback_rollback(db_session, monkeypatch):
    account = _make_account(db_session)
    pk = _make_spu(db_session, account=account, spu_id="TEST_RECOVER", url=URL_A)
    store = FakeMinio()
    dl = FakeDownloader()

    def run():
        return invoke_seeded_job(
            mirror.run, db_session, downloader=dl, minio=store, spu_pks=[pk]
        )

    def fail(*args):
        raise RuntimeError("TEST_writeback")

    with monkeypatch.context() as patch:
        patch.setattr(mirror, "_resolve_open_issues", fail)
        with pytest.raises(RuntimeError, match="TEST_writeback"):
            run()
    assert len(store.puts) == 1 and _mirror_key_of(db_session, pk) is None
    assert run().rows_inserted == 1
    assert len(store.puts) == 1 and dl.calls == [URL_A]
    assert _mirror_key_of(db_session, pk) == store.puts[0][0]


def test_unknown_object_state_never_overwrites(db_session, monkeypatch):
    account = _make_account(db_session)
    pk = _make_spu(db_session, account=account, spu_id="TEST_UNKNOWN", url=URL_A)
    store = FakeMinio()

    def unavailable(key):
        raise TimeoutError("TEST_timeout")

    monkeypatch.setattr(store, "stat", unavailable)
    dl = FakeDownloader()
    result = invoke_seeded_job(
        mirror.run, db_session, downloader=dl, minio=store, spu_pks=[pk]
    )
    assert result.rows_failed == 1 and not dl.calls and not store.puts
    assert _mirror_key_of(db_session, pk) is None


@pytest.mark.parametrize(
    "total,inserted,failed,status",
    [
        (0, 0, 0, "succeeded"),
        (6, 0, 0, "succeeded"),
        (6, 4, 0, "succeeded"),
        (6, 2, 3, "partial"),
        (6, 0, 1, "partial"),
        (6, 0, 6, "failed"),
        (1, 1, 1, "needs_review"),
        (1, -1, 0, "needs_review"),
    ],
)
def test_mirror_batch(db_session, monkeypatch, total, inserted, failed, status):
    from sqlalchemy import text
    from sqlalchemy.orm import sessionmaker

    from tts_erp_v2.sync_worker import queue
    from tts_erp_v2.sync_worker.job_runner import JobResult

    factory = sessionmaker(
        bind=db_session.connection(), join_transaction_mode="create_savepoint"
    )
    name = mirror.JOB_NAME
    monkeypatch.setattr(
        queue, "_enumerate_tiktok_shops", lambda *a, **kw: pytest.fail("enumerated")
    )
    monkeypatch.setattr(
        queue.subprocess,
        "run",
        lambda cmd, check: queue.execute(factory, int(cmd[-1]), cmd[-2]),
    )
    calls = []

    def business(session):
        calls.append(session)
        return JobResult(rows_total=total, rows_inserted=inserted, rows_failed=failed)

    monkeypatch.setattr(mirror, "run", business)
    rid = queue.submit(factory, name, "scheduled")
    queue.dispatch(factory, name)
    assert len(calls) == 1
    with factory() as s:
        row = s.execute(
            text(
                "select targets,status,successes,failures from integration.sync_runs where id=:id"
            ),
            {"id": rid},
        ).one()
        assert row == (
            ["system"],
            status,
            int(status == "succeeded"),
            int(status == "failed"),
        )
        if status != "needs_review":
            audit = s.execute(
                text(
                    "select rows_total,rows_inserted,rows_failed,extra->>'queue_attempt' from integration.sync_jobs where job_name=:job and extra->>'queue_run_id'=:id"
                ),
                {"job": name, "id": str(rid)},
            ).one()
            assert audit == (total, inserted, failed, "1")


def test_boolean_row_count_requires_review():
    from tts_erp_v2.sync_worker import queue

    result = {"rows_total": 1, "rows_inserted": 0, "rows_failed": True}
    assert queue._system_status(mirror.JOB_NAME, result) == "needs_review"


def test_unavailable_bucket_fails_before_scan(db_session, monkeypatch):
    from sqlalchemy.orm import sessionmaker

    from tts_erp_v2.sync_worker import queue

    def unavailable():
        raise RuntimeError("TEST_unavailable")

    store = FakeMinio()
    monkeypatch.setattr(store, "ensure_bucket", unavailable)
    monkeypatch.setattr(mirror.MinioClient, "from_env", lambda: store)
    factory = sessionmaker(
        bind=db_session.connection(), join_transaction_mode="create_savepoint"
    )
    rid = queue.submit(factory, mirror.JOB_NAME, "scheduled")
    assert (
        queue._execute_system(queue.JOBS[mirror.JOB_NAME], factory, rid, ["system"])
        == "failed"
    )
