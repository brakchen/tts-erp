"""Characterisation of the system-job verdicts, written before the refactor.

Each row pins the verdict the pre-refactor ``_system_status`` returned for a
(job name, result dict) pair, derived by reading that if-chain branch by branch.
The verdicts now come from each job's own ``classify_result`` and every row must
still hold, so the extraction cannot quietly change a stored status.
"""

from __future__ import annotations

from dataclasses import replace
from threading import Event
from uuid import UUID

import pytest

from tts_erp_v2.sync_worker import queue, scheduler
from tts_erp_v2.sync_worker.registry import JOBS, JobSpec
from tts_erp_v2.sync_worker.run_status import (
    ACTIVE_STATUSES,
    TERMINAL_STATUSES,
    RunStatus,
    can_transition,
    occupies_slot,
)
from tts_erp_v2.sync_worker.scheduler import TickOutcome, TickResult

# Forecast slot fixture: 00:05 Vietnam on 2099-10-10, so "yesterday" is 10-09.
SLOT = "2099-10-10T00:05:00+07:00"


def _publish(run_id: int, day: str, **over: object) -> dict:
    """A publish payload as profit_forecast reports it."""
    return {
        "run_id": str(UUID(int=run_id)),
        "as_of_date": day,
        "inserted": True,
        "order_count": 2,
    } | over


DAILY = _publish(42, "2099-10-09")
INTRADAY = _publish(43, "2099-10-10")
FORECAST_OK = {
    "forecast_enabled": True,
    "outcomes_inserted": 0,
    "expected_slot": SLOT,
    "intraday": INTRADAY,
    **DAILY,
}
FORECAST_DISABLED = {
    "forecast_enabled": False,
    "outcomes_inserted": 0,
    "inserted": False,
    "order_count": 0,
    "run_id": None,
    "as_of_date": None,
}


