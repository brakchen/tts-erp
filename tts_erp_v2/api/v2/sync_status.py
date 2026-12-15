"""/v2/sync/* — sync-worker 作业同步状态与调度管理。

供 dashboard「数据同步状态」卡片消费：对每个已注册的周期作业
（``tts_erp_v2.sync_worker.scheduler.JOBS``）返回最近一次运行时间、
按周期推算的下次预计运行时间、以及落后周期数。

红灯规则（2026-09-28 用户需求）：最近一次同步时间落后 **≥2 个周期**
（``now - last_run_at >= 2 * interval_seconds``）→ ``severity="crit"``；
落后 ≥1 个周期 → ``"warn"``；一个周期内 → ``"ok"``；从未运行 → ``"unknown"``。
周期黄/红灯阈值与各 staleness 时长自 2026-12-11 起读运行配置
``sync.status_lights.v1``（``sync_worker.status_lights``，未发布时回退
代码默认值），不再硬编码。

数据来源
--------
* 周期注册表：``sync_worker.scheduler.JOBS``（job_name → interval_seconds，
  单一真相源——不在本模块复制间隔配置）。
* 运行记录：``integration.sync_jobs``（每次 run 一行，tiktok 类作业按
  shop 扇出多行，这里按 job_name 聚合取最新一行）。

同步 worker 只写 sync_jobs 不读本端点；本端点只读，无任何上游外呼。

``GET /v2/sync/freshness`` 给 SPU ROI 页头用：当前店铺的广告 / 订单 / 物流
最近同步时间，以及妙手流水线最近一次成功同步。广告消耗优先取已完成 T+0
轮次的最大源观察时间，旧数据回退到事实最近写入，使用独立 2 小时 stale 阈值。
其他页头数据源仍在距最近同步超过 48 小时时返回 ``crit``，48 小时内返回 ``ok``，
无同步时间为 ``unknown``；不显示黄色，单次失败不改变颜色。``stale_48h`` 固定为
字面 48 小时口径（契约见 ``docs/api/external-api.md``），与各来源自己的
severity 阈值解耦：severity 可能用更短阈值判红灯（如广告消耗 2 小时），但
``stale_48h`` 只在距最近同步超过 48 小时时为 ``true``，前端只按它弹
「已超过 48 小时」持久提醒。

``GET /v2/sync/freshness-overview`` 给经营驾驶舱顶部「数据同步进度」区块用：
全店铺视角的广告消耗（已完成轮次最大源观察时间，旧数据回退事实写入，2 小时规则）/ 广告状态
（``plugin.ad_campaigns`` campaign 快照最近接收，2 小时规则，2026-12-12 用户确认
数据源——与 SPU ROI「投广中」同源，不再看已停止上报的 ``plugin.ad_today``）/
订单 / 售后 / 汇率五类。订单、汇率按注册表周期判灯（与 ``/v2/sync/status``
同一套）；售后按最近一次成功同步超过 12 小时判滞后（2026-12-11 用户要求，
周期判灯太敏感）。各阈值均读运行配置 ``sync.status_lights.v1``。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, computed_field
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import SessionDep, require_role_at_least
from tts_erp_v2.commerce.shop_access import (
    authorized_shop_clause,
    require_authorized_shop,
)
from tts_erp_v2.db.models import ChannelAccount
from tts_erp_v2.db.models.integration import SyncCursor, SyncJob
from tts_erp_v2.db.models.plugin import AdCampaign, AdDaily, AdSyncRun
from tts_erp_v2.sync_worker.controls import CONTROL_DISABLED, get_job_control_values
from tts_erp_v2.sync_worker.registry import JOBS
from tts_erp_v2.sync_worker.shops import NON_PRODUCTION_SHOP_PREFIXES
from tts_erp_v2.sync_worker.status_lights import (
    DEFAULT_THRESHOLDS,
    StatusLightThresholds,
    load_status_light_thresholds,
)

router = APIRouter(prefix="/v2/sync", tags=["sync"])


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


# 按店归因的 sync_jobs.extra.shop_id 从本次改动才开始写。只回看近期，
# 避免历史无 shop_id 的行把「没有归因记录」扫成全表。
_JOB_LOOKBACK = timedelta(days=14)
# 亮灯阈值的代码默认值，与 sync_worker.status_lights.DEFAULT_THRESHOLDS 一致；
# 运行时已发布配置 sync.status_lights.v1 时以配置为准（2026-12-11 用户要求）。
_STALE_THRESHOLD = DEFAULT_THRESHOLDS.default_stale_after
_AD_STATUS_STALE_AFTER = DEFAULT_THRESHOLDS.ad_status_stale_after
_AD_SPEND_STALE_AFTER = timedelta(hours=2)
_AFTER_SALES_STALE_AFTER = DEFAULT_THRESHOLDS.after_sales_stale_after


class ShopFreshnessOut(BaseModel):
    shop_id: str
    name: str
    synced_at: datetime | None
    severity: str


class ShopSummaryOut(BaseModel):
    shops: list[ShopFreshnessOut]
    healthy: int
    badge: str
    threshold_minutes: int


class FreshnessSourceOut(BaseModel):
    """一个数据源的最近同步时间。"""

    key: str
    label: str
    synced_at: datetime | None
    #: shop = 当前店铺；system = 不按店拆（妙手账号级流水线）。
    scope: str
    #: job = sync_jobs 成功完成时间；cursor = 该店游标更新时间；
    #: runs = 已完成广告轮次最大源观察时间；rows = 广告事实最近写入；none = 没有可展示的时间。
    basis: str
    job_name: str | None = None
    last_status: str | None = None
    severity: str
    detail: str | None = None
    #: 字面 48 小时口径（距最近同步 >48h），与各来源自己的 severity 阈值
    #: （如广告 2 小时）解耦；前端只按它弹「已超过 48 小时」滞后提醒。
    stale_48h: bool
    shop_summary: ShopSummaryOut | None = None


class SyncFreshnessOut(BaseModel):
    server_time: datetime
    shop_pk: int
    shop_id: str
    sources: list[FreshnessSourceOut]


def _freshness_severity(
    synced_at: datetime | None,
    now: datetime,
    stale_after: timedelta = _STALE_THRESHOLD,
) -> str:
    """Header sources turn red only after ``stale_after`` without a sync."""
    if synced_at is None:
        return "unknown"
    return "crit" if now - _as_utc(synced_at) > stale_after else "ok"


def _is_stale_48h(synced_at: datetime | None, now: datetime) -> bool:
    if synced_at is None:
        return False
    return now - _as_utc(synced_at) > _STALE_THRESHOLD


def _latest_attributed_job(
    session: Session,
    *,
    job_name: str,
    shop_id: str,
    status: str | None,
    now: datetime,
) -> SyncJob | None:
    filters = [
        SyncJob.job_name == job_name,
        SyncJob.extra["shop_id"].astext == shop_id,
        SyncJob.started_at >= now - _JOB_LOOKBACK,
    ]
    if status is not None:
        filters.append(SyncJob.status == status)
    return session.execute(
        select(SyncJob).where(*filters).order_by(SyncJob.started_at.desc()).limit(1)
    ).scalar_one_or_none()


def _cursor_updated_at(
    session: Session, job_name: str, shop_id: str
) -> datetime | None:
    stamp = session.execute(
        select(SyncCursor.updated_at).where(
            SyncCursor.job_name == job_name,
            SyncCursor.scope == shop_id,
        )
    ).scalar_one_or_none()
    return _as_utc(stamp) if stamp is not None else None


def _job_synced_at(row: SyncJob | None) -> datetime | None:
    if row is None:
        return None
    stamp = row.finished_at if row.finished_at is not None else row.started_at
    return _as_utc(stamp)


def _failed_after(latest: SyncJob | None, success: SyncJob | None) -> bool:
    if latest is None or latest.status != "failed":
        return False
    if success is None:
        return True
    return _as_utc(latest.started_at) > _as_utc(success.started_at)


def _source(
    *,
    key: str,
    label: str,
    scope: str,
    synced_at: datetime | None,
    basis: str,
    job_name: str | None,
    last_status: str | None,
    now: datetime,
    failed_recently: bool,
    detail: str,
    stale_after: timedelta = _STALE_THRESHOLD,
) -> FreshnessSourceOut:
    severity = _freshness_severity(synced_at, now, stale_after)
    if failed_recently:
        detail = f"{detail} · 最近一次运行失败"
    return FreshnessSourceOut(
        key=key,
        label=label,
        synced_at=_as_utc(synced_at) if synced_at is not None else None,
        scope=scope,
        basis=basis,
        job_name=job_name,
        last_status=last_status,
        severity=severity,
        detail=detail,
        stale_48h=_is_stale_48h(synced_at, now),
    )


def _shop_job_source(
    session: Session,
    *,
    key: str,
    label: str,
    job_name: str,
    shop_id: str,
    now: datetime,
    stale_after: timedelta = _STALE_THRESHOLD,
) -> FreshnessSourceOut:
    success = _latest_attributed_job(
        session, job_name=job_name, shop_id=shop_id, status="succeeded", now=now
    )
    latest = _latest_attributed_job(
        session, job_name=job_name, shop_id=shop_id, status=None, now=now
    )
    synced_at = _job_synced_at(success)
    if synced_at is not None:
        basis = "job"
        detail = "最近一次成功同步"
    else:
        synced_at = _cursor_updated_at(session, job_name, shop_id)
        if synced_at is not None:
            basis = "cursor"
            detail = "游标更新时间（作业尚未按店归因）"
        else:
            basis = "none"
            detail = "尚未同步"
    return _source(
        key=key,
        label=label,
        scope="shop",
        synced_at=synced_at,
        basis=basis,
        job_name=job_name,
        last_status=latest.status if latest is not None else None,
        now=now,
        failed_recently=_failed_after(latest, success),
        stale_after=stale_after,
        detail=detail,
    )


def _latest_completed_ad_run(
    session: Session, shop_id: str | None
) -> datetime | None:
    stmt = select(func.max(AdSyncRun.observed_at)).where(
        AdSyncRun.completed_at.is_not(None)
    )
    if shop_id is not None:
        stmt = stmt.where(AdSyncRun.seller_id == shop_id)
    stamp = session.execute(stmt).scalar_one()
    return _as_utc(stamp) if stamp is not None else None


def _ads_synced_at(session: Session, shop_id: str | None) -> datetime | None:
    """Latest completed collection observation, with legacy fact-row fallback."""
    stamp = _latest_completed_ad_run(session, shop_id)
    if stamp is not None:
        return stamp
    stmt = select(func.max(AdDaily.updated_at))
    if shop_id is not None:
        stmt = stmt.where(AdDaily.seller_id == shop_id)
    legacy_stamp = session.execute(stmt).scalar_one()
    return _as_utc(legacy_stamp) if legacy_stamp is not None else None


def _ads_source(
    session: Session,
    shop_id: str,
    now: datetime,
    stale_after: timedelta = _STALE_THRESHOLD,
) -> FreshnessSourceOut:
    synced_at = _ads_synced_at(session, shop_id)
    has_completed_run = _latest_completed_ad_run(session, shop_id) is not None
    return _source(
        key="ads",
        label="广告",
        scope="shop",
        synced_at=synced_at,
        basis="runs" if has_completed_run else ("rows" if synced_at is not None else "none"),
        job_name=None,
        last_status=None,
        now=now,
        failed_recently=False,
        stale_after=stale_after,
        detail=(
            "最近完成广告轮次的源观察时间"
            if has_completed_run
            else ("该店广告事实最近写入" if synced_at is not None else "尚未写入广告数据")
        ),
    )


def _latest_miaoshou(
    session: Session, *, status: str | None, now: datetime
) -> SyncJob | None:
    names = [name for name in JOBS if name.startswith("miaoshou.")]
    filters = [
        SyncJob.job_name.in_(names),
        SyncJob.started_at >= now - _JOB_LOOKBACK,
    ]
    if status is not None:
        filters.append(SyncJob.status == status)
    return session.execute(
        select(SyncJob).where(*filters).order_by(SyncJob.started_at.desc()).limit(1)
    ).scalar_one_or_none()


def _miaoshou_source(
    session: Session,
    now: datetime,
    stale_after: timedelta = _STALE_THRESHOLD,
) -> FreshnessSourceOut:
    success = _latest_miaoshou(session, status="succeeded", now=now)
    latest = _latest_miaoshou(session, status=None, now=now)
    synced_at = _job_synced_at(success)
    job_name = success.job_name if success is not None else None
    if synced_at is not None:
        basis = "job"
        detail = f"最近成功：{job_name}"
    else:
        basis = "none"
        detail = "尚未同步"
    return _source(
        key="miaoshou",
        label="妙手",
        scope="system",
        synced_at=synced_at,
        basis=basis,
        job_name=job_name,
        last_status=latest.status if latest is not None else None,
        now=now,
        failed_recently=_failed_after(latest, success),
        stale_after=stale_after,
        detail=detail,
    )


class FreshnessOverviewOut(BaseModel):
    """经营驾驶舱顶部「数据同步进度」：全店铺视角的四类数据源。"""

    server_time: datetime
    sources: list[FreshnessSourceOut]


def _latest_job_run(
    session: Session, *, job_name: str, status: str | None
) -> SyncJob | None:
    """Latest sync_jobs row for a job_name across all shops."""
    filters = [SyncJob.job_name == job_name]
    if status is not None:
        filters.append(SyncJob.status == status)
    return session.execute(
        select(SyncJob).where(*filters).order_by(SyncJob.started_at.desc()).limit(1)
    ).scalar_one_or_none()


def _overview_job_source(
    session: Session,
    *,
    key: str,
    label: str,
    job_name: str,
    now: datetime,
    thresholds: StatusLightThresholds = DEFAULT_THRESHOLDS,
    stale_after: timedelta | None = None,
) -> FreshnessSourceOut:
    """System-scope job source: synced_at 取最近一次成功。

    severity 默认用注册表周期红灯规则（阈值取 ``thresholds``）；传入
    ``stale_after`` 时改用「距最近一次成功超过该时长即 crit」规则
    （与广告事实的 staleness 同一套）。
    """
    spec = JOBS.get(job_name)
    latest = _latest_job_run(session, job_name=job_name, status=None)
    success = _latest_job_run(session, job_name=job_name, status="succeeded")
    synced_at = _job_synced_at(success)
    if stale_after is None:
        severity = _build_status(
            job_name,
            spec.interval_seconds if spec is not None else None,
            latest,
            now,
            thresholds,
        ).severity
    else:
        severity = _freshness_severity(synced_at, now, stale_after)
    detail = "最近一次成功同步" if synced_at is not None else "尚未同步"
    if _failed_after(latest, success):
        detail = f"{detail} · 最近一次运行失败"
    return FreshnessSourceOut(
        key=key,
        label=label,
        synced_at=synced_at,
        scope="system",
        basis="job" if synced_at is not None else "none",
        job_name=job_name,
        last_status=latest.status if latest is not None else None,
        severity=severity,
        detail=detail,
        stale_48h=_is_stale_48h(synced_at, now),
    )


def _ad_summary(
    shops: list[SyncJobShopOut],
    stamps: dict[str, datetime],
    now: datetime,
    stale_after: timedelta,
    *,
    key: str,
    label: str,
    table: str,
    runs: dict[str, datetime] | None = None,
) -> FreshnessSourceOut:
    rows = []
    for shop in shops:
        stamp = stamps.get(shop.shop_id)
        synced = _as_utc(stamp) if stamp is not None else None
        rows.append(ShopFreshnessOut(
            shop_id=shop.shop_id,
            name=shop.shop_alias or shop.account_name or shop.shop_id,
            synced_at=synced,
            severity=_freshness_severity(synced, now, stale_after),
        ))
    priority = {"crit": 0, "unknown": 1, "ok": 2}
    rows.sort(key=lambda row: (priority[row.severity], row.name))
    healthy = sum(row.severity == "ok" for row in rows)
    latest = max((row for row in rows if row.synced_at is not None),
                 key=lambda row: row.synced_at or now, default=None)
    if latest is None:
        severity, badge = "unknown", "暂无数据"
    elif healthy == len(rows):
        severity, badge = "ok", "正常"
    elif all(row.severity == "crit" for row in rows):
        severity, badge = "crit", "全部超时"
    else:
        severity, badge = "warn", f"{len(rows) - healthy} 店异常"
    synced_at = latest.synced_at if latest else None
    from_run = latest and runs and latest.shop_id in runs
    return FreshnessSourceOut(
        key=key, label=label, scope="system", synced_at=synced_at,
        basis="runs" if from_run else ("rows" if latest else "none"),
        severity=severity, stale_48h=_is_stale_48h(synced_at, now),
        detail="最近完成广告轮次的源观察时间" if from_run else f"{table} 最近写入",
        shop_summary=ShopSummaryOut(
            shops=rows, healthy=healthy, badge=badge,
            threshold_minutes=int(stale_after.total_seconds() / 60),
        ),
    )


def _ad_overviews(
    session: Session, now: datetime, status_threshold: timedelta
) -> list[FreshnessSourceOut]:
    shops = _list_tiktok_shops(session)
    ids = [shop.shop_id for shop in shops]
    runs = {seller: stamp for seller, stamp in session.execute(
        select(AdSyncRun.seller_id, func.max(AdSyncRun.observed_at))
        .where(AdSyncRun.completed_at.is_not(None), AdSyncRun.seller_id.in_(ids))
        .group_by(AdSyncRun.seller_id)
    )}
    # Only read legacy facts for sellers without a completed run.
    missing = [seller for seller in ids if seller not in runs]
    spend = runs.copy()
    if missing:
        spend.update({seller: stamp for seller, stamp in session.execute(
            select(AdDaily.seller_id, func.max(AdDaily.updated_at))
            .where(AdDaily.seller_id.in_(missing)).group_by(AdDaily.seller_id)
        )})
    campaigns = {seller: stamp for seller, stamp in session.execute(
        select(AdCampaign.seller_id, func.max(AdCampaign.received_at))
        .where(AdCampaign.seller_id.in_(ids)).group_by(AdCampaign.seller_id)
    )}
    return [
        _ad_summary(shops, spend, now, _AD_SPEND_STALE_AFTER, key="ad_daily",
                    label="广告消耗", table="plugin.ad_daily", runs=runs),
        _ad_summary(shops, campaigns, now, status_threshold, key="ad_status",
                    label="广告状态", table="plugin.ad_campaigns"),
    ]


@router.get("/freshness-overview", response_model=FreshnessOverviewOut)
def sync_freshness_overview(session: SessionDep) -> FreshnessOverviewOut:
    """全店铺视角：广告 / 订单 / 售后 / 汇率的最近同步时间。只读，零上游外呼。"""
    thresholds = load_status_light_thresholds(session)
    now = datetime.now(UTC)
    sources = [
        *_ad_overviews(session, now, thresholds.ad_status_stale_after),
        _overview_job_source(
            session, key="orders", label="订单", job_name="tiktok.orders", now=now,
            thresholds=thresholds,
        ),
        _overview_job_source(
            session,
            key="after_sales",
            label="售后",
            job_name="tiktok.after_sales",
            now=now,
            thresholds=thresholds,
            stale_after=thresholds.after_sales_stale_after,
        ),
        _overview_job_source(
            session, key="fx", label="汇率", job_name="fx.sync", now=now,
            thresholds=thresholds,
        ),
    ]
    return FreshnessOverviewOut(server_time=now, sources=sources)


@router.get("/freshness", response_model=SyncFreshnessOut)
def sync_freshness(
    session: SessionDep,
    shop_pk: int = Query(..., ge=1),
) -> SyncFreshnessOut:
    """当前店铺四类数据的最近同步时间。只读，零上游外呼。"""
    require_authorized_shop(session, shop_pk=shop_pk)
    shop = session.execute(
        select(ChannelAccount).where(
            ChannelAccount.id == shop_pk,
            ChannelAccount.platform == "tiktok",
        )
    ).scalar_one_or_none()
    if shop is None:
        raise HTTPException(status_code=404, detail="shop not found")

    now = datetime.now(UTC)
    thresholds = load_status_light_thresholds(session)
    sources = [
        _ads_source(session, shop.shop_id, now, _AD_SPEND_STALE_AFTER),
        _shop_job_source(
            session,
            key="orders",
            label="订单",
            job_name="tiktok.orders",
            shop_id=shop.shop_id,
            now=now,
            stale_after=thresholds.default_stale_after,
        ),
        _shop_job_source(
            session,
            key="logistics",
            label="物流",
            job_name="tiktok.logistics",
            shop_id=shop.shop_id,
            now=now,
            stale_after=thresholds.default_stale_after,
        ),
        _miaoshou_source(session, now, thresholds.default_stale_after),
    ]
    return SyncFreshnessOut(
        server_time=now,
        shop_pk=shop.id,
        shop_id=shop.shop_id,
        sources=sources,
    )


__all__ = ["router"]
