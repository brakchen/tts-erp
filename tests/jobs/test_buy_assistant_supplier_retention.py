"""Tests for jobs.buy_assistant_supplier_retention — 支揽率 7 天过期软删。

覆盖：
* run() 只软删 updated_at 早于保留期的有效行；已软删行的原删除时间不被覆盖。
* run_scheduled() 通过 run_job 写 integration.sync_jobs 审计行（succeeded）。

INSERT 直接写入旧 updated_at（fn_touch_updated_at 只挂 BEFORE UPDATE，
不影响 INSERT），用 db_session 的 savepoint 隔离，teardown 回滚无残留。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from tests._job_invocation import invoke_seeded_job
from tts_erp_v2.db.models.integration import SyncJob
from tts_erp_v2.db.models.plugin import BuyAssistantSupplier
from tts_erp_v2.jobs.buy_assistant_supplier_retention import (
    JOB_NAME,
    run,
    run_scheduled,
)

pytestmark = [pytest.mark.domain_sync, pytest.mark.layer_integration]


def _supplier(
    member_id: str, shop_name: str, *, updated_at: datetime, deleted_at: datetime | None = None
) -> BuyAssistantSupplier:
    return BuyAssistantSupplier(
        seller_user_id=None,
        seller_member_id=member_id,
        shop_name=shop_name,
        zhil_rate="90.0%",
        shop_data=[{"dataKey": "支揽率", "dataValue": "90.0%"}],
        created_by="TEST_retention",
        created_at=updated_at,
        updated_at=updated_at,
        deleted_at=deleted_at,
    )


def test_run_soft_deletes_only_stale_active_rows(db_session) -> None:
    now = datetime.now(UTC)
    previously_deleted_at = now - timedelta(days=2)
    fresh = _supplier(
        "TEST_retention_fresh", "TEST_retention_fresh店",
        updated_at=now - timedelta(days=1),
    )
    stale = _supplier(
        "TEST_retention_stale", "TEST_retention_stale店",
        updated_at=now - timedelta(days=8),
    )
    gone = _supplier(
        "TEST_retention_gone", "TEST_retention_gone店",
        updated_at=now - timedelta(days=8),
        deleted_at=previously_deleted_at,
    )
    db_session.add_all([fresh, stale, gone])

    result = invoke_seeded_job(run, db_session)
    assert result["rows_updated"] == 1
    assert result["rows_failed"] == 0

    # run() 内部 commit 后对象过期，属性访问重新 SELECT 回读最新状态
    assert fresh.deleted_at is None
    assert stale.deleted_at is not None
    # 已软删的行不重复触碰，保留原删除时间
    assert gone.deleted_at == previously_deleted_at


def test_run_respects_custom_retention_days(db_session) -> None:
    now = datetime.now(UTC)
    three_days_old = _supplier(
        "TEST_retention_3d", "TEST_retention_3d店",
        updated_at=now - timedelta(days=3),
    )
    db_session.add(three_days_old)

    # 默认 7 天保留期下 3 天的记录仍然有效；收紧到 2 天则过期
    assert invoke_seeded_job(run, db_session, retention_days=7)["rows_updated"] == 0
    assert invoke_seeded_job(run, db_session, retention_days=2)["rows_updated"] == 1
    assert three_days_old.deleted_at is not None


def test_run_scheduled_writes_sync_job_audit_row(db_session) -> None:
    result = invoke_seeded_job(run_scheduled, db_session)
    assert result["rows_failed"] == 0

    job = db_session.execute(
        select(SyncJob).where(SyncJob.job_name == JOB_NAME)
    ).scalar_one()
    assert job.status == "succeeded"
    assert job.rows_updated == (job.rows_total or 0) - job.rows_inserted - job.rows_failed
