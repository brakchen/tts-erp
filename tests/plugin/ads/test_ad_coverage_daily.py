"""plugin.ad_coverage_daily：解析语义、入库 upsert、防降级、回填、读路径切换。"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from sqlalchemy import text

from tts_erp_v2.plugin.ads.coverage import (
    AD_COVERAGE_READ_SOURCE_ENV,
    AD_COVERAGE_READ_SOURCE_TABLE,
    backfill_ad_coverage_daily_batch,
    extract_coverage_payload,
    upsert_ad_coverage_from_archive,
)
from tts_erp_v2.plugin.ads import repository

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]

_SELLER = "TEST_cov_seller"
_ADV = "TEST_cov_adv"
_CAMPAIGN = "TEST_cov_campaign"
_OPT_EP = "/oec_ads/shopping/v1/oec/stat/campaign_opt_log_list"
_OTHER_EP = "/oec_ads/shopping/v1/oec/stat/campaign_list"
_PRODUCT_EP = "/oec_ads/shopping/v1/oec/stat/post_product_list"
_DAY = date(2026, 9, 8)

_SQL_EXTRACT = """
SELECT
    COALESCE(archived.data ? 'logs', false),
    COALESCE(jsonb_typeof(archived.data->'table') = 'array', false),
    COALESCE(jsonb_typeof(archived.data->'logs') = 'array', false),
    CASE WHEN jsonb_typeof(archived.data->'logs') = 'array'
         THEN ARRAY(
             SELECT elem->>'id'
             FROM jsonb_array_elements(archived.data->'logs') AS elem
         )
         ELSE ARRAY[]::text[]
    END
