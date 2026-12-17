"""采集租约（collection lease）竞争、过期栅栏与旧版头兼容契约。"""


from __future__ import annotations


from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import text


from tests.api._analytics_t0_support import (
    ADVERTISER,
    CAMPAIGN,
    SELLER,
    _dump,
    _post,
    _post_run,
    _run_complete,
    _run_start,
    _scalar,
)


def _device(i, generation=None):
    headers = {
        "X-Plugin-Version": "0.1.269",
        "X-Plugin-Instance-Id": f"12345678-1234-4321-8123-12345678901{i}",
    }
    if generation is not None:
        headers["X-Collection-Generation"] = str(generation)
    return headers


def _lease(client, key, i, action="acquire", generation=None, advertiser=ADVERTISER):
    return client.post(
        "/v2/analytics/sync/collection-lease",
        headers={"Authorization": f"Bearer {key}", **_device(i, generation)},
        json={
            "action": action,
            "scope": {"sellerId": SELLER, "advertiserId": advertiser},
        },
    )


def test_lease_competition_is_scoped_and_expiry_fences_old_work(
    api_client, readwrite_key, db_engine
):
    c, k = api_client, readwrite_key
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda i: _lease(c, k, i).json()["data"], range(2)))
    assert sorted(item["owned"] for item in results) == [False, True]
    a = int(results[1]["owned"])
    b = 1 - a
    assert results[a]["generation"] == 1
    assert _lease(c, k, b, advertiser="TEST_other").json()["data"]["owned"]
    assert _lease(c, k, a, "renew", 1).json()["data"]["owned"]
    assert not _lease(c, k, b, "release", 1).json()["data"]["owned"]
    assert not _lease(c, k, b).json()["data"]["owned"]
    snap, at = "TEST_takeover", "2026-12-13T03:00:00Z"
    start = _run_start(snap, [CAMPAIGN], at)
    assert _post_run(c, k, start, **_device(a, 1)).status_code == 200
    assert _post(c, k, _dump(snapshot=snap), **_device(a, 1)).status_code == 200
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE plugin.ad_collection_leases SET expires_at=now()-interval '1 second' WHERE seller_id=:s"
            ),
            {"s": SELLER},
        )
    assert not _lease(c, k, a, "renew", 1).json()["data"]["owned"]
    assert _lease(c, k, b).json()["data"]["generation"] == 2
    assert _scalar(
        db_engine,
        "SELECT superseded_at IS NOT NULL FROM plugin.ad_sync_runs WHERE snapshot_id=:id",
        id=snap,
    )
    assert (
        _post_run(c, k, _run_complete(snap, at), snap, **_device(a, 1)).status_code
        == 409
    )
    assert _post(c, k, _dump(snapshot=snap), **_device(b, 2)).status_code == 409
    assert _post(c, k, _dump(kind="daily"), **_device(a, 1)).status_code == 409
    assert _post(c, k, _dump(kind="daily"), **_device(a, 2)).status_code == 409
    assert not _lease(c, k, a).json()["data"]["owned"]
    second = "TEST_success"
    assert (
        _post_run(c, k, _run_start(second, [], at), **_device(b, 2)).status_code == 200
    )
    assert (
        _post_run(c, k, _run_complete(second, at), second, **_device(b, 2)).status_code
        == 200
    )
    assert not _lease(c, k, b, "release", 2).json()["data"]["owned"]
    next_owner = _lease(c, k, a).json()["data"]
    assert next_owner["generation"] == 3
    assert next_owner["lastSuccess"]["today"]
    assert _post(c, k, _dump(kind="daily"), **_device(a, 1)).status_code == 409


def test_lease_legacy_rollout_and_bad_headers(api_client, readwrite_key, db_engine):
    c, k = api_client, readwrite_key
    assert _lease(c, k, 1, "renew").status_code == 400
    assert _lease(c, k, 1).json()["data"]["owned"]
    assert _post(c, k, _dump()).status_code == 200
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE plugin.ad_collection_leases SET enforced=true WHERE seller_id=:s"
            ),
            {"s": SELLER},
        )
    assert _post(c, k, _dump()).json()["code"] == "LEASE_LOST"
    assert _post(c, k, _dump(kind="daily"), **_device(1, "bogus")).status_code == 409
    assert (
        _post_run(c, k, _run_start("TEST_old", [], "2026-12-13T03:00:00Z")).status_code
        == 409
    )
    assert (
        _post(
            c,
            k,
            _dump(kind="daily", snapshot="TEST_daily", observed="2026-12-13T05:00:00Z"),
            **_device(1, 1),
        ).status_code
        == 200
    )
