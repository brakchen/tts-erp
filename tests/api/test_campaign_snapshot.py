"""Campaign observations must remain independent from advertising cost facts."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.db.models import ChannelAccount, ChannelProduct
from tts_erp_v2.plugin.ads.campaign_status import campaign_status_view

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]
SELLER = "TEST_CAMPAIGN_STATUS"
OTHER_SELLER = "TEST_CAMPAIGN_STATUS_OTHER"
ADV = "TEST_CAMPAIGN_ADV"
OTHER_ADV = "TEST_CAMPAIGN_ADV_OTHER"
CAMPAIGN = "TEST_CAMPAIGN_ID"
PRODUCT = "TEST_CAMPAIGN_PRODUCT"
ENDPOINT = "/oec_ads/shopping/v1/oec/stat/post_campaign_list"
PRODUCT_ENDPOINT = "/oec_ads/shopping/v1/oec/stat/post_product_list"


@pytest.fixture(autouse=True)
def _cleanup(db_engine, _isolate_state):
    def wipe():
        with db_engine.begin() as conn:
            for table in ("ad_daily", "ad_today", "ad_raw_log", "ad_campaigns"):
                conn.execute(
                    text(
                        f"DELETE FROM plugin.{table} WHERE seller_id IN (:seller, :other)"
                    ),
                    {"seller": SELLER, "other": OTHER_SELLER},
                )

    wipe()
    yield
    wipe()


def _body(*, primary="delivery_ok", status="campaign_delivery_ok", now=None, v2=False):
    row = {
        "campaign_id": CAMPAIGN,
        "campaign_name": "TEST campaign",
        "campaign_primary_status": primary,
        "campaign_status": status,
        "campaign_opt_status": "1",
        "cost": "999.99",
    }
    table = (
        [[{"name": key, "data": value} for key, value in row.items()]] if v2 else [row]
    )
    return {
        "protocolVersion": 4,
        "requestId": "TEST_campaign_request",
        "scope": {"sellerId": SELLER, "advertiserId": ADV},
        "dump": {
            "kind": "campaignSnapshot",
            "endpoint": ENDPOINT + ("_v2" if v2 else ""),
            "method": "POST",
            "snapshotId": "TEST_snapshot",
            "page": 1,
            "pageCount": 1,
            "createdAt": (now or datetime.now(UTC)).isoformat(),
            "rows": [deepcopy(row)],
            "request": {
                "url": "https://ads.tiktok.test" + ENDPOINT,
                "body": {"page": 1},
            },
            "response": {
                "status": 200,
                "body": {
                    "code": 0,
                    "data": {
                        "table_v2" if v2 else "table": deepcopy(table),
                    },
                },
            },
        },
    }


def _post(client, key, body):
    return client.post(
        "/v2/analytics/sync/dumps",
        json=body,
        headers={"Authorization": f"Bearer {key}"},
    )


def _state(engine):
    with engine.connect() as conn:
        return (
            conn.execute(
                text("""
            SELECT * FROM plugin.ad_campaigns
            WHERE seller_id = :seller AND advertiser_id = :adv AND campaign_id = :campaign
        """),
                {"seller": SELLER, "adv": ADV, "campaign": CAMPAIGN},
            )
            .mappings()
            .one()
        )


@pytest.mark.parametrize("v2", [False, True])
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_campaign_page_persists_raw_and_state_without_cost_rows(
    api_client, readwrite_key, db_engine, v2, method
):
    body = _body(v2=v2)
    body["dump"]["method"] = method
    response = _post(api_client, readwrite_key, body)
    assert response.status_code == 200, response.text
    assert response.json()["data"] == {"kind": "campaignSnapshot"}
    row = _state(db_engine)
    assert row["raw_status"] == "campaign_delivery_ok"
    assert row["observed_at"] == datetime.fromisoformat(body["dump"]["createdAt"])
    with db_engine.connect() as conn:
        raw = (
            conn.execute(
                text("SELECT * FROM plugin.ad_raw_log WHERE seller_id = :s"),
                {"s": SELLER},
            )
            .mappings()
            .one()
        )
        assert raw["response_body"] == body["dump"]["response"]
        assert raw["request_method"] == method
        assert raw["campaign_id"] is None and raw["day"] is None
        assert raw["kind"] == "campaignSnapshot"
        assert raw["empty_table_success"] is None
        for table in ("ad_daily", "ad_today"):
            assert (
                conn.execute(
                    text(f"SELECT count(*) FROM plugin.{table} WHERE seller_id = :s"),
                    {"s": SELLER},
                ).scalar_one()
                == 0
            )


def test_older_retry_and_empty_page_do_not_undo_paused_state(
    api_client, readwrite_key, db_engine
):
    now = datetime.now(UTC)
    old = _body(now=now - timedelta(minutes=10))
    paused = _body(primary="disable", status="campaign_disable", now=now)
    for body in (old, paused, old, paused):
        assert _post(api_client, readwrite_key, body).status_code == 200
    before = dict(_state(db_engine))
    empty = _body(now=now + timedelta(seconds=1))
    empty["dump"].update(rows=[], pageCount=0)
    empty["dump"]["response"]["body"]["data"]["table"] = []
    assert _post(api_client, readwrite_key, empty).status_code == 200
    assert dict(_state(db_engine)) == before
    assert campaign_status_view(before)["code"] == "paused"
    coverage = api_client.get(
        "/v2/analytics/sync/coverage",
        params={
            "sellerId": SELLER,
            "advertiserId": ADV,
            "endpoint": ENDPOINT,
            "kind": "daily",
            "startDay": "2026-11-01",
            "endDay": "2026-11-30",
        },
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert coverage.status_code == 400


@pytest.mark.parametrize(
    "invalid",
    [
        "missing_table",
        "missing_data",
        "source_error",
        "http_error",
        "missing_status",
        "duplicate_id",
        "mismatched_rows",
        "future",
        "missing_page",
        "bad_endpoint",
    ],
)
def test_invalid_snapshot_rejects_whole_page(
    api_client, readwrite_key, db_engine, invalid
):
    body = _body()
    dump = body["dump"]
    if invalid == "missing_table":
        dump["response"]["body"]["data"] = {}
    elif invalid == "missing_data":
        dump["response"]["body"].pop("data")
    elif invalid == "source_error":
        dump["response"]["body"]["code"] = 1
    elif invalid == "http_error":
        dump["response"]["status"] = 500
    elif invalid == "missing_status":
        dump["rows"].append({"campaign_id": CAMPAIGN + "_BAD"})
        dump["response"]["body"]["data"]["table"] = deepcopy(dump["rows"])
    elif invalid == "duplicate_id":
        dump["rows"].append(deepcopy(dump["rows"][0]))
        dump["response"]["body"]["data"]["table"] = deepcopy(dump["rows"])
    elif invalid == "mismatched_rows":
        dump["rows"] = []
    elif invalid == "future":
        dump["createdAt"] = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    elif invalid == "missing_page":
        dump.pop("page")
    else:
        dump["endpoint"] = PRODUCT_ENDPOINT
    response = _post(api_client, readwrite_key, body)
    assert response.status_code == 422, response.text
    with db_engine.connect() as conn:
        for table in ("ad_raw_log", "ad_campaigns"):
            assert (
                conn.execute(
                    text(f"SELECT count(*) FROM plugin.{table} WHERE seller_id = :s"),
                    {"s": SELLER},
                ).scalar_one()
                == 0
            )


def test_archive_failure_rolls_back_observations(
    api_client, readwrite_key, db_engine, monkeypatch
):
    from tts_erp_v2.plugin.ads import repository

    monkeypatch.setattr(
        repository, "SQL_INSERT_RAW_LOG", "SELECT * FROM TEST_missing_campaign_table"
    )
    response = _post(api_client, readwrite_key, _body())
    assert response.status_code == 500
    with db_engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM plugin.ad_campaigns WHERE seller_id = :s"),
                {"s": SELLER},
            ).scalar_one()
            == 0
        )


def test_duplicate_source_cells_are_rejected(api_client, readwrite_key):
    body = _body(v2=True)
    cells = body["dump"]["response"]["body"]["data"]["table_v2"][0]
    cells.append(deepcopy(cells[0]))
    assert _post(api_client, readwrite_key, body).status_code == 422


def test_opt_switch_alone_is_preserved_as_unknown(api_client, readwrite_key, db_engine):
    body = _body()
    row = {"campaign_id": CAMPAIGN, "campaign_opt_status": "0"}
    body["dump"]["rows"] = [row]
    body["dump"]["response"]["body"]["data"]["table"] = [deepcopy(row)]
    assert _post(api_client, readwrite_key, body).status_code == 200
    state = campaign_status_view(_state(db_engine))
    assert state["code"] == "unknown"
    assert state["rawOptStatus"] == "0"


@pytest.mark.parametrize(
    ("primary", "status", "expected"),
    [
        ("delivery_ok", "campaign_delivery_ok", "active"),
        ("disable", "campaign_disable", "paused"),
        ("disable", "roi2_mutex_exclusive_product", "not_delivering"),
        ("delete", "campaign_delete", "deleted"),
        ("TEST_new_status", "TEST_future_code", "unknown"),
    ],
)
def test_mapping_preserves_raw_and_staleness(primary, status, expected):
    now = datetime.now(UTC)
    snapshot = {
        "raw_primary_status": primary,
        "raw_status": status,
        "raw_opt_status": "1",
        "observed_at": now - timedelta(minutes=21),
        "received_at": now,
    }
    view = campaign_status_view(snapshot, now=now)
    assert view["code"] == expected
    assert view["isStale"] is True
    assert view["rawStatus"] == status
    snapshot.update(
        observed_at=now + timedelta(minutes=3), received_at=now - timedelta(minutes=21)
    )
    assert campaign_status_view(snapshot, now=now)["isStale"] is True
    assert campaign_status_view(None) is None


def test_read_joins_use_full_scope_and_preserve_costs(
    api_client, readwrite_key, readonly_key, db_engine, monkeypatch
):
    from tts_erp_v2.analytics.spu_profitability import _implementation as impl

    with Session(db_engine) as session:
        shop = ChannelAccount(platform="tiktok", shop_id=SELLER)
        other = ChannelAccount(platform="tiktok", shop_id=OTHER_SELLER)
        session.add_all([shop, other])
        session.flush()
        product = ChannelProduct(shop_pk=shop.id, spu_id=PRODUCT)
        session.add_all([product, ChannelProduct(shop_pk=other.id, spu_id=PRODUCT)])
        session.flush()
        spu_pk = product.id
        session.commit()
    with db_engine.begin() as conn:
        for seller, adv, cost in (
            (SELLER, ADV, "12.34"),
            (SELLER, OTHER_ADV, "5.00"),
            (OTHER_SELLER, ADV, "300.00"),
        ):
            conn.execute(
                text("""
                INSERT INTO plugin.ad_daily (seller_id, advertiser_id, campaign_id, product_id,
                    endpoint, day, mixed_real_cost, onsite_roi2_shopping_sku)
                VALUES (:seller, :adv, :campaign, :product, :endpoint, '2026-11-01', :cost, 1)
            """),
                {
                    "seller": seller,
                    "adv": adv,
                    "campaign": CAMPAIGN,
                    "product": PRODUCT,
                    "endpoint": PRODUCT_ENDPOINT,
                    "cost": Decimal(cost),
                },
            )
    before = api_client.get(
        "/v2/reporting/ad-daily",
        params={"seller_id": SELLER},
        headers={"Authorization": f"Bearer {readonly_key}"},
    ).json()
    assert all(row["campaignStatus"] is None for row in before["items"])
    for seller, adv, primary, status in (
        (SELLER, ADV, "delivery_ok", "campaign_delivery_ok"),
        (SELLER, OTHER_ADV, "disable", "campaign_disable"),
        (OTHER_SELLER, ADV, "delete", "campaign_delete"),
    ):
        body = _body(primary=primary, status=status)
        body["scope"] = {"sellerId": seller, "advertiserId": adv}
        assert _post(api_client, readwrite_key, body).status_code == 200
    after = api_client.get(
        "/v2/reporting/ad-daily",
        params={"seller_id": SELLER},
        headers={"Authorization": f"Bearer {readonly_key}"},
    ).json()
    assert before["summary"] == after["summary"]
    states = {
        row["advertiser_id"]: row["campaignStatus"]["code"] for row in after["items"]
    }
    assert states == {ADV: "active", OTHER_ADV: "paused"}
    monkeypatch.setattr(
        impl, "_resolve_conversion_rates", lambda _sess: (Decimal(1), Decimal(1))
    )
    with Session(db_engine) as session:
        detail = impl._detail_ads(session, spu_pk, None, None)
    assert sum(row["spend"] for row in detail["ads"]) == Decimal("17.34")
    assert {
        row["advertiser_id"]: row["campaignStatus"]["code"] for row in detail["ads"]
    } == states


def test_snapshot_requires_write_role(api_client, readonly_key):
    assert _post(api_client, readonly_key, _body()).status_code == 403
