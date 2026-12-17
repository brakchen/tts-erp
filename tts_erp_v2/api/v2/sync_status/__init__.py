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

from ._dashboard import CONTROL_DISABLED as CONTROL_DISABLED
from ._dashboard import DEFAULT_THRESHOLDS as DEFAULT_THRESHOLDS
from ._dashboard import JOBS as JOBS
from ._dashboard import NON_PRODUCTION_SHOP_PREFIXES as NON_PRODUCTION_SHOP_PREFIXES
from ._dashboard import UTC as UTC
from ._dashboard import BaseModel as BaseModel
from ._dashboard import ChannelAccount as ChannelAccount
from ._dashboard import Depends as Depends
from ._dashboard import LatestRunOut as LatestRunOut
from ._dashboard import Request as Request
from ._dashboard import Session as Session
from ._dashboard import SessionDep as SessionDep
from ._dashboard import StatusLightThresholds as StatusLightThresholds
from ._dashboard import SyncJob as SyncJob
from ._dashboard import SyncJobDefinitionOut as SyncJobDefinitionOut
from ._dashboard import SyncJobShopOut as SyncJobShopOut
from ._dashboard import SyncJobsOut as SyncJobsOut
from ._dashboard import SyncJobStatusOut as SyncJobStatusOut
from ._dashboard import SyncStatusOut as SyncStatusOut
from ._dashboard import _as_utc as _as_utc
from ._dashboard import _build_status as _build_status
from ._dashboard import _latest_sync_jobs as _latest_sync_jobs
from ._dashboard import _list_tiktok_shops as _list_tiktok_shops
from ._dashboard import _require_readwrite as _require_readwrite
from ._dashboard import authorized_shop_clause as authorized_shop_clause
from ._dashboard import computed_field as computed_field
from ._dashboard import datetime as datetime
from ._dashboard import distinct_on as distinct_on
from ._dashboard import get_job_control_values as get_job_control_values
from ._dashboard import load_status_light_thresholds as load_status_light_thresholds
from ._dashboard import require_role_at_least as require_role_at_least
from ._dashboard import select as select
from ._dashboard import sync_jobs as sync_jobs
from ._dashboard import sync_status as sync_status
from ._dashboard import text as text
from ._dashboard import timedelta as timedelta
from ._freshness import _AD_SPEND_STALE_AFTER as _AD_SPEND_STALE_AFTER
from ._freshness import _AD_STATUS_STALE_AFTER as _AD_STATUS_STALE_AFTER
from ._freshness import _AFTER_SALES_STALE_AFTER as _AFTER_SALES_STALE_AFTER
from ._freshness import _JOB_LOOKBACK as _JOB_LOOKBACK
from ._freshness import _STALE_THRESHOLD as _STALE_THRESHOLD
from ._freshness import AdCampaign as AdCampaign
from ._freshness import AdDaily as AdDaily
from ._freshness import AdSyncRun as AdSyncRun
from ._freshness import FreshnessOverviewOut as FreshnessOverviewOut
from ._freshness import FreshnessSourceOut as FreshnessSourceOut
from ._freshness import HTTPException as HTTPException
from ._freshness import Query as Query
from ._freshness import ShopFreshnessOut as ShopFreshnessOut
from ._freshness import ShopSummaryOut as ShopSummaryOut
from ._freshness import SyncCursor as SyncCursor
from ._freshness import SyncFreshnessOut as SyncFreshnessOut
from ._freshness import _ad_overviews as _ad_overviews
from ._freshness import _ad_summary as _ad_summary
from ._freshness import _ads_source as _ads_source
from ._freshness import _ads_synced_at as _ads_synced_at
from ._freshness import _cursor_updated_at as _cursor_updated_at
from ._freshness import _failed_after as _failed_after
from ._freshness import _freshness_severity as _freshness_severity
from ._freshness import _is_stale_48h as _is_stale_48h
from ._freshness import _job_synced_at as _job_synced_at
from ._freshness import _latest_attributed_job as _latest_attributed_job
from ._freshness import _latest_completed_ad_run as _latest_completed_ad_run
from ._freshness import _latest_job_run as _latest_job_run
from ._freshness import _latest_miaoshou as _latest_miaoshou
from ._freshness import _miaoshou_source as _miaoshou_source
from ._freshness import _overview_job_source as _overview_job_source
from ._freshness import _shop_job_source as _shop_job_source
from ._freshness import _source as _source
from ._freshness import func as func
from ._freshness import require_authorized_shop as require_authorized_shop
from ._freshness import sync_freshness as sync_freshness
from ._freshness import sync_freshness_overview as sync_freshness_overview
from ._router import APIRouter as APIRouter
from ._router import annotations as annotations
from ._router import router

__all__ = ["router"]
