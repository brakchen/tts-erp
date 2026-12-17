"""dashboard「数据同步状态」卡片端点（/status、/jobs）及其共享的 UTC 归一、最新作业/店铺查询与状态计算。"""


from __future__ import annotations


from datetime import UTC, datetime, timedelta

from fastapi import Depends, Request
from pydantic import BaseModel, computed_field
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import SessionDep, require_role_at_least
from tts_erp_v2.commerce.shop_access import (
    authorized_shop_clause,
)
from tts_erp_v2.db.models import ChannelAccount
from tts_erp_v2.db.models.integration import SyncJob
from tts_erp_v2.sync_worker.controls import CONTROL_DISABLED, get_job_control_values
from tts_erp_v2.sync_worker.registry import JOBS
from tts_erp_v2.sync_worker.shops import NON_PRODUCTION_SHOP_PREFIXES
from tts_erp_v2.sync_worker.status_lights import (
    DEFAULT_THRESHOLDS,
    StatusLightThresholds,
    load_status_light_thresholds,
)


from ._router import router


def _require_readwrite(request: Request) -> None:
    """Scheduler management data is visible only to readwrite+ operators."""
    require_role_at_least(request, "readwrite")


class SyncJobStatusOut(BaseModel):
    """一个周期作业的同步健康状态。"""

    job_name: str
    #: 调度周期（秒）；DB 里出现但注册表没有的 job 为 None（无法判红灯）。
    interval_seconds: int | None
    #: 最近一次 run 的开始时间（UTC）；从未运行为 None。
    last_run_at: datetime | None
    #: 最近一次 run 的结束时间（running 中的 job 为 None）。
    last_finished_at: datetime | None
    #: 最近一次 run 状态：running / succeeded / failed；从未运行为 None。
    last_status: str | None
    #: 最近一次 run 的错误信息（failed 时）。
    last_error: str | None
    #: 按 last_run_at + interval 推算的下次预计运行时间；无 last_run 或无周期时为 None。
    next_expected_at: datetime | None
    #: 距上次同步已过去的秒数；从未运行为 None。
    lag_seconds: float | None
    #: 落后的周期数（lag / interval）；无周期时为 None。
    cycles_late: float | None
    #: ok / warn(≥1 周期) / crit(≥2 周期，红灯) / unknown(从未运行或无周期)。
    severity: str


class SyncStatusOut(BaseModel):
    server_time: datetime
    jobs: list[SyncJobStatusOut]


class LatestRunOut(BaseModel):
    run_id: int
    source: str
    status: str


class SyncJobDefinitionOut(BaseModel):
    """Registered scheduler job plus operator control state."""

    latest_run: LatestRunOut | None = None

    job_name: str
    module_path: str
    entrypoint: str
    interval_seconds: int
    queued: bool
    is_tiktok: bool
    enabled: bool
    scope_type: str
    last_status: SyncJobStatusOut

    @computed_field
    @property
    def is_exception(self) -> bool:
        return (
            (self.latest_run is not None and self.latest_run.status in {"failed", "partial", "needs_review"})
            or self.last_status.severity in {"warn", "crit"}
            or self.last_status.last_status == "failed"
        )


class SyncJobShopOut(BaseModel):
    """TikTok shop that can be selected for a per-shop manual run."""

    shop_pk: int
    shop_id: str
    account_name: str | None = None
    shop_alias: str | None = None
    status: str | None = None


class SyncJobsOut(BaseModel):
    server_time: datetime
    jobs: list[SyncJobDefinitionOut]
    tiktok_shops: list[SyncJobShopOut]


def _as_utc(ts: datetime) -> datetime:
    """Normalize aware database timestamps and interpret legacy naive values as UTC."""
    if ts.tzinfo is None:
        return ts.replace(tzinfo=UTC)
    return ts.astimezone(UTC)


def _latest_sync_jobs(session: Session) -> dict[str, SyncJob]:
    """Return latest sync_jobs row per job_name."""
    latest_rows = session.execute(
        select(SyncJob)
        .ext(distinct_on(SyncJob.job_name))
        .order_by(SyncJob.job_name, SyncJob.started_at.desc())
    ).scalars()
    return {row.job_name: row for row in latest_rows}


