from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from tests.api.test_alibaba_sync_api import (
    ACCOUNT_ID,
    BASE,
    _cleanup_alibaba_rows,  # noqa: F401
    _dump_payload,
    _headers,
    _order_detail_response,
    _order_list_response,
    _post_dumps,
)

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]

ORDER_ID_1 = "TEST_backfill_001"
ORDER_ID_2 = "TEST_backfill_002"
ORDER_ID_3 = "TEST_backfill_003"
ORDER_IDS = [ORDER_ID_1, ORDER_ID_2, ORDER_ID_3]


def _seed_orders(api_client, key, order_ids=ORDER_IDS, *, status="waitbuyerreceive"):
    if status == "waitbuyerreceive":
        response = _order_list_response(order_ids)
    else:
        import json

        rows = [
            {"idStr": order_id, "status": status, "orderEntries": []}
            for order_id in order_ids
        ]
        response = {
            "data": {
                "data": {
                    "result": json.dumps({"data": {"data": rows}}, ensure_ascii=False)
                }
            }
        }
    result = _post_dumps(api_client, key, _dump_payload("order_list", response))
    assert result.status_code == 200


def _seed_detail(api_client, key, order_id):
    result = _post_dumps(
        api_client,
        key,
        _dump_payload(
            "order_detail",
            _order_detail_response(order_id),
            main_order_id=order_id,
        ),
    )
    assert result.status_code == 200


def _plan(api_client, key, *, account=ACCOUNT_ID, cursor="", limit=30):
    return api_client.post(
        f"{BASE}/backfill-plan",
        headers=_headers(key),
        json={"scope": {"accountId": account}, "cursor": cursor, "limit": limit},
    )


def test_account_wide_plan_pages_missing_details(api_client, readwrite_key):
    _seed_orders(api_client, readwrite_key)

    first = _plan(api_client, readwrite_key, limit=2)
    assert first.status_code == 200
    first_data = first.json()["data"]
    assert [task["orderId"] for task in first_data["tasks"]] == [
        ORDER_ID_1,
        ORDER_ID_2,
    ]
    assert first_data["nextCursor"] == ORDER_ID_2
    assert first_data["hasMore"] is True

    second = _plan(api_client, readwrite_key, cursor=ORDER_ID_2, limit=2)
    assert second.status_code == 200
    second_data = second.json()["data"]
    assert [task["orderId"] for task in second_data["tasks"]] == [ORDER_ID_3]
    assert second_data["nextCursor"] == ""
    assert second_data["hasMore"] is False


def test_plan_excludes_existing_detail_and_other_accounts(api_client, readwrite_key):
    _seed_orders(api_client, readwrite_key, [ORDER_ID_1, ORDER_ID_2])
    _seed_detail(api_client, readwrite_key, ORDER_ID_1)

    response = _plan(api_client, readwrite_key)
    assert response.status_code == 200
    assert [task["orderId"] for task in response.json()["data"]["tasks"]] == [ORDER_ID_2]
    assert _plan(api_client, readwrite_key, account="TEST_other").json()["data"] == {
        "tasks": [],
        "nextCursor": "",
        "hasMore": False,
    }


def test_plan_distinguishes_active_and_history_reasons(api_client, readwrite_key):
    _seed_orders(api_client, readwrite_key, [ORDER_ID_1])
    _seed_orders(api_client, readwrite_key, [ORDER_ID_2], status="success")

    response = _plan(api_client, readwrite_key)
    assert response.status_code == 200
    assert {
        task["orderId"]: task["reason"] for task in response.json()["data"]["tasks"]
    } == {ORDER_ID_1: "active", ORDER_ID_2: "history"}


def test_backfill_plan_requires_readwrite_access(api_client, readonly_key):
    anonymous = api_client.post(
        f"{BASE}/backfill-plan",
        json={"scope": {"accountId": ACCOUNT_ID}, "cursor": "", "limit": 30},
    )
    assert anonymous.status_code == 401
    assert _plan(api_client, readonly_key).status_code == 403


