"""SPU 主列表的当前广告投放状态(v11 行字段 ad_delivery)。

状态解释唯一出口是 plugin.ads.campaign_status:per-campaign 用
campaign_status_view,per-SPU 聚合用 spu_ad_delivery_view。链接链路复用
_SQL_ROI_AD 同一 ad_daily product 维度 → commerce.products_spu 映射。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.api import test_spu_roi_api as seeds
from tts_erp_v2.plugin.ads.campaign_status import (
    ad_delivery_filter_matches,
    campaign_status_view,
    spu_ad_delivery_view,
)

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


def _overview(api_client, key: str, shop_pk: int, *, spu_ids: str | None = None) -> dict:
    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {key}"},
        params={
            "shop_pk": shop_pk,
            "w_start": "2026-09-01",
            "w_end": "2026-09-30",
            **({"spu_ids": spu_ids} if spu_ids else {}),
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
        _seed_linked(sess, campaign=CAMPAIGN, product="TEST_AD_DELIVERY_SPU_ACTIVE")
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

    # 精确选择保留无活动商品，以验证无投放记录的兜底行。
    data = _overview(
        api_client, readonly_key, shop_pk,
        spu_ids=",".join(f"TEST_AD_DELIVERY_SPU_{suffix}" for suffix in
                         ("ACTIVE", "PAUSED", "UNOBSERVED", "NONE", "STALE")),
    )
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
    hourly = {**fresh, "source_kind": "today"}
    assert spu_ad_delivery_view([hourly])["code"] == "unobserved"
    assert spu_ad_delivery_view([hourly, fresh])["code"] == "active"
    removed = {**fresh, "product_status": "excluded"}
    removed_view = spu_ad_delivery_view([removed], now=now)
    assert removed_view["code"] == "inactive"
    assert removed_view["detail"] == "已移除×1"
    assert removed_view["activeCampaignCount"] == 0
    # Removal affects this product link, not the shared campaign's own state.
    assert campaign_status_view(removed, now=now)["code"] == "active"
    assert spu_ad_delivery_view([removed, fresh], now=now)["activeCampaignCount"] == 1


@pytest.mark.parametrize(
    ("previous_status", "latest_status", "other_active", "expected_code"),
    [
        ("available", "excluded", False, "inactive"),
        ("excluded", "available", False, "active"),
        ("available", "excluded", True, "active"),
        ("available", None, False, "active"),
        ("available", "TEST_UNKNOWN_STATUS", False, "active"),
        ("excluded", None, False, "inactive"),
        ("excluded", "TEST_UNKNOWN_STATUS", False, "inactive"),
        ("available", "unavailable", False, "active"),
        ("excluded", "unavailable", False, "inactive"),
        ("unavailable", "available", False, "active"),
    ],
    ids=[
        "removed",
        "readded",
        "another-active-plan",
        "legacy-status",
        "unknown-status",
        "hourly-missing-preserves-removal",
        "unknown-preserves-removal",
        "unavailable-does-not-remove",
        "unavailable-does-not-readd",
        "available-again",
    ],
)
def test_latest_product_membership_preserves_historical_spend(
    api_client,
    readonly_key,
    db_engine,
    previous_status,
    latest_status,
    other_active,
    expected_code,
):
    product = "TEST_AD_DELIVERY_MEMBERSHIP"
    now = datetime.now(UTC)
    with Session(db_engine) as sess:
        shop_pk = seeds._seed_shop(sess, SELLER)
        spu_pk = seeds._seed_spu(sess, shop_pk, product)
        _seed_snapshot(
            sess,
            campaign=CAMPAIGN,
            primary="delivery_ok",
            status="campaign_delivery_ok",
            observed_at=now,
        )
        # Latest membership lies outside the report window. Insert the older
        # report last to reproduce a backfill without resurrecting an old link.
        for day, status in [
            ("2026-10-01", latest_status),
            (seeds.DAY, previous_status),
        ]:
            seeds._seed_ad_dump(
                sess,
                seller=SELLER,
                product_id=product,
                campaign_id=CAMPAIGN,
                spend="10",
                orders="1",
                gmv="100",
                day=day,
            )
            sess.execute(
                text("""
                    UPDATE plugin.ad_daily
                    SET metrics_extra = jsonb_build_object('product_status', CAST(:status AS text))
                    WHERE seller_id = :seller AND campaign_id = :campaign
                      AND product_id = :product AND day = CAST(:day AS date)
                """),
                {
                    "status": status,
                    "seller": SELLER,
                    "campaign": CAMPAIGN,
                    "product": product,
                    "day": day,
                },
            )
        if other_active:
            other = "TEST_AD_DELIVERY_OTHER_PLAN"
            _seed_linked(sess, campaign=other, product=product)
            _seed_snapshot(
                sess,
                campaign=other,
                primary="delivery_ok",
                status="campaign_delivery_ok",
                observed_at=now,
            )
        sess.commit()

    data = _overview(api_client, readonly_key, shop_pk)
    row = next(item for item in data["items"] if item["spu_pk"] == spu_pk)
    delivery = row["ad_delivery"]
    assert delivery["code"] == expected_code
    assert delivery["activeCampaignCount"] == (expected_code == "active")
    assert delivery["linkedCampaignCount"] == 1 + other_active
    if expected_code == "inactive":
        assert delivery["detail"] == "已移除×1"
    expected_spend = seeds.cny4_from_usd("20" if other_active else "10")
    assert row["spend"] == expected_spend
    assert data["totals"]["spend"] == expected_spend
    with db_engine.connect() as conn:
        historical = conn.execute(
            text("""
                SELECT count(*), sum(mixed_real_cost)
                FROM plugin.ad_daily
                WHERE seller_id = :seller AND product_id = :product
            """),
            {"seller": SELLER, "product": product},
        ).one()
    assert historical == (2 + other_active, Decimal("30" if other_active else "20"))


def test_ad_delivery_filter_predicate():
    assert ad_delivery_filter_matches("active", "all") is True
    assert ad_delivery_filter_matches("active", "active") is True
    assert ad_delivery_filter_matches("active", "inactive") is False
    for code in ("inactive", "unobserved", "none"):
        assert ad_delivery_filter_matches(code, "all") is True
        assert ad_delivery_filter_matches(code, "active") is False
        assert ad_delivery_filter_matches(code, "inactive") is True
    with pytest.raises(ValueError):
        ad_delivery_filter_matches("active", "TEST_unsupported")


@pytest.mark.parametrize("view", ["table", "overview"])
def test_ad_delivery_filter_narrows_rows_and_keeps_wide_totals(
    api_client, readonly_key, db_engine, view
):
    now = datetime.now(UTC)
    with Session(db_engine) as sess:
        shop_pk = seeds._seed_shop(sess, SELLER)
        spu_active = seeds._seed_spu(sess, shop_pk, "TEST_AD_FILTER_ACTIVE")
        spu_paused = seeds._seed_spu(sess, shop_pk, "TEST_AD_FILTER_PAUSED")
        spu_none = seeds._seed_spu(sess, shop_pk, "TEST_AD_FILTER_NONE")
        _seed_linked(sess, campaign=CAMPAIGN, product="TEST_AD_FILTER_ACTIVE")
        _seed_linked(
            sess,
            campaign="TEST_AD_FILTER_CAMPAIGN_PAUSED",
            product="TEST_AD_FILTER_PAUSED",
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
            campaign="TEST_AD_FILTER_CAMPAIGN_PAUSED",
            primary="disable",
            status="campaign_disable",
            observed_at=now - timedelta(minutes=5),
        )
        sess.commit()

    headers = {"Authorization": f"Bearer {readonly_key}"}
    base = {
        "shop_pk": shop_pk,
        "w_start": "2026-09-01",
        "w_end": "2026-09-30",
        "spu_ids": "TEST_AD_FILTER_ACTIVE,TEST_AD_FILTER_PAUSED,TEST_AD_FILTER_NONE",
        "view": view,
    }

    def read(ad_delivery: str) -> dict:
        response = api_client.get(
            "/v2/analytics/spu-roi",
            headers=headers,
            params={**base, "ad_delivery": ad_delivery},
        )
        assert response.status_code == 200, response.text
        return response.json()

    everything = read("all")
    active = read("active")
    inactive = read("inactive")

    assert {item["spu_pk"] for item in everything["items"]} == {
        spu_active,
        spu_paused,
        spu_none,
    }
    assert everything["total"] == 3
    assert {item["spu_pk"] for item in active["items"]} == {spu_active}
    assert active["total"] == 1
    assert {item["spu_pk"] for item in inactive["items"]} == {
        spu_paused,
        spu_none,
    }
    assert inactive["total"] == 2
    # 明细筛选不改变整店大盘 totals。
    if view == "overview":
        assert active["totals"] == everything["totals"]
        assert inactive["totals"] == everything["totals"]

    rejected = api_client.get(
        "/v2/analytics/spu-roi",
        headers=headers,
        params={**base, "ad_delivery": "TEST_unsupported"},
    )
    assert rejected.status_code == 422
