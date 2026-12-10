"""Sync-worker job：软删超过 7 天未刷新的支揽率供应商记录。

支揽率是动态履约指标，台账命中即被插件直接展示，过期数据会误导采购。
本任务每小时把 ``updated_at`` 早于 ``SUPPLIER_RETENTION_DAYS``（7 天）前的
有效行标记 ``deleted_at``；插件重新上报同一身份时 repository 自动复活，
台账始终只展示 7 天内刷新过的数据。
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from tts_erp_v2.jobs.runner import run_job
from tts_erp_v2.plugin.buy_assistant import (
    SUPPLIER_RETENTION_DAYS,
    soft_delete_stale_suppliers,
)

log = logging.getLogger("tts_erp_v2.jobs.buy_assistant_supplier_retention")

JOB_NAME = "buy_assistant.supplier_retention"


def run(
    session: Session, *, retention_days: int = SUPPLIER_RETENTION_DAYS
) -> dict[str, int]:
    """软删过期记录；返回受影响条数。"""
    with session.begin():
        deleted = soft_delete_stale_suppliers(
            session, retention_days=retention_days
        )
    return {
        "rows_total": deleted,
        "rows_updated": deleted,
        "rows_inserted": 0,
        "rows_failed": 0,
    }


def run_scheduled(session: Session) -> dict[str, int]:
    """Scheduler entrypoint：每小时清扫一次过期支揽率记录。"""
    with run_job(session, job_name=JOB_NAME) as job:
        result = run(session)
        job.rows_total = result["rows_total"]
        job.rows_updated = result["rows_updated"]
        job.rows_inserted = 0
        job.rows_failed = 0
    return result