def _list_tiktok_shops(session: Session) -> list[SyncJobShopOut]:
    rows = session.execute(
        select(
            ChannelAccount.id,
            ChannelAccount.shop_id,
            ChannelAccount.account_name,
            ChannelAccount.shop_alias,
            ChannelAccount.status,
        )
        .where(
            ChannelAccount.platform == "tiktok",
            text(authorized_shop_clause()),
        )
        .order_by(ChannelAccount.shop_id)
    ).all()
    return [
        SyncJobShopOut(
            shop_pk=row.id,
            shop_id=row.shop_id,
            account_name=row.account_name,
            shop_alias=row.shop_alias,
            status=row.status,
        )
        for row in rows
        if row.shop_id and not row.shop_id.startswith(NON_PRODUCTION_SHOP_PREFIXES)
    ]


def _build_status(
    job_name: str,
    interval_seconds: int | None,
    last: SyncJob | None,
    now: datetime,
    thresholds: StatusLightThresholds = DEFAULT_THRESHOLDS,
) -> SyncJobStatusOut:
    last_run_at = _as_utc(last.started_at) if last is not None else None
    last_finished_at = (
        _as_utc(last.finished_at)
        if last is not None and last.finished_at is not None
        else None
    )
    lag_seconds: float | None = None
    cycles_late: float | None = None
    next_expected_at: datetime | None = None
    if last_run_at is None:
        severity = "unknown"
    else:
        lag_seconds = (now - last_run_at).total_seconds()
        if interval_seconds:
            next_expected_at = last_run_at + timedelta(seconds=interval_seconds)
            cycles_late = lag_seconds / interval_seconds
            if cycles_late >= thresholds.cycle_crit:
                severity = "crit"
            elif cycles_late >= thresholds.cycle_warn:
                severity = "warn"
            else:
                severity = "ok"
        else:
            severity = "unknown"
    return SyncJobStatusOut(
        job_name=job_name,
        interval_seconds=interval_seconds,
        last_run_at=last_run_at,
        last_finished_at=last_finished_at,
        last_status=last.status if last is not None else None,
        # Scheduler exceptions can contain upstream bodies and credentials.
        # Keep the audit fact in storage; publish presence, never its raw text.
        last_error=(
            "最近一次运行存在错误；详细信息不公开"
            if last is not None and last.error_message
            else None
        ),
        next_expected_at=next_expected_at,
        lag_seconds=lag_seconds,
        cycles_late=cycles_late,
        severity=severity,
    )


@router.get("/status", response_model=SyncStatusOut)
def sync_status(session: SessionDep) -> SyncStatusOut:
    """返回每个注册周期作业的最近同步时间 / 预计下次同步 / 红灯判定。"""
    latest_by_name = _latest_sync_jobs(session)
    thresholds = load_status_light_thresholds(session)

    now = datetime.now(UTC)
    out: list[SyncJobStatusOut] = []
    # 注册表里的 job（排序稳定）。
    for name in sorted(JOBS):
        out.append(
            _build_status(
                name,
                JOBS[name].interval_seconds,
                latest_by_name.get(name),
                now,
                thresholds,
            )
        )
    # DB 里出现但注册表没有的 job（历史残留），周期未知 → 不参与红灯判定。
    for name in sorted(set(latest_by_name) - set(JOBS)):
        out.append(_build_status(name, None, latest_by_name[name], now, thresholds))

    return SyncStatusOut(server_time=now, jobs=out)


@router.get(
    "/jobs", response_model=SyncJobsOut, dependencies=[Depends(_require_readwrite)]
)
def sync_jobs(session: SessionDep) -> SyncJobsOut:
    """返回周期任务定义、启停状态、最近运行状态和可选店铺。"""
    runs = {
        row.job_name: LatestRunOut(run_id=row.id, source=row.source, status=row.status)
        for row in session.execute(text("""
            SELECT DISTINCT ON (job_name) job_name,id,source,status
            FROM integration.sync_runs
            ORDER BY job_name,(status IN ('queued','running','needs_review')) DESC,id DESC
        """))
    }
    latest_by_name = _latest_sync_jobs(session)
    controls = get_job_control_values(session)
    thresholds = load_status_light_thresholds(session)
    now = datetime.now(UTC)
    jobs = [
        SyncJobDefinitionOut(
            job_name=name,
            module_path=spec.module_path,
            entrypoint=spec.entrypoint,
            interval_seconds=spec.interval_seconds,
            queued=spec.queued,
            latest_run=runs.get(name),
            is_tiktok=spec.is_tiktok,
            enabled=controls.get(name) != CONTROL_DISABLED,
            scope_type="tiktok_shop" if spec.is_tiktok else "system",
            last_status=_build_status(
                name, spec.interval_seconds, latest_by_name.get(name), now, thresholds
            ),
        )
        for name, spec in sorted(JOBS.items())
    ]
    return SyncJobsOut(
        server_time=now,
        jobs=jobs,
        tiktok_shops=_list_tiktok_shops(session),
    )