VERDICTS: list[tuple[str, object, str]] = [
    # ─── token.refresh ────────────────────────────────────────────
    (
        "token.refresh",
        {"scanned": 5, "refreshed": 3, "skipped": 2, "failed": 0, "uncertain": 0},
        "succeeded",
    ),
    (
        "token.refresh",
        {"scanned": 5, "refreshed": 0, "skipped": 4, "failed": 1, "uncertain": 0},
        "failed",
    ),
    # Counts must add up: 5 scanned but only 3 accounted for.
    (
        "token.refresh",
        {"scanned": 5, "refreshed": 3, "skipped": 0, "failed": 0, "uncertain": 0},
        "needs_review",
    ),
    # One uncertain refresh blocks a clean verdict even when counts add up.
    (
        "token.refresh",
        {"scanned": 2, "refreshed": 1, "skipped": 0, "failed": 1, "uncertain": 1},
        "needs_review",
    ),
    # This job ignores the shared "status" field entirely.
    ("token.refresh", {"status": "failed"}, "needs_review"),
    # bool is not a row count.
    (
        "token.refresh",
        {"scanned": True, "refreshed": 1, "skipped": 0, "failed": 0, "uncertain": 0},
        "needs_review",
    ),
    (
        "token.refresh",
        {"scanned": -1, "refreshed": 0, "skipped": 0, "failed": 0, "uncertain": 0},
        "needs_review",
    ),
    ("token.refresh", None, "needs_review"),
    # ─── after_sales.reason_alert ─────────────────────────────────
    ("after_sales.reason_alert", {"status": "succeeded", "sent": 3, "failed": 0}, "succeeded"),
    ("after_sales.reason_alert", {"status": "succeeded", "sent": 1, "failed": 1}, "needs_review"),
    ("after_sales.reason_alert", {"status": "succeeded", "sent": 0, "failed": 0}, "needs_review"),
    (
        "after_sales.reason_alert",
        {"status": "succeeded", "sent": True, "failed": 0},
        "needs_review",
    ),
    ("after_sales.reason_alert", {"status": "skipped", "reason": "no_hits"}, "skipped"),
    ("after_sales.reason_alert", {"status": "skipped", "reason": "busy"}, "skipped"),
    ("after_sales.reason_alert", {"status": "skipped", "reason": "other"}, "needs_review"),
    ("after_sales.reason_alert", {"status": "skipped"}, "needs_review"),
    ("after_sales.reason_alert", {"status": "failed"}, "failed"),
    ("after_sales.reason_alert", {}, "needs_review"),
    # ─── analytics.profit_forecast ────────────────────────────────
    ("analytics.profit_forecast", FORECAST_OK, "succeeded"),
    # expected_slot must be a slot start (minute 0, or :05 in the first hour).
    (
        "analytics.profit_forecast",
        {**FORECAST_OK, "expected_slot": "2099-10-10T00:07:00+07:00"},
        "needs_review",
    ),
    ("analytics.profit_forecast", FORECAST_DISABLED, "succeeded"),
    # A disabled forecast still must not carry an intraday payload.
    (
        "analytics.profit_forecast",
        {**FORECAST_DISABLED, "intraday": INTRADAY},
        "needs_review",
    ),
    (
        "analytics.profit_forecast",
        {
            "forecast_enabled": False,
            "inserted": False,
            "order_count": False,
            "outcomes_inserted": 0,
            "as_of_date": None,
            "run_id": None,
        },
        "needs_review",
    ),
    # pending_first_close must not have published anything yet.
    (
        "analytics.profit_forecast",
        {**FORECAST_OK, "pending_first_close": True},
        "needs_review",
    ),
    (
        "analytics.profit_forecast",
        {
            "forecast_enabled": True,
            "outcomes_inserted": 0,
            "run_id": None,
            "as_of_date": "2099-10-09",
            "inserted": False,
            "order_count": 0,
            "expected_slot": SLOT,
            "pending_first_close": True,
            "intraday": INTRADAY,
        },
        "succeeded",
    ),
    # Missing hourly payload.
    (
        "analytics.profit_forecast",
        {**DAILY, "forecast_enabled": True, "outcomes_inserted": 0, "expected_slot": SLOT},
        "needs_review",
    ),
    # The daily snapshot must be dated yesterday, the hourly one today.
    (
        "analytics.profit_forecast",
        {
            **FORECAST_OK,
            "as_of_date": "2099-10-10",
        },
        "needs_review",
    ),
    (
        "analytics.profit_forecast",
        {**FORECAST_OK, "intraday": _publish(43, "2099-10-09")},
        "needs_review",
    ),
    (
        "analytics.profit_forecast",
        {"status": "skipped", "skip_reason": "slot_expired"},
        "skipped",
    ),
    (
        "analytics.profit_forecast",
        {"status": "skipped", "skip_reason": "already_complete"},
        "skipped",
    ),
    (
        "analytics.profit_forecast",
        {"status": "skipped", "skip_reason": "other"},
        "needs_review",
    ),
    # The shared failed check still wins over the slot logic.
    ("analytics.profit_forecast", {"status": "failed"}, "failed"),
    (
        "analytics.profit_forecast",
        {**FORECAST_OK, "failed_stages": ["settlement"]},
        "needs_review",
    ),
    ("analytics.profit_forecast", {}, "needs_review"),
    (
        "analytics.profit_forecast",
        {"forecast_enabled": True, "outcomes_inserted": True},
        "needs_review",
    ),
    ("analytics.profit_forecast", None, "needs_review"),
    # ─── analytics.profit_parallel ────────────────────────────────
    ("analytics.profit_parallel", {"status": "succeeded"}, "succeeded"),
    ("analytics.profit_parallel", {"status": "skipped"}, "skipped"),
    ("analytics.profit_parallel", {"status": "failed"}, "failed"),
    ("analytics.profit_parallel", {"status": "other"}, "needs_review"),
    ("analytics.profit_parallel", {}, "needs_review"),
    ("analytics.profit_parallel", None, "needs_review"),
    # ─── fx.sync ──────────────────────────────────────────────────
    ("fx.sync", {"status": "fetched"}, "succeeded"),
    ("fx.sync", {"status": "upstream_unchanged"}, "succeeded"),
    ("fx.sync", {"status": "skipped", "reason": "fresh"}, "skipped"),
    ("fx.sync", {"status": "failed"}, "failed"),
    ("fx.sync", {"status": "other"}, "needs_review"),
    ("fx.sync", {}, "needs_review"),
    ("fx.sync", None, "needs_review"),
    # ─── buy_assistant.supplier_retention ──────────────────────────
    (
        "buy_assistant.supplier_retention",
        {"rows_total": 5, "rows_updated": 5, "rows_inserted": 0, "rows_failed": 0},
        "succeeded",
    ),
    (
        "buy_assistant.supplier_retention",
        {"rows_total": 0, "rows_updated": 0, "rows_inserted": 0, "rows_failed": 0},
        "succeeded",
    ),
    (
        "buy_assistant.supplier_retention",
        {"rows_total": 5, "rows_updated": 4, "rows_inserted": 0, "rows_failed": 0},
        "needs_review",
    ),
    (
        "buy_assistant.supplier_retention",
        {"rows_total": 5, "rows_updated": 5, "rows_inserted": 1, "rows_failed": 0},
        "needs_review",
    ),
    (
        "buy_assistant.supplier_retention",
        {"rows_total": 5, "rows_updated": 5, "rows_inserted": 0, "rows_failed": 1},
        "needs_review",
    ),
    (
        "buy_assistant.supplier_retention",
        {"rows_total": True, "rows_updated": True, "rows_inserted": 0, "rows_failed": 0},
        "needs_review",
    ),
    (
        "buy_assistant.supplier_retention",
        {
            "rows_total": 5,
            "rows_updated": 5,
            "rows_inserted": 0,
            "rows_failed": 0,
            "status": "succeeded",
        },
        "needs_review",
    ),
    ("buy_assistant.supplier_retention", {"status": "failed"}, "failed"),
    ("buy_assistant.supplier_retention", {}, "needs_review"),
    # ─── spu.image_mirror ─────────────────────────────────────────
    ("spu.image_mirror", {"rows_total": 10, "rows_inserted": 10, "rows_failed": 0}, "succeeded"),
    ("spu.image_mirror", {"rows_total": 10, "rows_inserted": 4, "rows_failed": 6}, "partial"),
    ("spu.image_mirror", {"rows_total": 10, "rows_inserted": 0, "rows_failed": 10}, "failed"),
    ("spu.image_mirror", {"rows_total": 10, "rows_inserted": 3, "rows_failed": 0}, "succeeded"),
    ("spu.image_mirror", {"rows_total": 10, "rows_inserted": 8, "rows_failed": 5}, "needs_review"),
    ("spu.image_mirror", {"rows_total": -1, "rows_inserted": 0, "rows_failed": 0}, "needs_review"),
    ("spu.image_mirror", {"rows_total": 10, "rows_inserted": 0, "rows_failed": True}, "needs_review"),
    ("spu.image_mirror", {"rows_total": 1, "rows_inserted": 0, "rows_failed": 1}, "failed"),
    (
        "spu.image_mirror",
        {"status": "succeeded", "rows_total": 10, "rows_inserted": 10, "rows_failed": 0},
        "needs_review",
    ),
    ("spu.image_mirror", {"status": "failed"}, "failed"),
    ("spu.image_mirror", {}, "needs_review"),
    # ─── raw.cold_archive ─────────────────────────────────────────
    ("raw.cold_archive", {"rows_total": 10, "rows_inserted": 10, "rows_failed": 0}, "succeeded"),
    ("raw.cold_archive", {"rows_total": 10, "rows_inserted": 3, "rows_failed": 7}, "partial"),
    ("raw.cold_archive", {"rows_total": 10, "rows_inserted": 0, "rows_failed": 10}, "failed"),
    # Unlike the mirror, an archive with nothing inserted is a plain failure.
    ("raw.cold_archive", {"rows_total": 10, "rows_inserted": 0, "rows_failed": 3}, "failed"),
    ("raw.cold_archive", {"rows_total": 10, "rows_inserted": 5, "rows_failed": 6}, "needs_review"),
    ("raw.cold_archive", {"rows_total": 5, "rows_inserted": True, "rows_failed": 0}, "needs_review"),
    (
        "raw.cold_archive",
        {"status": "succeeded", "rows_total": 10, "rows_inserted": 10, "rows_failed": 0},
        "needs_review",
    ),
    ("raw.cold_archive", {"status": "failed"}, "failed"),
    ("raw.cold_archive", {}, "needs_review"),
    # ─── analytics.shop_fee_rate ──────────────────────────────────
    ("analytics.shop_fee_rate", {"shops_seen": 2, "shops_upserted": 2, "shops_skipped": 0}, "succeeded"),
    ("analytics.shop_fee_rate", {"shops_seen": 2, "shops_upserted": 0, "shops_skipped": 2}, "succeeded"),
    ("analytics.shop_fee_rate", {"shops_seen": 2, "shops_upserted": 1, "shops_skipped": 0}, "needs_review"),
    ("analytics.shop_fee_rate", {"shops_seen": True, "shops_upserted": 1, "shops_skipped": 0}, "needs_review"),
    ("analytics.shop_fee_rate", {"shops_seen": -1, "shops_upserted": -1, "shops_skipped": 0}, "needs_review"),
    (
        "analytics.shop_fee_rate",
        {"shops_seen": 2, "shops_upserted": 2, "shops_skipped": 0, "status": "succeeded"},
        "needs_review",
    ),
    ("analytics.shop_fee_rate", {"status": "failed"}, "failed"),
    ("analytics.shop_fee_rate", {}, "needs_review"),
    ("analytics.shop_fee_rate", None, "needs_review"),
    # ─── jobs that declare no verdict of their own ────────────────
    ("miaoshou.packages", {"status": "failed"}, "failed"),
    ("miaoshou.packages", {"status": "ok"}, "needs_review"),
    ("TEST_unknown.job", {"status": "failed"}, "failed"),
    ("TEST_unknown.job", {}, "needs_review"),
]


