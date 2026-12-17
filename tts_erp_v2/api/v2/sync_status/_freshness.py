"""数据源新鲜度评估（阈值、严重级与各来源判定）及 /freshness、/freshness-overview 端点。"""


from __future__ import annotations


from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import SessionDep
from tts_erp_v2.commerce.shop_access import (
    require_authorized_shop,
)
from tts_erp_v2.db.models import ChannelAccount
from tts_erp_v2.db.models.integration import SyncCursor, SyncJob
from tts_erp_v2.db.models.plugin import AdCampaign, AdDaily, AdSyncRun
from tts_erp_v2.sync_worker.registry import JOBS
from tts_erp_v2.sync_worker.status_lights import (
    DEFAULT_THRESHOLDS,
    StatusLightThresholds,
    load_status_light_thresholds,
)


from ._dashboard import SyncJobShopOut, _as_utc, _build_status, _list_tiktok_shops
from ._router import router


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
