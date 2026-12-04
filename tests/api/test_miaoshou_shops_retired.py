"""Retired Miaoshou shop-directory sync cannot be scheduled or revived."""

from __future__ import annotations

import importlib.util
from unittest.mock import MagicMock

import pytest
from sqlalchemy import delete, inspect, select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.integration import SyncCursor
from tts_erp_v2.db.models.procurement import ProcurementAccount
from tts_erp_v2.sync_worker.controls import (
    CONTROL_ENABLED,
    SCHEDULER_CONTROL_JOB,
    get_job_control_values,
    set_job_enabled,
)
from tts_erp_v2.sync_worker.registry import JOBS

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]
JOB = "miaoshou.shops"


@pytest.fixture
def legacy_enabled_control(db_engine):
    # Canonical retired key is intentional: an old persisted switch must not
    # re-admit the task. Only this test-owned switch is cleaned up.
    with Session(db_engine) as session, session.begin():
        session.add(
            SyncCursor(
                job_name=SCHEDULER_CONTROL_JOB,
                scope=JOB,
                cursor_value=CONTROL_ENABLED,
            )
        )
    yield
    with Session(db_engine) as session, session.begin():
        session.execute(
            delete(SyncCursor).where(
                SyncCursor.job_name == SCHEDULER_CONTROL_JOB,
                SyncCursor.scope == JOB,
            )
        )


def test_shop_directory_job_rejected_before_session_setup():
    from tts_erp_v2.sync_worker.execution import run_scheduled_job_once

    assert JOB not in JOBS
    factory = MagicMock(name="TEST_no_shop_sync_session")
    with pytest.raises(KeyError, match="unknown job"):
        run_scheduled_job_once(JOB, session_factory=factory)
    factory.assert_not_called()


def test_shop_directory_module_is_absent():
    assert importlib.util.find_spec("tts_erp_v2.jobs.miaoshou.shops") is None


def test_legacy_control_cannot_restore_shop_directory_job(
    db_engine, legacy_enabled_control
):
    with Session(db_engine) as session, session.begin():
        assert JOB not in get_job_control_values(session)
        with pytest.raises(KeyError, match="unknown job"):
            set_job_enabled(session, JOB, True)
        assert (
            session.scalar(
                select(SyncCursor.cursor_value).where(
                    SyncCursor.job_name == SCHEDULER_CONTROL_JOB,
                    SyncCursor.scope == JOB,
                )
            )
            == CONTROL_ENABLED
        )


@pytest.mark.parametrize(
    "method,suffix,payload",
    [
        ("POST", "trigger", {}),
        ("PATCH", "enabled", {"enabled": True}),
    ],
)
def test_shop_directory_admin_actions_return_404(
    api_client,
    readwrite_key,
    monkeypatch,
    legacy_enabled_control,
    method,
    suffix,
    payload,
):
    from tts_erp_v2.api.v2 import admin

    execute = MagicMock(name="TEST_no_miaoshou_shop_request")
    monkeypatch.setattr(admin, "run_scheduled_job_once", execute)
    response = api_client.request(
        method,
        f"/v2/admin/sync-jobs/{JOB}/{suffix}",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=payload,
    )
    assert response.status_code == 404, response.text
    execute.assert_not_called()


def test_shop_directory_absent_from_management_even_with_old_control(
    api_client,
    readwrite_key,
    legacy_enabled_control,
):
    response = api_client.get(
        "/v2/sync/jobs",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert response.status_code == 200, response.text
    names = {job["job_name"] for job in response.json()["jobs"]}
    assert JOB not in names
    assert {
        "miaoshou.collect_box",
        "miaoshou.move_collect",
        "miaoshou.packages",
    } <= names


def test_shared_procurement_accounts_and_rows_remain(db_engine):
    assert inspect(db_engine).has_table("procurement_accounts", schema="procurement")
    with Session(db_engine) as session, session.begin():
        row = ProcurementAccount(
            provider="miaoshou",
            external_account_id="TEST_RETIRED_SHOPS_KEEP_ACCOUNT",
            account_name="TEST retained Miaoshou shop",
            status="TEST_retained",
        )
        session.add(row)
        session.flush()
        found = session.scalar(
            select(ProcurementAccount).where(ProcurementAccount.id == row.id)
        )
        assert found is not None
        assert found.account_name == "TEST retained Miaoshou shop"
