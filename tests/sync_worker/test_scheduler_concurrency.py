"""Category routing and progress while another executor is saturated."""

from __future__ import annotations

from datetime import UTC, datetime
from threading import Event
from unittest.mock import MagicMock

import pytest
from apscheduler.schedulers.background import BackgroundScheduler

from tts_erp_v2.sync_worker import scheduler

pytestmark = [pytest.mark.domain_sync]

JOB_GROUPS = {
    "tiktok": (
        "tiktok.orders",
        "tiktok.order_detail",
        "tiktok.products",
        "tiktok.logistics",
        "tiktok.after_sales",
        "tiktok.finance",
    ),
    "default": (
        "token.refresh",
        "fx.sync",
        "spu.image_mirror",
        "analytics.shop_fee_rate",
        "analytics.profit_forecast",
        "analytics.profit_parallel",
        "raw.cold_archive",
        "buy_assistant.supplier_retention",
        "after_sales.reason_alert",
    ),
    "miaoshou": (
        "miaoshou.collect_box",
        "miaoshou.move_collect",
        "miaoshou.packages",
        "miaoshou.purchase_order_links",
    ),
}


def test_every_registered_job_has_the_expected_category() -> None:
    sched = scheduler.build_scheduler(session_factory=MagicMock())
    expected = {name: group for group, names in JOB_GROUPS.items() for name in names}
    assert set(expected) == set(scheduler.JOBS)
    assert {job.id: job.executor for job in sched.get_jobs()} == expected


@pytest.mark.parametrize(
    ("saturated_group", "limit"), [("tiktok", 3), ("default", 2), ("miaoshou", 2)]
)
def test_other_categories_run_while_one_pool_is_full(
    monkeypatch: pytest.MonkeyPatch, saturated_group: str, limit: int
) -> None:
    """Use real APScheduler threads, with child work replaced by events."""
    blocked = JOB_GROUPS[saturated_group][:limit]
    queued = JOB_GROUPS[saturated_group][limit]
    probes = [names[0] for group, names in JOB_GROUPS.items() if group != saturated_group]
    entered = {name: Event() for name in (*blocked, queued, *probes)}
    release = Event()

    def child(job_name: str, _factory) -> None:
        entered[job_name].set()
        if job_name in blocked or job_name == queued:
            release.wait(timeout=10)

    monkeypatch.setattr(scheduler, "BlockingScheduler", BackgroundScheduler)
    monkeypatch.setattr(scheduler, "_overdue_first_runs", lambda *a, **kw: {})
    monkeypatch.setattr(scheduler, "_is_job_enabled_in_factory", lambda *a: True)
    monkeypatch.setattr(scheduler, "_run_scheduled_job_child", child)
    monkeypatch.setattr("tts_erp_v2.sync_worker.queue.submit", lambda factory, name, source: child(name, factory))
    sched = scheduler.build_scheduler(session_factory=MagicMock(), jitter_seconds=0)
    for job in sched.get_jobs():
        if job.id not in entered:
            sched.remove_job(job.id)
    sched.start()
    try:
        for name in blocked:
            sched.modify_job(name, next_run_time=datetime.now(UTC))
        assert all(entered[name].wait(timeout=5) for name in blocked)
        for name in (queued, *probes):
            sched.modify_job(name, next_run_time=datetime.now(UTC))
        assert all(entered[name].wait(timeout=5) for name in probes)
        assert not entered[queued].is_set(), "category concurrency limit was exceeded"
        release.set()
        assert entered[queued].wait(timeout=5), "queued work did not resume"
    finally:
        release.set()
        sched.shutdown(wait=True)
