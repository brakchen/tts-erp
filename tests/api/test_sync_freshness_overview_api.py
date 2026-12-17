"""GET /v2/sync/freshness-overview — 经营驾驶舱顶部五类同步进度。

全店铺视角：广告消耗优先取 completed runs 最大源观察时间（旧数据回退事实写入，
独立 2h 规则）；广告状态取
plugin.ad_campaigns campaign 快照最近接收（2h 规则，2026-12-12 用户确认
数据源）；订单 / 汇率取 sync_jobs 最近一次成功（注册表周期红灯规则）；
售后取最近一次成功，超过 12 小时才算滞后（2026-12-11 用户要求）。

共享 DB 注意事项：测试库可能有其他用例写入的同 job_name 行，所以集成断言
用「>= 种子时间」而非精确相等；「从未运行」分支用注册表外的探针 job 走
纯函数式调用覆盖。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from tts_erp_v2.api.v2.sync_status import (
    _AD_SPEND_STALE_AFTER,
    _AD_STATUS_STALE_AFTER,
    _AFTER_SALES_STALE_AFTER,
    SyncJobShopOut,
    _ad_summary,
    _freshness_severity,
    _overview_job_source,
)
from tts_erp_v2.db.models.integration import SyncJob
from tts_erp_v2.db.models.plugin import AdCampaign, AdDaily

SHOP_ID = "TEST_freshness_overview_shop"
PROBE = "TEST_sync_freshness_overview"

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]


@pytest.fixture()
def seeded(db_engine) -> Iterator[dict[str, datetime]]:
    """Seed recent succeeded/failed job rows and ad fact rows; wipe after."""
    now = datetime.now(UTC)
    stamps = {
        "orders_ok": now - timedelta(minutes=2),
        "after_sales_ok": now - timedelta(minutes=10),
        "after_sales_failed": now - timedelta(minutes=1),
        "fx_ok": now - timedelta(minutes=3),
        "ad_at": now - timedelta(minutes=4),
    }

    def _job(job_name: str, status: str, started_at: datetime) -> SyncJob:
        return SyncJob(
            job_name=job_name,
            status=status,
            started_at=started_at,
            finished_at=started_at + timedelta(seconds=20),
            extra={"probe": PROBE, "shop_id": SHOP_ID},
        )

    with Session(db_engine) as sess:
        _wipe(sess)
        sess.add_all(
            [
                _job("tiktok.orders", "succeeded", stamps["orders_ok"]),
                _job("tiktok.after_sales", "succeeded", stamps["after_sales_ok"]),
                _job("tiktok.after_sales", "failed", stamps["after_sales_failed"]),
                _job("fx.sync", "succeeded", stamps["fx_ok"]),
                AdDaily(
                    seller_id=SHOP_ID,
                    advertiser_id="TEST_adv",
                    campaign_id="TEST_c",
                    product_id="TEST_p",
                    endpoint="TEST_ep",
                    day=date(2026, 10, 1),
                    updated_at=stamps["ad_at"],
                ),
                AdCampaign(
                    seller_id=SHOP_ID,
                    advertiser_id="TEST_adv",
                    campaign_id="TEST_c",
                    raw_data={},
                    observed_at=stamps["ad_at"],
                    received_at=stamps["ad_at"],
                    source_endpoint="/oec_ads/shopping/v1/oec/stat/post_campaign_list",
                    snapshot_id="TEST_snap",
                ),
            ]
        )
        sess.commit()
    yield stamps
    with Session(db_engine) as sess:
        _wipe(sess)
        sess.commit()


def _wipe(sess: Session) -> None:
    sess.execute(delete(SyncJob).where(SyncJob.extra["probe"].astext == PROBE))
    sess.execute(delete(AdDaily).where(AdDaily.seller_id == SHOP_ID))
    sess.execute(delete(AdCampaign).where(AdCampaign.seller_id == SHOP_ID))


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value)


@pytest.mark.parametrize(
    ("lag", "expected"),
    [
        (timedelta(minutes=30), "ok"),
        (timedelta(hours=2), "ok"),
        (timedelta(hours=2, microseconds=1), "crit"),
        (timedelta(hours=5), "crit"),
    ],
)
def test_ad_status_severity_turns_red_over_two_hours(
    lag: timedelta, expected: str
) -> None:
    """广告状态（plugin.ad_campaigns 快照）超过 2 小时未写入即 crit（2026-12-11 用户要求）。"""
    now = datetime(2026, 12, 11, 12, tzinfo=UTC)
    assert _AD_STATUS_STALE_AFTER == timedelta(hours=2)
    assert _freshness_severity(now - lag, now, _AD_STATUS_STALE_AFTER) == expected


def test_ad_spend_uses_independent_two_hour_stale_threshold() -> None:
    now = datetime(2026, 12, 13, 12, tzinfo=UTC)
    assert _AD_SPEND_STALE_AFTER == timedelta(hours=2)
    assert _freshness_severity(
        now - timedelta(hours=2), now, _AD_SPEND_STALE_AFTER
    ) == "ok"
    assert _freshness_severity(
        now - timedelta(hours=2, microseconds=1), now, _AD_SPEND_STALE_AFTER
    ) == "crit"


@pytest.mark.parametrize(
    ("lag", "expected"),
    [
        (timedelta(minutes=30), "ok"),
        (timedelta(hours=12), "ok"),
        (timedelta(hours=12, microseconds=1), "crit"),
        (timedelta(days=2), "crit"),
    ],
)
def test_after_sales_severity_turns_red_over_twelve_hours(
    lag: timedelta, expected: str
) -> None:
    """售后距最近一次成功超过 12 小时才算滞后（2026-12-11 用户要求）。"""
    now = datetime(2026, 12, 11, 12, tzinfo=UTC)
    assert _AFTER_SALES_STALE_AFTER == timedelta(hours=12)
    assert _freshness_severity(now - lag, now, _AFTER_SALES_STALE_AFTER) == expected


def test_overview_job_source_stale_after_uses_success_time(db_engine) -> None:
    """传入 stale_after 时按最近一次成功判灯，不走注册表周期规则。"""
    job_name = "TEST_freshness_overview_stale_after"
    now = datetime.now(UTC)

    def _seed(lag: timedelta) -> None:
        with Session(db_engine) as sess:
            sess.execute(delete(SyncJob).where(SyncJob.job_name == job_name))
            sess.add(
                SyncJob(
                    job_name=job_name,
                    status="succeeded",
                    started_at=now - lag,
                    finished_at=now - lag + timedelta(seconds=20),
                    extra={"probe": PROBE},
                )
            )
            sess.commit()

    try:
        _seed(timedelta(hours=1))
        with Session(db_engine) as sess:
            out = _overview_job_source(
                sess,
                key="probe",
                label="探针",
                job_name=job_name,
                now=now,
                stale_after=_AFTER_SALES_STALE_AFTER,
            )
        assert out.severity == "ok"

        _seed(timedelta(hours=13))
        with Session(db_engine) as sess:
            out = _overview_job_source(
                sess,
                key="probe",
                label="探针",
                job_name=job_name,
                now=now,
                stale_after=_AFTER_SALES_STALE_AFTER,
            )
        assert out.severity == "crit"
    finally:
        with Session(db_engine) as sess:
            sess.execute(delete(SyncJob).where(SyncJob.job_name == job_name))
            sess.commit()


def test_overview_thresholds_come_from_runtime_config(db_engine) -> None:
    """已发布 sync.status_lights.v1 时判灯阈值以配置为准（2026-12-11 用户要求）。"""
    from tts_erp_v2.db.models.config import (
        RuntimeConfigItem,
        RuntimeConfigRevision,
    )
    from tts_erp_v2.sync_worker.status_lights import (
        STATUS_LIGHTS_CONFIG_KEY,
        load_status_light_thresholds,
    )

    job_name = "TEST_freshness_overview_config"
    now = datetime.now(UTC)
    with Session(db_engine) as sess:
        sess.execute(delete(SyncJob).where(SyncJob.job_name == job_name))
        sess.execute(
            delete(RuntimeConfigRevision).where(
                RuntimeConfigRevision.config_key == STATUS_LIGHTS_CONFIG_KEY
            )
        )
        sess.execute(
            delete(RuntimeConfigItem).where(
                RuntimeConfigItem.config_key == STATUS_LIGHTS_CONFIG_KEY
            )
        )
        sess.add(
            SyncJob(
                job_name=job_name,
                status="succeeded",
                started_at=now - timedelta(hours=2),
                finished_at=now - timedelta(hours=2) + timedelta(seconds=20),
                extra={"probe": PROBE},
            )
        )
        sess.add(
            RuntimeConfigItem(
                config_key=STATUS_LIGHTS_CONFIG_KEY,
                display_name="TEST_定时任务亮灯阈值",
                json_schema={"type": "object"},
                draft_version=1,
                published_version=1,
            )
        )
        sess.add(
            RuntimeConfigRevision(
                config_key=STATUS_LIGHTS_CONFIG_KEY,
                version=1,
                payload={"afterSalesStaleHours": 1},
                rollout=[],
                created_by="TEST_freshness_overview",
            )
        )
        sess.commit()
    try:
        with Session(db_engine) as sess:
            thresholds = load_status_light_thresholds(sess)
            out = _overview_job_source(
                sess,
                key="probe",
                label="探针",
                job_name=job_name,
                now=now,
                thresholds=thresholds,
                stale_after=thresholds.after_sales_stale_after,
            )
        # 配置 1 小时：2 小时前的成功 → crit；默认 12 小时则是 ok。
        assert thresholds.after_sales_stale_after == timedelta(hours=1)
        assert out.severity == "crit"
    finally:
        with Session(db_engine) as sess:
            sess.execute(delete(SyncJob).where(SyncJob.job_name == job_name))
            sess.execute(
                delete(RuntimeConfigRevision).where(
                    RuntimeConfigRevision.config_key == STATUS_LIGHTS_CONFIG_KEY
                )
            )
            sess.execute(
                delete(RuntimeConfigItem).where(
                    RuntimeConfigItem.config_key == STATUS_LIGHTS_CONFIG_KEY
                )
            )
            sess.commit()


def test_overview_requires_auth(api_client) -> None:
    response = api_client.get("/v2/sync/freshness-overview")
    assert response.status_code == 401, response.text


def test_overview_returns_five_sources_in_order(api_client, readonly_key) -> None:
    response = api_client.get(
        "/v2/sync/freshness-overview",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["server_time"].endswith(("+00:00", "Z"))
    sources = body["sources"]
    assert [item["key"] for item in sources] == [
        "ad_daily",
        "ad_status",
        "orders",
        "after_sales",
        "fx",
    ]
    assert [item["label"] for item in sources] == [
        "广告消耗",
        "广告状态",
        "订单",
        "售后",
        "汇率",
    ]
    for item in sources:
        assert item["scope"] == "system"
        assert item["severity"] in {"ok", "warn", "crit", "unknown"}
        assert item["synced_at"] is None or item["synced_at"].endswith(("+00:00", "Z"))


def test_overview_reports_seeded_runs(
    api_client, readonly_key, seeded: dict[str, datetime], monkeypatch
) -> None:
    # TEST_ sellers are deliberately excluded by the production shop picker.
    monkeypatch.setattr(
        "tts_erp_v2.api.v2.sync_status._freshness._list_tiktok_shops",
        lambda session: [SyncJobShopOut(shop_pk=1, shop_id=SHOP_ID)],
    )
    response = api_client.get(
        "/v2/sync/freshness-overview",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert response.status_code == 200, response.text
    by_key = {item["key"]: item for item in response.json()["sources"]}

    ad_daily = by_key["ad_daily"]
    assert ad_daily["basis"] == "rows"
    assert ad_daily["severity"] == "ok"
    assert "plugin.ad_daily" in ad_daily["detail"]
    # 共享库可能有更新的广告行，只要求不早于种子时间。
    assert _parse(ad_daily["synced_at"]) >= seeded["ad_at"] - timedelta(seconds=2)

    ad_status = by_key["ad_status"]
    assert ad_status["basis"] == "rows"
    assert ad_status["severity"] == "ok"
    assert "plugin.ad_campaigns" in ad_status["detail"]
    assert _parse(ad_status["synced_at"]) >= seeded["ad_at"] - timedelta(seconds=2)

    orders = by_key["orders"]
    assert orders["basis"] == "job"
    assert orders["job_name"] == "tiktok.orders"
    assert orders["severity"] == "ok"
    assert _parse(orders["synced_at"]) >= seeded["orders_ok"] - timedelta(seconds=2)

    after_sales = by_key["after_sales"]
    assert after_sales["job_name"] == "tiktok.after_sales"
    assert _parse(after_sales["synced_at"]) >= seeded["after_sales_ok"] - timedelta(
        seconds=2
    )
    # 种子的 failed 行比成功行新；若共享库出现更新的行则不再强求失败提示。
    if after_sales["last_status"] == "failed":
        assert "最近一次运行失败" in after_sales["detail"]

    fx = by_key["fx"]
    assert fx["job_name"] == "fx.sync"
    assert fx["severity"] == "ok"
    assert _parse(fx["synced_at"]) >= seeded["fx_ok"] - timedelta(seconds=2)


def test_overview_job_source_handles_never_run(db_engine) -> None:
    """注册表外的探针 job 没有任何运行记录 → unknown / none。"""
    with Session(db_engine) as sess:
        out = _overview_job_source(
            sess,
            key="probe",
            label="探针",
            job_name="TEST_freshness_overview_never_run",
            now=datetime.now(UTC),
        )
    assert out.synced_at is None
    assert out.severity == "unknown"
    assert out.basis == "none"
    assert out.last_status is None
    assert out.detail == "尚未同步"


@pytest.mark.parametrize(
    ("lags", "severity", "badge", "states"),
    [
        ([], "unknown", "暂无数据", []),
        ([None], "unknown", "暂无数据", ["unknown"]),
        ([120, 0], "ok", "正常", ["ok", "ok"]),
        ([121, 180], "crit", "全部超时", ["crit", "crit"]),
        ([0, None, 121], "warn", "2 店异常", ["crit", "unknown", "ok"]),
    ],
)
def test_shop_summary(lags, severity, badge, states) -> None:
    now = datetime.now(UTC)
    shops = [SyncJobShopOut(shop_pk=i, shop_id=f"TEST_{i}") for i in range(len(lags))]
    stamps = {f"TEST_{i}": now - timedelta(minutes=lag)
              for i, lag in enumerate(lags) if lag is not None}
    stamps["TEST_outside"] = now
    out = _ad_summary(shops, stamps, now, timedelta(hours=2), key="ad_status",
                      label="广告状态", table="plugin.ad_campaigns")
    assert out.severity == severity
    assert out.shop_summary is not None
    assert out.shop_summary.badge == badge
    assert out.shop_summary.healthy == states.count("ok")
    assert [shop.severity for shop in out.shop_summary.shops] == states
