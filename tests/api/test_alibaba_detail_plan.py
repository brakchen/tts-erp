"""插件只接收本账号、本次已提供单号的补采提示。"""

import json
from datetime import UTC, datetime, timedelta

import pytest

from tests.api.test_alibaba_sync_api import (
    ACCOUNT_ID,
    BASE,
    _cleanup_alibaba_rows,  # noqa: F401
    _dump_payload,
    _headers,
    _post_dumps,
)

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]


def test_priorities_and_stale_list_recheck(api_client, readwrite_key):
    old = (datetime.now(UTC) - timedelta(days=3)).isoformat()
    rows = []
    ids = ["full", "zero", "after", "active", "missing", "new-zero", "other-line"]
    ids.append("mixed")
    for oid in ids:
        ext = {}
        if oid == "after":
            ext = {"refundStatusForAs": "refundsuccess", "refundIdForAs": "TQ1"}
        elif oid not in ("missing", "active"):
            ext = {"refundStatus": "refundsuccess", "refundId": "TQ2"}
        if oid == "mixed":
            ext.update(refundStatusForAs="waitselleragree", refundIdForAs="TQ3")
        rows.append(
            {
                "idStr": oid,
                "status": "waitbuyerreceive" if oid == "active" else "success",
                "orderEntries": [
                    {"entryId": "L", "quantity": 1, "entryExtension": ext}
                ],
            }
        )
    data = {"data": {"data": {"result": json.dumps({"data": {"data": rows}})}}}

    def put(payload):
        return _post_dumps(api_client, readwrite_key, payload)

    assert put(_dump_payload("order_list", data, created_at=old)).status_code == 200
    for oid in ("full", "zero", "new-zero", "other-line"):
        model = {
            "id": oid,
            "orderEntries": [
                {
                    "id": "X" if oid == "other-line" else "L",
                    "quantity": 1,
                    "refundCount": "0" if "zero" in oid else "1",
                }
            ],
        }
        payload = _dump_payload(
            "order_detail",
            {"data": {"model": model}},
            main_order_id=oid,
            created_at=datetime.now(UTC).isoformat() if oid == "new-zero" else old,
        )
        assert put(payload).status_code == 200

    def fetch(account=ACCOUNT_ID, **kwargs):
        body = {
            "scope": {"accountId": account},
            "domain": "order_details",
            "ids": ids,
            **kwargs,
        }
        r = api_client.post(
            f"{BASE}/has-data", headers=_headers(readwrite_key), json=body
        )
        assert r.status_code == 200
        return r.json()["data"]

    previous = fetch()
    assert "refreshPlan" not in previous
    data = fetch(includeRefreshPlan=True)
    assert data["covered"] == previous["covered"]
    assert data["recheckOrderIds"] == ["active", "mixed"]
    assert {i["orderId"]: i["reason"] for i in data["refreshPlan"]} == {
        "zero": "refund",
        "after": "refund",
        "missing": "history",
        "active": "active",
        "other-line": "refund",
        "mixed": "refund",
    }
    assert fetch(account="TEST_other", includeRefreshPlan=True)["refreshPlan"] == []
    assert fetch(includeRefreshPlan=True, ids=["missing"])["refreshPlan"] == [
        {"orderId": "missing", "reason": "history"}
    ]