@pytest.mark.parametrize(("job_name", "result", "expected"), VERDICTS)
def test_system_status_verdict(job_name: str, result: object, expected: str) -> None:
    assert queue._system_status(job_name, result) == expected


def _error(kind: str) -> BaseException:
    if kind == "runtime":
        return RuntimeError("TEST_uncertain")
    if kind == "value":
        return ValueError("TEST_invalid")
    if kind == "transient":
        from tts_erp_v2.proxy.errors import TransientProxyError

        return TransientProxyError("TEST_transient")
    if kind == "ratelimit":
        from tts_erp_v2.proxy.errors import RateLimitedError

        return RateLimitedError("TEST_429")
    if kind == "forecast_stage":
        from tts_erp_v2.jobs.profit_forecast import ForecastStageError

        return ForecastStageError("TEST_stage")
    if kind == "parallel":
        from tts_erp_v2.jobs.profit_parallel import ParallelError

        return ParallelError("TEST_parallel")
    if kind == "fx_api":
        from tts_erp_v2.proxy.exchangerate import ExchangeRateAPIError

        return ExchangeRateAPIError("TEST_fx")
    if kind == "fx_key":
        from tts_erp_v2.jobs.exchangerate.sync import MissingAPIKeyError

        return MissingAPIKeyError("TEST_key")
    raise AssertionError(kind)


