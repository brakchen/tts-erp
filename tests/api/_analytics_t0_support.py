"""广告 T+0 测试的共享常量、清理 fixture 与 payload/查询 helper（由 test_analytics_today_t0.py 无损拆分）。"""


from __future__ import annotations



import pytest
from sqlalchemy import text


pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]


SELLER = "TEST_t0_seller"


ADVERTISER = "TEST_t0_advertiser"


CAMPAIGN = "TEST_t0_campaign"


ENDPOINT = "/oec_ads/shopping/v1/oec/stat/post_product_list"


DAY = "2026-12-13"


@pytest.fixture(autouse=True)
def _cleanup(db_engine):
    statements = (
        "DELETE FROM plugin.ad_sync_snapshot_parts WHERE seller_id = :s",
        "DELETE FROM plugin.ad_sync_runs WHERE seller_id = :s",
        "DELETE FROM plugin.ad_collection_leases WHERE seller_id = :s",
        "DELETE FROM plugin.ad_sync_snapshots WHERE seller_id = :s",
        "DELETE FROM plugin.ad_daily WHERE seller_id = :s",
        "DELETE FROM plugin.ad_raw_log WHERE seller_id = :s",
    )
    with db_engine.begin() as conn:
        for statement in statements:
            conn.execute(text(statement), {"s": SELLER})
    yield
    with db_engine.begin() as conn:
        for statement in statements:
            conn.execute(text(statement), {"s": SELLER})


def _row(product: str = "TEST_t0_product", cost: str = "10.00", **extra) -> dict:
    return {
        "product_id": product,
        "mixed_real_cost": cost,
        "onsite_roi2_shopping_sku": "2",
        "onsite_roi2_shopping_value": "30.00",
        "onsite_mixed_real_roi2_shopping": "3.00",
        **extra,
    }


def _dump(
    *,
    kind: str = "today",
    snapshot: str = "TEST_t0_snapshot_1",
    request: str | None = None,
    observed: str = "2026-12-13T03:00:00Z",
    rows: list[dict] | None = None,
    campaign: str = CAMPAIGN,
    chunk_index: int | None = None,
    chunk_count: int | None = None,
    total_count: int | None = None,
) -> dict:
    rows = [_row()] if rows is None else rows
    dump = {
        "kind": kind,
        "endpoint": ENDPOINT,
        "method": "POST",
        "day": DAY,
        "campaignId": campaign,
        "snapshotId": snapshot,
        "rows": rows,
        "request": {
            "url": "https://ads.example/post_product_list",
            "body": {"start_time": DAY, "end_time": DAY, "page": 1},
        },
        "response": {
            "status": 200,
            "body": {"code": 0, "data": {"pagination": {}}},
        },
        "createdAt": observed,
    }
    if chunk_index is not None:
        dump["chunkIndex"] = chunk_index
    if chunk_count is not None:
        dump["chunkCount"] = chunk_count
    if total_count is not None:
        dump["response"]["body"]["data"]["pagination"]["total_count"] = total_count
    return {
        "protocolVersion": 4,
        "requestId": request or f"TEST_req_{snapshot}",
        "scope": {"sellerId": SELLER, "advertiserId": ADVERTISER},
        "dump": dump,
    }


def _post(api_client, key: str, body: dict, **headers):
    return api_client.post(
        "/v2/analytics/sync/dumps",
        headers={"Authorization": f"Bearer {key}", **headers},
        json=body,
    )


def _run_start(snapshot: str, selected: list[str], observed: str) -> dict:
    return {
        "protocolVersion": 4,
        "requestId": f"TEST_run_start_{snapshot}",
        "scope": {"sellerId": SELLER, "advertiserId": ADVERTISER},
        "run": {
            "snapshotId": snapshot,
            "endpoint": ENDPOINT,
            "day": DAY,
            "observedAt": observed,
            "listedCampaignCount": max(1, len(selected)),
            "selectedCampaignIds": selected,
        },
    }


def _run_complete(snapshot: str, observed: str) -> dict:
    return {
        "protocolVersion": 4,
        "requestId": f"TEST_run_complete_{snapshot}",
        "scope": {"sellerId": SELLER, "advertiserId": ADVERTISER},
        "run": {"observedAt": observed},
    }


def _post_run(api_client, key: str, body: dict, snapshot: str | None = None, **headers):
    suffix = f"/{snapshot}/complete" if snapshot else ""
    return api_client.post(
        f"/v2/analytics/sync/today-runs{suffix}",
        headers={"Authorization": f"Bearer {key}", **headers},
        json=body,
    )


def _one(db_engine, sql: str, **params):
    with db_engine.connect() as conn:
        return conn.execute(text(sql), params).one()


def _scalar(db_engine, sql: str, **params):
    with db_engine.connect() as conn:
        return conn.execute(text(sql), params).scalar_one()
