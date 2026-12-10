"""SPU 主列表的当前广告投放状态(v11 行字段 ad_delivery)。

状态解释唯一出口是 plugin.ads.campaign_status:per-campaign 用
campaign_status_view,per-SPU 聚合用 spu_ad_delivery_view。链接链路复用
_SQL_ROI_AD 同一 ad_daily product 维度 → commerce.products_spu 映射。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.api import test_spu_roi_api as seeds
from tts_erp_v2.plugin.ads.campaign_status import spu_ad_delivery_view

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]

SELLER = "TEST_AD_DELIVERY"
ADV = "TEST_ADV"
CAMPAIGN = "TEST_AD_DELIVERY_CAMPAIGN"


@pytest.fixture(autouse=True)
def _state(db_engine, _isolate_state):
    def wipe():
        with db_engine.begin() as conn:
            conn.execute(
                text("DELETE FROM plugin.ad_campaigns WHERE seller_id LIKE 'TEST_%'")
            )

    seeds._wipe(db_engine)
    seeds._seed_fx(db_engine)
    wipe()
    try:
        yield
    finally:
        seeds._wipe(db_engine)
        seeds._del_fx(db_engine)
        wipe()


def _seed_snapshot(
    sess: Session,
    *,
    campaign: str,
    primary: str,
    status: str,
    observed_at: datetime,
) -> None:
    # pi-lens-ignore: python-sql-injection
    sess.execute(
        text("""
            INSERT INTO plugin.ad_campaigns (
                seller_id, advertiser_id, campaign_id, campaign_name,
                raw_primary_status, raw_status, raw_opt_status, raw_data,
                observed_at, received_at, source_endpoint, snapshot_id
            ) VALUES (
                :seller, :adv, :campaign, 'TEST campaign',
                :primary, :status, '1', '{}'::JSONB,
                :obs, :obs,
                '/oec_ads/shopping/v1/oec/stat/post_campaign_list', 'TEST_snap'
            )
        """),
        {
            "seller": SELLER,
            "adv": ADV,
            "campaign": campaign,
            "primary": primary,
            "status": status,
            "obs": observed_at,
        },
    )


def _seed_linked(sess: Session, *, campaign: str, product: str) -> None:
    seeds._seed_ad_dump(
        sess,
        seller=SELLER,
        product_id=product,
        campaign_id=campaign,
        spend="10",
        orders="1",
        gmv="100",
    )


def _overview(api_client, key: str, shop_pk: int) -> dict:
    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {key}"},
        params={
            "shop_pk": shop_pk,
            "w_start": "2026-09-01",
            "w_end": "2026-09-30",
            # 精确选择保留无活动商品，以验证无投放记录的兜底行。
            "spu_ids": ",".join(f"TEST_AD_DELIVERY_SPU_{suffix}" for suffix in
                                ("ACTIVE", "PAUSED", "UNOBSERVED", "NONE", "STALE")),
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_spu_ad_delivery_states(api_client, readonly_key, db_engine):
    now = datetime.now(UTC)
    with Session(db_engine) as sess:
        shop_pk = seeds._seed_shop(sess, SELLER)
        spu_active = seeds._seed_spu(sess, shop_pk, "TEST_AD_DELIVERY_SPU_ACTIVE")
        spu_paused = seeds._seed_spu(sess, shop_pk, "TEST_AD_DELIVERY_SPU_PAUSED")
        spu_unobserved = seeds._seed_spu(
            sess, shop_pk, "TEST_AD_DELIVERY_SPU_UNOBSERVED"
        )
        spu_none = seeds._seed_spu(sess, shop_pk, "TEST_AD_DELIVERY_SPU_NONE")
        spu_stale = seeds._seed_spu(sess, shop_pk, "TEST_AD_DELIVERY_SPU_STALE")
        _seed_linked(
            sess, campaign=CAMPAIGN, product="TEST_AD_DELIVERY_SPU_ACTIVE"
        )
        _seed_linked(
            sess,
            campaign="TEST_AD_DELIVERY_CAMPAIGN_PAUSED",
            product="TEST_AD_DELIVERY_SPU_PAUSED",
        )
        _seed_linked(
            sess,
            campaign="TEST_AD_DELIVERY_CAMPAIGN_UNOBSERVED",
            product="TEST_AD_DELIVERY_SPU_UNOBSERVED",
        )
        _seed_linked(
            sess,
            campaign="TEST_AD_DELIVERY_CAMPAIGN_STALE",
            product="TEST_AD_DELIVERY_SPU_STALE",
        )
        _seed_snapshot(
            sess,
            campaign=CAMPAIGN,
            primary="delivery_ok",
            status="campaign_delivery_ok",
            observed_at=now - timedelta(minutes=3),
        )
        _seed_snapshot(
            sess,
            campaign="TEST_AD_DELIVERY_CAMPAIGN_PAUSED",
            primary="disable",
            status="campaign_disable",
            observed_at=now - timedelta(minutes=5),
        )
        _seed_snapshot(
            sess,
            campaign="TEST_AD_DELIVERY_CAMPAIGN_STALE",
            primary="delivery_ok",
            status="campaign_delivery_ok",
            observed_at=now - timedelta(minutes=25),
        )
        sess.commit()

    data = _overview(api_client, readonly_key, shop_pk)
    rows = {item["spu_pk"]: item for item in data["items"]}

    active = rows[spu_active]["ad_delivery"]
    assert active["code"] == "active"
    assert active["label"] == "投放中"
    assert active["activeCampaignCount"] == 1
    assert active["linkedCampaignCount"] == 1
    assert active["observedCampaignCount"] == 1
    assert active["isStale"] is False
    assert active["detail"] is None

    paused = rows[spu_paused]["ad_delivery"]
    assert paused["code"] == "inactive"
    assert paused["label"] == "未投放"
    assert paused["activeCampaignCount"] == 0
    assert paused["detail"] == "已暂停×1"

    unobserved = rows[spu_unobserved]["ad_delivery"]
    assert unobserved["code"] == "unobserved"
    assert unobserved["label"] == "尚未同步"
    assert unobserved["linkedCampaignCount"] == 1
    assert unobserved["observedCampaignCount"] == 0
    assert unobserved["observedAt"] is None

    none = rows[spu_none]["ad_delivery"]
    assert none["code"] == "none"
    assert none["label"] == "无投放记录"
    assert none["linkedCampaignCount"] == 0

    stale = rows[spu_stale]["ad_delivery"]
    assert stale["code"] == "active"
    assert stale["isStale"] is True


def test_spu_ad_delivery_aggregation_unit():
    now = datetime.now(UTC)
    fresh = {
        "raw_primary_status": "delivery_ok",
        "raw_status": "campaign_delivery_ok",
        "raw_opt_status": "1",
        "observed_at": now - timedelta(minutes=3),
        "received_at": now - timedelta(minutes=3),
    }
    paused = {
        "raw_primary_status": "disable",
        "raw_status": "campaign_disable",
        "raw_opt_status": "1",
        "observed_at": now - timedelta(minutes=8),
        "received_at": now - timedelta(minutes=8),
    }
    deleted = {
        "raw_primary_status": "delete",
        "raw_status": "campaign_delete",
        "raw_opt_status": "1",
        "observed_at": now - timedelta(minutes=10),
        "received_at": now - timedelta(minutes=10),
    }
    none = spu_ad_delivery_view((), now=now)
    assert none["code"] == "none"
    assert none["label"] == "无投放记录"
    unobserved = spu_ad_delivery_view([None], now=now)
    assert unobserved["code"] == "unobserved"
    assert unobserved["label"] == "尚未同步"
    both = spu_ad_delivery_view([paused, deleted], now=now)
    assert both["code"] == "inactive"
    assert both["detail"] == "已暂停×1、已删除×1"
    assert both["observedAt"] == paused["observed_at"].isoformat()
    mixed = spu_ad_delivery_view([paused, fresh], now=now)
    assert mixed["code"] == "active"
    assert mixed["activeCampaignCount"] == 1
    assert mixed["linkedCampaignCount"] == 2