class _NoSession:
    def __call__(self):
        raise AssertionError("verdict must not need a DB session")


@pytest.mark.parametrize(
    ("job_name", "kind", "expected"),
    [
        # An uncertain outcome wins over the deterministic-error rule.
        ("token.refresh", "value", "needs_review"),
        ("token.refresh", "runtime", "needs_review"),
        ("token.refresh", "transient", "needs_review"),
        ("after_sales.reason_alert", "value", "needs_review"),
        ("after_sales.reason_alert", "transient", "needs_review"),
        ("fx.sync", "value", "failed"),
        ("fx.sync", "fx_api", "failed"),
        ("fx.sync", "fx_key", "failed"),
        ("fx.sync", "transient", "failed"),
        ("fx.sync", "ratelimit", "failed"),
        ("fx.sync", "runtime", "needs_review"),
        ("analytics.shop_fee_rate", "runtime", "needs_review"),
        ("spu.image_mirror", "runtime", "needs_review"),
        ("raw.cold_archive", "value", "failed"),
        ("analytics.profit_forecast", "forecast_stage", "failed"),
        ("analytics.profit_forecast", "value", "failed"),
        ("analytics.profit_forecast", "runtime", "needs_review"),
        ("analytics.profit_parallel", "parallel", "failed"),
        ("analytics.profit_parallel", "value", "failed"),
        ("analytics.profit_parallel", "runtime", "needs_review"),
        ("buy_assistant.supplier_retention", "runtime", "needs_review"),
    ],
)
def test_system_exception_verdict(
    monkeypatch: pytest.MonkeyPatch, job_name: str, kind: str, expected: str
) -> None:
    from tts_erp_v2.sync_worker import execution

    exc = _error(kind)

    def fail(spec, factory, *, run_id=None):
        raise exc

    monkeypatch.setattr(execution, "_run_system_job", fail)
    assert (
        queue._execute_system(queue.JOBS[job_name], _NoSession(), 7, ["system"])
        == expected
    )