FROM plugin.ad_raw_log AS raw
CROSS JOIN LATERAL (
    SELECT CASE WHEN raw.response_body ? 'body'
                THEN raw.response_body #> '{body,data}'
                ELSE raw.response_body->'data' END AS data
) AS archived
WHERE raw.id = :id
"""


@pytest.fixture(autouse=True)
def _wipe(db_engine):
    _wipe_rows(db_engine)
    yield
    _wipe_rows(db_engine)


def _wipe_rows(db_engine) -> None:
    with db_engine.begin() as conn:
        conn.execute(text("DELETE FROM plugin.ad_coverage_daily WHERE seller_id LIKE 'TEST_cov%'"))
        conn.execute(text("DELETE FROM plugin.ad_raw_log WHERE seller_id LIKE 'TEST_cov%'"))
        conn.execute(text("DELETE FROM plugin.ad_daily WHERE seller_id LIKE 'TEST_cov%'"))
        conn.execute(text("DELETE FROM plugin.campaign_opt_logs WHERE seller_id LIKE 'TEST_cov%'"))


def _body_with_logs(log_ids: list[object | None], *, wrap_body: bool = True) -> dict:
    logs = []
    for item in log_ids:
        if item is _MISSING:
            logs.append({"name": "no-id"})
        elif item is None:
            logs.append({"id": None})
        else:
            logs.append({"id": item})
    data = {"logs": logs}
    if wrap_body:
        return {"status": 200, "body": {"data": data}}
    return {"data": data}


_MISSING = object()


def _body_legacy_table(rows: list[dict] | None = None) -> dict:
    return {"status": 200, "body": {"data": {"table": rows or [{"change_id": "x"}]}}}


def _insert_raw(db_session, *, response_body: dict, campaign_id: str | None = _CAMPAIGN,
                endpoint: str = _OPT_EP, kind: str = "daily", day: date | None = _DAY,
                request_id: str = "TEST_cov_raw") -> int:
    raw_id = db_session.execute(
        text(
            """
            INSERT INTO plugin.ad_raw_log (
                seller_id, advertiser_id, endpoint, campaign_id, product_id,
                kind, day, request_url, request_method, request_body,
                response_status, response_body, created_at, request_id, source
            ) VALUES (
                :seller_id, :advertiser_id, :endpoint, :campaign_id, NULL,
                :kind, :day, 'https://ads.example/test', 'POST', '{}'::jsonb,
                200, CAST(:response_body AS jsonb), now(), :request_id, 'test'
            ) RETURNING id
            """
        ),
        {
            "seller_id": _SELLER,
            "advertiser_id": _ADV,
            "endpoint": endpoint,
            "campaign_id": campaign_id,
            "kind": kind,
            "day": day,
            "response_body": __import__("json").dumps(response_body, ensure_ascii=False),
            "request_id": request_id,
        },
    ).scalar_one()
    db_session.commit()
    return int(raw_id)


def _insert_opt_log(db_session, log_id: str, campaign_id: str = _CAMPAIGN) -> None:
    db_session.execute(
        text(
            """
            INSERT INTO plugin.campaign_opt_logs (
                seller_id, advertiser_id, log_id, campaign_id, opt_time
            ) VALUES (
                :seller_id, :advertiser_id, :log_id, :campaign_id, now()
            )
            """
        ),
        {
            "seller_id": _SELLER,
            "advertiser_id": _ADV,
            "log_id": log_id,
            "campaign_id": campaign_id,
        },
    )
    db_session.commit()


def _fetch_coverage_row(db_session, campaign_id: str = _CAMPAIGN):
    return db_session.execute(
        text(
            """
            SELECT campaign_id, payload_has_logs_key, payload_has_table,
                   payload_logs_is_array, expected_log_ids, kind, day
            FROM plugin.ad_coverage_daily
            WHERE seller_id = :s AND advertiser_id = :a
              AND campaign_id = :c AND endpoint = :e AND kind = 'daily' AND day = :d
            """
        ),
        {"s": _SELLER, "a": _ADV, "c": campaign_id, "e": _OPT_EP, "d": _DAY},
    ).first()


def _coverage(db_session, *, endpoint: str = _OPT_EP, campaign_ids=None):
    return repository.get_coverage_daily(
        db_session,
        seller_id=_SELLER,
        advertiser_id=_ADV,
        endpoint=endpoint,
        start_day=_DAY,
        end_day=_DAY,
        requested_campaign_ids=campaign_ids,
    )


@pytest.mark.parametrize(
    "response_body",
    [
        _body_with_logs(["log-a", "log-b"]),
        _body_with_logs(["log-a", "log-b"], wrap_body=False),
        _body_with_logs([]),
        _body_with_logs([123, "log-x"]),
        _body_with_logs([None]),
        _body_with_logs([_MISSING]),
        _body_legacy_table(),
        {"data": {"logs": None}},
        {"body": "not-an-object"},
        {"body": {"data": {"logs": {"id": "x"}}}},
        {},
    ],
)
def test_extract_coverage_payload_matches_sql(db_session, response_body):
    raw_id = _insert_raw(db_session, response_body=response_body, request_id="TEST_cov_extract")
    sql_row = db_session.execute(text(_SQL_EXTRACT), {"id": raw_id}).one()
    payload = extract_coverage_payload(response_body)
    assert payload.has_logs_key is bool(sql_row[0])
    assert payload.has_table is bool(sql_row[1])
    assert payload.logs_is_array is bool(sql_row[2])
    assert list(payload.expected_log_ids) == list(sql_row[3] or [])


def test_extract_logs_key_exists_even_if_not_array():
    payload = extract_coverage_payload({"data": {"logs": None}})
    assert payload.has_logs_key is True
    assert payload.logs_is_array is False
    assert payload.expected_log_ids == []


def test_empty_logs_array_counts_as_complete(db_session, monkeypatch):
    upsert_ad_coverage_from_archive(
        db_session,
        seller_id=_SELLER,
        advertiser_id=_ADV,
        endpoint=_OPT_EP,
        campaign_id=_CAMPAIGN,
        kind="daily",
        day=_DAY,
        response_body=_body_with_logs([]),
    )
    db_session.commit()
    _insert_raw(db_session, response_body=_body_with_logs([]), request_id="TEST_cov_empty")

    days, total = _coverage(db_session)
    assert total == 1
    assert days[_CAMPAIGN] == ["2026-09-08"]

    monkeypatch.setenv(AD_COVERAGE_READ_SOURCE_ENV, AD_COVERAGE_READ_SOURCE_TABLE)
    days_t, total_t = _coverage(db_session)
    assert total_t == 1
    assert days_t[_CAMPAIGN] == ["2026-09-08"]


def test_missing_or_null_log_id_is_not_complete(db_session, monkeypatch):
    for label, body in (
        ("missing", _body_with_logs([_MISSING])),
        ("null", _body_with_logs([None])),
    ):
        upsert_ad_coverage_from_archive(
            db_session,
            seller_id=_SELLER,
            advertiser_id=_ADV,
            endpoint=_OPT_EP,
            campaign_id=f"{_CAMPAIGN}_{label}",
            kind="daily",
            day=_DAY,
            response_body=body,
        )
    db_session.commit()
    monkeypatch.setenv(AD_COVERAGE_READ_SOURCE_ENV, AD_COVERAGE_READ_SOURCE_TABLE)
    days, total = _coverage(db_session)
    assert total == 0
    assert days == {}


def test_logs_complete_only_when_all_ids_found(db_session, monkeypatch):
    body = _body_with_logs(["log-1", "log-2"])
    upsert_ad_coverage_from_archive(
        db_session,
        seller_id=_SELLER,
        advertiser_id=_ADV,
        endpoint=_OPT_EP,
        campaign_id=_CAMPAIGN,
        kind="daily",
        day=_DAY,
        response_body=body,
    )
    db_session.commit()
    monkeypatch.setenv(AD_COVERAGE_READ_SOURCE_ENV, AD_COVERAGE_READ_SOURCE_TABLE)

    days, total = _coverage(db_session)
    assert total == 0

    _insert_opt_log(db_session, "log-1")
    days, total = _coverage(db_session)
    assert total == 0

    _insert_opt_log(db_session, "log-2")
    days, total = _coverage(db_session)
    assert total == 1
    assert days[_CAMPAIGN] == ["2026-09-08"]


def test_legacy_table_without_logs_key_is_complete(db_session, monkeypatch):
    upsert_ad_coverage_from_archive(
        db_session,
        seller_id=_SELLER,
        advertiser_id=_ADV,
        endpoint=_OPT_EP,
        campaign_id=_CAMPAIGN,
        kind="daily",
        day=_DAY,
        response_body=_body_legacy_table(),
    )
    db_session.commit()
    monkeypatch.setenv(AD_COVERAGE_READ_SOURCE_ENV, AD_COVERAGE_READ_SOURCE_TABLE)
    days, total = _coverage(db_session)
    assert total == 1
    assert days[_CAMPAIGN] == ["2026-09-08"]


def test_non_opt_log_endpoint_is_complete_without_logs(db_session, monkeypatch):
    upsert_ad_coverage_from_archive(
        db_session,
        seller_id=_SELLER,
        advertiser_id=_ADV,
        endpoint=_OTHER_EP,
        campaign_id=_CAMPAIGN,
        kind="daily",
        day=_DAY,
        response_body={"data": {"foo": 1}},
    )
    db_session.commit()
    monkeypatch.setenv(AD_COVERAGE_READ_SOURCE_ENV, AD_COVERAGE_READ_SOURCE_TABLE)
    days, total = _coverage(db_session, endpoint=_OTHER_EP)
    assert total == 1
    assert days[_CAMPAIGN] == ["2026-09-08"]


def test_upsert_does_not_downgrade_passing_snapshot(db_session, monkeypatch):
    _insert_opt_log(db_session, "log-keep")
    upsert_ad_coverage_from_archive(
        db_session,
        seller_id=_SELLER,
        advertiser_id=_ADV,
        endpoint=_OPT_EP,
        campaign_id=_CAMPAIGN,
        kind="daily",
        day=_DAY,
        response_body=_body_with_logs(["log-keep"]),
    )
    db_session.commit()
    upsert_ad_coverage_from_archive(
        db_session,
        seller_id=_SELLER,
        advertiser_id=_ADV,
        endpoint=_OPT_EP,
        campaign_id=_CAMPAIGN,
        kind="daily",
        day=_DAY,
        response_body=_body_with_logs(["log-missing"]),
    )
    db_session.commit()
    row = _fetch_coverage_row(db_session)
    assert list(row[4]) == ["log-keep"]
    monkeypatch.setenv(AD_COVERAGE_READ_SOURCE_ENV, AD_COVERAGE_READ_SOURCE_TABLE)
    days, total = _coverage(db_session)
    assert total == 1


def test_upsert_upgrades_when_new_snapshot_passes(db_session, monkeypatch):
    _insert_opt_log(db_session, "log-new")
    upsert_ad_coverage_from_archive(
        db_session,
        seller_id=_SELLER,
        advertiser_id=_ADV,
        endpoint=_OPT_EP,
        campaign_id=_CAMPAIGN,
        kind="daily",
        day=_DAY,
        response_body=_body_with_logs(["log-missing"]),
    )
    db_session.commit()
    upsert_ad_coverage_from_archive(
        db_session,
        seller_id=_SELLER,
        advertiser_id=_ADV,
        endpoint=_OPT_EP,
        campaign_id=_CAMPAIGN,
        kind="daily",
        day=_DAY,
        response_body=_body_with_logs(["log-new"]),
    )
    db_session.commit()
    row = _fetch_coverage_row(db_session)
    assert list(row[4]) == ["log-new"]
    monkeypatch.setenv(AD_COVERAGE_READ_SOURCE_ENV, AD_COVERAGE_READ_SOURCE_TABLE)
    days, total = _coverage(db_session)
    assert total == 1


def test_null_campaign_id_stored_as_empty_string(db_session):
    upsert_ad_coverage_from_archive(
        db_session,
        seller_id=_SELLER,
        advertiser_id=_ADV,
        endpoint=_OPT_EP,
        campaign_id=None,
        kind="daily",
        day=_DAY,
        response_body=_body_with_logs([]),
    )
    db_session.commit()
    row = _fetch_coverage_row(db_session, campaign_id="")
    assert row is not None
    assert row[0] == ""


def test_archive_write_path_upserts_thin_table(db_session):
    inserted = repository.upsert_daily_rows(
        db_session,
        seller_id=_SELLER,
        advertiser_id=_ADV,
        endpoint=_OPT_EP,
        campaign_id=_CAMPAIGN,
        day=_DAY,
        rows=[{"change_id": "evt-001"}],
        request_url="https://ads.example/test",
        request_body={"url": "https://ads.example/test", "body": {}},
        response_status=200,
        response_body=_body_legacy_table([{"change_id": "evt-001"}]),
        created_at=datetime(2026, 9, 9, 12, 0, 0, tzinfo=UTC),
        request_id="TEST_cov_archive",
        source="test",
    )
    assert inserted == 0
    row = _fetch_coverage_row(db_session)
    assert row is not None
    assert row[1] is False
    assert row[2] is True
    assert row[3] is False
    assert list(row[4] or []) == []


def test_default_read_stays_on_raw_until_flag(db_session, monkeypatch):
    """未回填时默认仍读 ad_raw_log，避免切读漏算覆盖。"""
    body = _body_with_logs([])
    _insert_raw(db_session, response_body=body, request_id="TEST_cov_default_raw")
    days, total = _coverage(db_session)
    assert total == 1
    assert days[_CAMPAIGN] == ["2026-09-08"]

    monkeypatch.setenv(AD_COVERAGE_READ_SOURCE_ENV, AD_COVERAGE_READ_SOURCE_TABLE)
    days_t, total_t = _coverage(db_session)
    assert total_t == 0
    assert days_t == {}

    backfill_ad_coverage_daily_batch(db_session, after_id=0, batch_size=100)
    db_session.commit()
    days_after, total_after = _coverage(db_session)
    assert total_after == 1
    assert days_after[_CAMPAIGN] == ["2026-09-08"]


def test_backfill_is_idempotent_and_does_not_downgrade(db_session, monkeypatch):
    _insert_opt_log(db_session, "log-keep")
    older = _insert_raw(
        db_session,
        response_body=_body_with_logs(["log-keep"]),
        request_id="TEST_cov_bf_old",
    )
    newer = _insert_raw(
        db_session,
        response_body=_body_with_logs(["log-missing"]),
        request_id="TEST_cov_bf_new",
    )
    assert newer > older

    first_max, first_n = backfill_ad_coverage_daily_batch(
        db_session, after_id=0, batch_size=100
    )
    db_session.commit()
    assert first_n == 2
    assert first_max == newer
    row = _fetch_coverage_row(db_session)
    assert list(row[4]) == ["log-keep"]

    second_max, second_n = backfill_ad_coverage_daily_batch(
        db_session, after_id=0, batch_size=100
    )
    db_session.commit()
    assert second_n == 2
    assert second_max == first_max
    row = _fetch_coverage_row(db_session)
    assert list(row[4]) == ["log-keep"]

    monkeypatch.setenv(AD_COVERAGE_READ_SOURCE_ENV, AD_COVERAGE_READ_SOURCE_TABLE)
    days, total = _coverage(db_session)
    assert total == 1


def test_backfill_skips_null_day(db_session):
    _insert_raw(
        db_session,
        response_body=_body_with_logs([]),
        day=None,
        request_id="TEST_cov_null_day",
    )
    max_id, n = backfill_ad_coverage_daily_batch(db_session, after_id=0, batch_size=100)
    db_session.commit()
    assert n == 0
    count = db_session.execute(
        text("SELECT count(*) FROM plugin.ad_coverage_daily WHERE seller_id = :s"),
        {"s": _SELLER},
    ).scalar()
    assert count == 0


def test_product_level_path_unchanged_when_table_flag_on(db_session, monkeypatch):
    db_session.execute(
        text(
            """
            INSERT INTO plugin.ad_daily (
                seller_id, advertiser_id, campaign_id, product_id, endpoint, day,
                mixed_real_cost, created_at
            ) VALUES (
                :s, :a, :c, 'TEST_cov_spu', :e, :d, 1.0, now()
            )
            """
        ),
        {"s": _SELLER, "a": _ADV, "c": _CAMPAIGN, "e": _PRODUCT_EP, "d": _DAY},
    )
    db_session.commit()
    monkeypatch.setenv(AD_COVERAGE_READ_SOURCE_ENV, AD_COVERAGE_READ_SOURCE_TABLE)
    days, total = _coverage(db_session, endpoint=_PRODUCT_EP)
    assert total == 1
    assert days[_CAMPAIGN] == ["2026-09-08"]


def test_table_read_supports_requested_campaign_ids(db_session, monkeypatch):
    for cid in ("camp-a", "camp-b"):
        upsert_ad_coverage_from_archive(
            db_session,
            seller_id=_SELLER,
            advertiser_id=_ADV,
            endpoint=_OPT_EP,
            campaign_id=cid,
            kind="daily",
            day=_DAY,
            response_body=_body_with_logs([]),
        )
    db_session.commit()
    monkeypatch.setenv(AD_COVERAGE_READ_SOURCE_ENV, AD_COVERAGE_READ_SOURCE_TABLE)
    days, total = _coverage(db_session, campaign_ids=["camp-b", "camp-missing"])
    assert total == 2
    assert days["camp-b"] == ["2026-09-08"]
    assert days["camp-missing"] == []
