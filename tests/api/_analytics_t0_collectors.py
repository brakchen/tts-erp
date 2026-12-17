"""多采集器与并发安装并存时的小时字段兼容与原始请求身份契约。"""


from __future__ import annotations


from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal



from tests.api._analytics_t0_support import SELLER, _dump, _one, _post, _row, _scalar


def test_mixed_collectors_keep_only_compatible_hourly_fields(
    api_client, readwrite_key, db_engine
):
    def upload(hour, rows, kind="today"):
        payload = _dump(
            kind=kind,
            snapshot=f"TEST_mix_{hour}",
            observed=f"2026-12-13T{hour:02d}:00:00Z",
            rows=rows,
        )
        response = _post(api_client, readwrite_key, payload)
        assert response.status_code == 200, response.text

    def fact(product):
        return _one(
            db_engine,
            "SELECT mixed_real_cost, metrics_extra, onsite_mixed_real_roi2_shopping "
            "FROM plugin.ad_daily WHERE seller_id=:s AND product_id=:p",
            s=SELLER,
            p=product,
        )

    upload(
        3,
        [
            _row(
                p,
                product_status="excluded",
                onsite_mixed_real_roi2_shopping="2.9876",
                title="old",
            )
            for p in ("a", "b", "c")
        ],
    )
    legacy = [
        _row("a", title="new"),
        _row("b", "12"),
        _row("c", onsite_roi2_shopping_value="31"),
        _row("d"),
    ]
    for row in legacy:
        del row["onsite_mixed_real_roi2_shopping"]
    upload(4, legacy)
    assert tuple(fact("a")) == (
        10,
        {"product_status": "excluded", "title": "new"},
        Decimal("2.9876"),
    )
    assert tuple(fact("b")) == (12, {"product_status": "excluded"}, None)
    assert tuple(fact("c")) == (10, {"product_status": "excluded"}, None)
    assert tuple(fact("d")) == (10, {}, None)

    upload(
        5, [_row("a", product_status="available", onsite_mixed_real_roi2_shopping="0")]
    )
    assert tuple(fact("a")) == (10, {"product_status": "available"}, 0)
    upload(6, legacy)
    assert fact("a").metrics_extra["product_status"] == "available"
    upload(7, legacy, kind="daily")
    assert tuple(fact("a")) == (10, {"title": "new"}, None)


def test_simultaneous_installations_share_facts_but_keep_raw_identity(
    api_client, readwrite_key, db_engine
):
    ids = [f"12345678-1234-4321-8123-12345678901{i}" for i in range(2)]

    def post_device(i):
        return _post(
            api_client,
            readwrite_key,
            _dump(
                snapshot=f"TEST_device_{i}",
                observed=f"2026-12-13T03:0{i}:00Z",
                rows=[_row(cost=str(10 + i), product_status="available")],
            ),
            **{"X-Plugin-Version": "0.1.268", "X-Plugin-Instance-Id": ids[i]},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        for response in pool.map(post_device, range(2)):
            assert response.status_code == 200, response.text

    assert tuple(
        _one(
            db_engine,
            "SELECT count(*), sum(mixed_real_cost) FROM plugin.ad_daily WHERE seller_id=:s",
            s=SELLER,
        )
    ) == (1, 11)
    assert (
        _scalar(
            db_engine,
            "SELECT array_agg(request_body #>> '{collector,instanceId}' ORDER BY created_at) "
            "FROM plugin.ad_raw_log WHERE seller_id=:s AND request_body #>> '{collector,pluginVersion}'='0.1.268'",
            s=SELLER,
        )
        == ids
    )
    assert post_device(0).json()["data"]["applied"] is False
    assert post_device(1).status_code == 200
    equal = _dump(
        snapshot="TEST_equal", observed="2026-12-13T03:01:00Z", rows=[_row(cost="99")]
    )
    equal["dump"]["request"]["collector"] = {"instanceId": "bogus"}
    response = _post(
        api_client, readwrite_key, equal, **{"X-Plugin-Version": "invalid"}
    )
    assert response.json()["data"]["applied"] is False
    assert (
        _scalar(
            db_engine,
            "SELECT request_body -> 'collector' FROM plugin.ad_raw_log WHERE request_id=:r",
            r=equal["requestId"],
        )
        is None
    )
    assert (
        _scalar(
            db_engine,
            "SELECT sum(mixed_real_cost) FROM plugin.ad_daily WHERE seller_id=:s",
            s=SELLER,
        )
        == 11
    )