def test_system_invalid_targets_needs_review_without_running() -> None:
    assert (
        queue._execute_system(queue.JOBS["fx.sync"], _NoSession(), 7, ["a"])
        == "needs_review"
    )


def test_every_queued_system_job_declares_its_verdict() -> None:
    missing = {
        name
        for name, spec in JOBS.items()
        if spec.queued and not spec.is_tiktok and spec.classify_result is None
    }
    assert missing == set()


def test_outcome_uncertain_jobs_live_on_the_spec() -> None:
    assert {
        name for name, spec in JOBS.items() if spec.outcome_uncertain
    } == {"token.refresh", "after_sales.reason_alert"}


# ─── run_status ────────────────────────────────────────────────────


def test_active_statuses_mirror_the_partial_unique_index() -> None:
    assert ACTIVE_STATUSES == {"queued", "running", "needs_review"}
    assert TERMINAL_STATUSES == {"succeeded", "failed", "skipped", "partial", "cancelled"}
    assert ACTIVE_STATUSES | TERMINAL_STATUSES == {status.value for status in RunStatus}


def test_status_transitions_leave_needs_review_active() -> None:
    assert can_transition("queued", "running")
    assert can_transition("queued", "cancelled")
    assert can_transition("running", "needs_review")
    assert can_transition("needs_review", "succeeded")
    assert not can_transition("needs_review", "running")
    assert not can_transition("succeeded", "running")
    assert not can_transition("cancelled", "queued")
    assert not can_transition("not-a-status", "queued")
    assert occupies_slot("running") and not occupies_slot("partial")


# ─── tick outcome ──────────────────────────────────────────────────


def _spec(**over: object) -> JobSpec:
    spec = JobSpec(
        job_name="fx.sync",
        module_path="tts_erp_v2.jobs.exchangerate.sync",
        interval_seconds=3600,
        is_tiktok=False,
        entrypoint="run_scheduled",
    )
    return replace(spec, **over) if over else spec


def test_tick_outcome_reports_draining(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scheduler, "_is_job_enabled_in_factory", lambda _sf, _j: True)
    stopping = Event()
    stopping.set()
    tick = scheduler._make_executor(_spec(queued=True), _NoSession(), stopping)
    assert tick() == TickOutcome(TickResult.SKIPPED, "draining")


def test_tick_outcome_reports_disabled_operator_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(scheduler, "_is_job_enabled_in_factory", lambda _sf, _j: False)
    monkeypatch.setattr(
        scheduler, "_run_scheduled_job_child", lambda *a: pytest.fail("child started")
    )
    tick = scheduler._make_executor(_spec(), _NoSession())
    assert tick() == TickOutcome(TickResult.SKIPPED, "disabled by operator")


def test_tick_outcome_reports_busy_without_writing_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(scheduler, "_is_job_enabled_in_factory", lambda _sf, _j: True)

    def busy(*args, **kwargs):
        raise queue.Busy("TEST_busy")

    monkeypatch.setattr(queue, "submit", busy)
    tick = scheduler._make_executor(_spec(queued=True), _NoSession())
    assert tick() == TickOutcome(TickResult.BUSY, "active run")


def test_tick_outcome_reports_queued_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scheduler, "_is_job_enabled_in_factory", lambda _sf, _j: True)
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(
        queue, "submit", lambda factory, name, source: seen.append((name, source))
    )
    tick = scheduler._make_executor(_spec(queued=True), _NoSession())
    assert tick() == TickOutcome(TickResult.RAN, "queued run submitted")
    assert seen == [("fx.sync", "scheduled")]


def test_tick_outcome_reports_child_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scheduler, "_is_job_enabled_in_factory", lambda _sf, _j: True)
    spawned: list[str] = []
    monkeypatch.setattr(
        scheduler, "_run_scheduled_job_child", lambda name, factory: spawned.append(name)
    )
    tick = scheduler._make_executor(_spec(), _NoSession())
    assert tick() == TickOutcome(TickResult.RAN, "child process started")
    assert spawned == ["fx.sync"]
