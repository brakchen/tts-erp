"""Scheduler management API/page tests."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from tts_erp_v2.api.v2 import admin as admin_module
from tts_erp_v2.db.models.integration import SyncCursor, SyncJob
from tts_erp_v2.sync_worker.controls import CONTROL_DISABLED, SCHEDULER_CONTROL_JOB
from tts_erp_v2.sync_worker.registry import JOBS

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]

TEST_JOB = "tiktok.orders"


@pytest.fixture()
def clean_job_control(db_engine) -> Iterator[None]:
    with Session(db_engine) as sess:
        sess.execute(
            delete(SyncCursor).where(
                SyncCursor.job_name == SCHEDULER_CONTROL_JOB,
                SyncCursor.scope == TEST_JOB,
            )
        )
        sess.commit()
    yield
    with Session(db_engine) as sess:
        sess.execute(
            delete(SyncCursor).where(
                SyncCursor.job_name == SCHEDULER_CONTROL_JOB,
                SyncCursor.scope == TEST_JOB,
            )
        )
        sess.commit()


def test_sync_jobs_requires_auth(api_client) -> None:
    r = api_client.get("/v2/sync/jobs")
    assert r.status_code == 401, r.text


def test_sync_jobs_requires_readwrite(api_client, readonly_key) -> None:
    r = api_client.get(
        "/v2/sync/jobs",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 403, r.text


def test_sync_jobs_readwrite_returns_definitions(api_client, readwrite_key) -> None:
    r = api_client.get(
        "/v2/sync/jobs",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    by_name = {j["job_name"]: j for j in body["jobs"]}
    assert set(JOBS).issubset(by_name)
    assert by_name["tiktok.orders"]["scope_type"] == "tiktok_shop"
    assert by_name["fx.sync"]["scope_type"] == "system"
    assert isinstance(body["tiktok_shops"], list)


def test_sync_jobs_reflects_disabled_control(
    api_client, readwrite_key, db_engine, clean_job_control
) -> None:
    with Session(db_engine) as sess:
        sess.add(
            SyncCursor(
                job_name=SCHEDULER_CONTROL_JOB,
                scope=TEST_JOB,
                cursor_value=CONTROL_DISABLED,
            )
        )
        sess.commit()

    r = api_client.get(
        "/v2/sync/jobs",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert r.status_code == 200, r.text
    by_name = {j["job_name"]: j for j in r.json()["jobs"]}
    assert by_name[TEST_JOB]["enabled"] is False


def test_admin_can_toggle_job(
    api_client, admin_key, db_engine, clean_job_control
) -> None:
    r = api_client.patch(
        f"/v2/admin/sync-jobs/{TEST_JOB}/enabled",
        headers={"Authorization": f"Bearer {admin_key}", "X-Requested-With": "tts-erp"},
        json={"enabled": False},
    )
    assert r.status_code == 200, r.text
    assert r.json()["enabled"] is False

    with Session(db_engine) as sess:
        value = (
            sess.query(SyncCursor.cursor_value)
            .filter_by(
                job_name=SCHEDULER_CONTROL_JOB,
                scope=TEST_JOB,
            )
            .scalar()
        )
    assert value == CONTROL_DISABLED


def test_readwrite_can_toggle_job(
    api_client, readwrite_key, db_engine, clean_job_control
) -> None:
    r = api_client.patch(
        f"/v2/admin/sync-jobs/{TEST_JOB}/enabled",
        headers={
            "Authorization": f"Bearer {readwrite_key}",
            "X-Requested-With": "tts-erp",
        },
        json={"enabled": False},
    )
    assert r.status_code == 200, r.text
    assert r.json()["enabled"] is False
    with Session(db_engine) as sess:
        value = (
            sess.query(SyncCursor.cursor_value)
            .filter_by(
                job_name=SCHEDULER_CONTROL_JOB,
                scope=TEST_JOB,
            )
            .scalar()
        )
    assert value == CONTROL_DISABLED


def test_readonly_cannot_toggle_job(
    api_client, readonly_key, db_engine, clean_job_control
) -> None:
    r = api_client.patch(
        f"/v2/admin/sync-jobs/{TEST_JOB}/enabled",
        headers={
            "Authorization": f"Bearer {readonly_key}",
            "X-Requested-With": "tts-erp",
        },
        json={"enabled": False},
    )
    assert r.status_code == 403 and r.json()["detail"] == "requires readwrite"
    with Session(db_engine) as sess:
        assert (
            sess.query(SyncCursor)
            .filter_by(
                job_name=SCHEDULER_CONTROL_JOB,
                scope=TEST_JOB,
            )
            .count()
            == 0
        )


@pytest.mark.parametrize("name", ["fx.sync", "buy_assistant.supplier_retention", "raw.cold_archive", "analytics.profit_forecast", "analytics.profit_parallel", "token.refresh"])
def test_readonly_cannot_trigger_job(api_client, readonly_key, name) -> None:
    r = api_client.post(
        f"/v2/admin/sync-jobs/{name}/trigger",
        headers={
            "Authorization": f"Bearer {readonly_key}",
            "X-Requested-With": "tts-erp",
        },
        json={},
    )
    assert r.status_code == 403, r.text


def test_readwrite_can_trigger_queues_background_task(
    api_client, readwrite_key, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, str | None]] = []

    from dataclasses import replace

    key = "analytics.profit_forecast"
    monkeypatch.setitem(admin_module.JOBS, key, replace(admin_module.JOBS[key], queued=False))

    def fake_run(job_name: str, *, shop_id: str | None = None) -> None:
        calls.append((job_name, shop_id))

    monkeypatch.setattr(admin_module, "run_scheduled_job_once", fake_run)
    r = api_client.post(
        "/v2/admin/sync-jobs/analytics.profit_forecast/trigger",
        headers={
            "Authorization": f"Bearer {readwrite_key}",
            "X-Requested-With": "tts-erp",
        },
        json={},
    )
    assert r.status_code == 200, r.text
    assert r.json()["accepted"] is True
    assert calls == [("analytics.profit_forecast", None)]


@pytest.mark.parametrize("name", ["fx.sync", "analytics.shop_fee_rate", "spu.image_mirror", "buy_assistant.supplier_retention", "raw.cold_archive", "analytics.profit_forecast", "analytics.profit_parallel", "token.refresh"])
def test_trigger_rejects_shop_for_system_job(api_client, admin_key, name) -> None:
    r = api_client.post(
        f"/v2/admin/sync-jobs/{name}/trigger",
        headers={"Authorization": f"Bearer {admin_key}", "X-Requested-With": "tts-erp"},
        json={"shop_id": "123"},
    )
    assert r.status_code == 422, r.text


def test_legacy_sync_jobs_page_is_removed(api_client, readonly_key) -> None:
    r = api_client.get(
        "/v2/sync/jobs/page",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 404, r.text


def test_sync_jobs_includes_latest_status(api_client, readonly_key, db_engine) -> None:
    job_name = "TEST_sync_jobs_page_status"
    now = datetime.now(UTC)
    with Session(db_engine) as sess:
        sess.execute(delete(SyncJob).where(SyncJob.job_name == job_name))
        sess.add(
            SyncJob(
                job_name=job_name,
                status="succeeded",
                started_at=now - timedelta(minutes=1),
                finished_at=now,
            )
        )
        sess.commit()
    try:
        r = api_client.get(
            "/v2/sync/status",
            headers={"Authorization": f"Bearer {readonly_key}"},
        )
        assert r.status_code == 200, r.text
        by_name = {j["job_name"]: j for j in r.json()["jobs"]}
        assert by_name[job_name]["last_status"] == "succeeded"
    finally:
        with Session(db_engine) as sess:
            sess.execute(delete(SyncJob).where(SyncJob.job_name == job_name))
            sess.commit()


@pytest.mark.parametrize("shop_alias", ["TEST sync alias", "", None])
def test_sync_jobs_shop_alias_keeps_original_identity(
    api_client, readwrite_key, db_engine, monkeypatch, shop_alias
) -> None:
    from tests._job_invocation import authorize_test_shop
    from tts_erp_v2.api.v2.sync_status import _dashboard
    from tts_erp_v2.db.models import ChannelAccount

    # Permit only this TEST_ fixture in the read-only selector; no job is triggered.
    monkeypatch.setattr(_dashboard, "NON_PRODUCTION_SHOP_PREFIXES", ("MOCK_",))
    with Session(db_engine) as session, session.begin():
        shop = ChannelAccount(
            platform="tiktok",
            shop_id="TEST_SYNC_ALIAS",
            account_name="TEST sync name",
            shop_alias=shop_alias,
        )
        session.add(shop)
        session.flush()
        authorize_test_shop(session, shop.id, shop.shop_id)
        shop_pk = shop.id
    response = api_client.get(
        "/v2/sync/jobs", headers={"Authorization": f"Bearer {readwrite_key}"}
    )
    assert response.status_code == 200, response.text
    row = next(
        row for row in response.json()["tiktok_shops"] if row["shop_pk"] == shop_pk
    )
    assert row["shop_alias"] == shop_alias
    assert row["account_name"] == "TEST sync name"
    assert row["shop_id"] == "TEST_SYNC_ALIAS"


@pytest.mark.parametrize(
    "name",
    [
        "tiktok.orders",
        "tiktok.products",
        "tiktok.logistics",
        "tiktok.after_sales",
        "tiktok.order_detail",
        "tiktok.finance",
        "fx.sync",
        "analytics.shop_fee_rate",
        "spu.image_mirror",
        "buy_assistant.supplier_retention",
        "raw.cold_archive",
        "analytics.profit_forecast",
        "analytics.profit_parallel",
        "token.refresh",
        "after_sales.reason_alert",
    ],
)
def test_pilot_submits_to_worker_without_api_execution(
    api_client, readwrite_key, monkeypatch, name
):
    from tts_erp_v2.sync_worker import queue

    seen = []

    def submit(factory, job, source, shop):
        if seen:
            raise queue.Busy(job)
        seen.append((job, source, shop))
        return 42

    monkeypatch.setattr(queue, "submit", submit)
    monkeypatch.setattr(
        admin_module,
        "run_scheduled_job_once",
        lambda *a, **kw: pytest.fail("API executed job"),
    )
    url = f"/v2/admin/sync-jobs/{name}/trigger"
    headers = {
        "Authorization": f"Bearer {readwrite_key}",
        "X-Requested-With": "tts-erp",
    }
    result = api_client.post(url, headers=headers, json={})
    assert result.status_code == 200
    assert result.json()["run_id"] == 42
    assert seen == [(name, "manual", None)]
    assert api_client.post(url, headers=headers, json={}).status_code == 409


def test_system_trigger_cookie_requires_csrf() -> None:
    from fastapi import BackgroundTasks, HTTPException, Request

    request = Request({
        "type": "http", "headers": [], "auth_method": "cookie", "api_key_role": "readwrite",
    })
    with pytest.raises(HTTPException, match="X-Requested-With") as error:
        admin_module.trigger_sync_job(
            request, "fx.sync", admin_module.SyncJobTriggerBody(), BackgroundTasks()
        )
    assert error.value.status_code == 403