def test_backfill_plan_rejects_invalid_limit(api_client, readwrite_key):
    response = _plan(api_client, readwrite_key, limit=0)
    assert response.status_code == 400
    assert response.json()["code"] == "SCHEMA_INVALID"


def _report(api_client, key, results, *, collector=True):
    headers = _headers(key)
    if collector:
        headers.update(
            {
                "X-Device-Id": str(uuid.uuid4()),
                "X-Plugin-Instance-Id": str(uuid.uuid4()),
                "X-Plugin-Version": "0.7.8",
            }
        )
    return api_client.post(
        f"{BASE}/backfill-results",
        headers=headers,
        json={"scope": {"accountId": ACCOUNT_ID}, "results": results},
    )


def _backfill_logs(db_engine):
    with db_engine.connect() as conn:
        return conn.execute(
            text(
                "SELECT level, message, context FROM plugin.plugin_logs "
                "WHERE seller_id = :account AND plugin_name = 'alibaba-sync' "
                "AND context ->> 'domain' = 'backfill_result' ORDER BY id"
            ),
            {"account": ACCOUNT_ID},
        ).all()


def test_backfill_results_persist_outcomes_and_filter_recent_failure(
    api_client, readwrite_key, db_engine
):
    _seed_orders(api_client, readwrite_key)
    _seed_detail(api_client, readwrite_key, ORDER_ID_1)
    response = _report(
        api_client,
        readwrite_key,
        [
            {"orderId": ORDER_ID_1, "success": True, "attempt": 1},
            {
                "orderId": ORDER_ID_2,
                "success": False,
                "errorClass": "UPSTREAM_ERROR",
                "message": "failed",
                "attempt": 1,
            },
        ],
    )
    assert response.status_code == 200
    assert response.json()["data"] == {"received": 2}

    logs = _backfill_logs(db_engine)
    assert len(logs) == 2
    success, failure = logs
    assert success[0] == "info"
    assert success[2]["order_id"] == ORDER_ID_1
    assert success[2]["success"] is True
    assert success[2]["collector"]["pluginVersion"] == "0.7.8"
    assert failure[0] == "warn"
    assert failure[2]["order_id"] == ORDER_ID_2
    assert failure[2]["success"] is False
    assert failure[2]["error_class"] == "UPSTREAM_ERROR"

    response = _plan(api_client, readwrite_key)
    assert [task["orderId"] for task in response.json()["data"]["tasks"]] == [
        ORDER_ID_3
    ]


def test_backfill_success_requires_persisted_detail(api_client, readwrite_key, db_engine):
    _seed_orders(api_client, readwrite_key, [ORDER_ID_1])
    response = _report(api_client, readwrite_key, [{"orderId": ORDER_ID_1, "success": True}])
    assert response.status_code == 422
    assert response.json()["code"] == "DETAIL_NOT_PERSISTED"
    assert _backfill_logs(db_engine) == []


def test_backfill_failure_requires_error_class(api_client, readwrite_key):
    response = _report(
        api_client,
        readwrite_key,
        [{"orderId": ORDER_ID_2, "success": False, "message": "failed"}],
    )
    assert response.status_code == 400
    assert response.json()["code"] == "SCHEMA_INVALID"


def test_backfill_result_message_is_sanitized(api_client, readwrite_key, db_engine):
    response = _report(
        api_client,
        readwrite_key,
        [
            {
                "orderId": ORDER_ID_2,
                "success": False,
                "errorClass": "UPSTREAM_ERROR",
                "message": "bad\n" + "x" * 300,
            }
        ],
    )
    assert response.status_code == 200
    context = _backfill_logs(db_engine)[0][2]
    assert len(context["message"]) == 200
    assert "\n" not in context["message"]
    assert context["message"].startswith("bad x")


def test_backfill_results_require_readwrite_access(api_client, readonly_key):
    anonymous = api_client.post(
        f"{BASE}/backfill-results",
        json={"scope": {"accountId": ACCOUNT_ID}, "results": []},
    )
    assert anonymous.status_code == 401
    assert _report(api_client, readonly_key, []).status_code == 403
