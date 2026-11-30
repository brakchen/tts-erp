"""/v2/buy-assistant/refunds 端点测试。

覆盖：批量添加幂等去重、列表倒序、已退货勾选、删除、角色门禁
（GET readonly 可读 / 写需 readwrite）、全站共享（不同身份看到同一份列表）。
"""

from __future__ import annotations

import pytest

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]

BASE = "/v2/buy-assistant/refunds"


def _headers(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def test_add_and_list_refunds(api_client, readwrite_key) -> None:
    response = api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={
            "records": [
                {"orderNo": "TEST_BA_001", "source": "hook"},
                {
                    "orderNo": "TEST_BA_002",
                    "source": "manual",
                    "createdAt": "2026-11-01T00:00:00Z",
                },
            ]
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["added"] == ["TEST_BA_001", "TEST_BA_002"]
    assert body["data"]["existing"] == []

    listed = api_client.get(BASE, headers=_headers(readwrite_key))
    assert listed.status_code == 200
    records = listed.json()["data"]["records"]
    by_no = {r["orderNo"]: r for r in records}
    assert set(by_no) == {"TEST_BA_001", "TEST_BA_002"}
    assert by_no["TEST_BA_001"]["source"] == "hook"
    assert by_no["TEST_BA_001"]["returned"] is False
    assert by_no["TEST_BA_001"]["createdBy"].startswith("key:")
    # 客户端原始创建时间被保留
    assert by_no["TEST_BA_002"]["createdAt"].startswith("2026-11-01")
    # 倒序：后创建的 TEST_BA_001 排前
    assert records[0]["orderNo"] == "TEST_BA_001"


def test_add_is_idempotent_and_does_not_clobber_state(api_client, readwrite_key) -> None:
    api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={"records": [{"orderNo": "TEST_BA_010"}]},
    )
    api_client.patch(
        f"{BASE}/TEST_BA_010",
        headers=_headers(readwrite_key),
        json={"returned": True},
    )
    dup = api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={"records": [{"orderNo": "TEST_BA_010"}, {"orderNo": "TEST_BA_010"}]},
    )
    assert dup.status_code == 200
    assert dup.json()["data"] == {"added": [], "existing": ["TEST_BA_010", "TEST_BA_010"]}

    records = api_client.get(BASE, headers=_headers(readwrite_key)).json()["data"]["records"]
    assert len(records) == 1
    assert records[0]["returned"] is True


def test_patch_and_delete(api_client, readwrite_key) -> None:
    api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={"records": [{"orderNo": "TEST_BA_020"}]},
    )
    patched = api_client.patch(
        f"{BASE}/TEST_BA_020",
        headers=_headers(readwrite_key),
        json={"returned": True},
    )
    assert patched.status_code == 200
    patched_record = patched.json()["data"]["record"]
    assert patched_record["returned"] is True
    # 响应中的 updatedAt 是触发器刷新后的新值，不再是创建时的旧值
    assert patched_record["updatedAt"] > patched_record["createdAt"]

    missing = api_client.patch(
        f"{BASE}/TEST_BA_MISSING",
        headers=_headers(readwrite_key),
        json={"returned": True},
    )
    assert missing.status_code == 404
    assert missing.json()["code"] == "NOT_FOUND"

    deleted = api_client.delete(f"{BASE}/TEST_BA_020", headers=_headers(readwrite_key))
    assert deleted.status_code == 200
    assert deleted.json()["data"]["deleted"] is True
    assert (
        api_client.delete(f"{BASE}/TEST_BA_020", headers=_headers(readwrite_key)).status_code
        == 404
    )
    records = api_client.get(BASE, headers=_headers(readwrite_key)).json()["data"]["records"]
    assert records == []


def test_roles_and_shared_list(api_client, readwrite_key, readonly_key) -> None:
    # readonly 不能写
    denied = api_client.post(
        BASE,
        headers=_headers(readonly_key),
        json={"records": [{"orderNo": "TEST_BA_030"}]},
    )
    assert denied.status_code == 403

    api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={"records": [{"orderNo": "TEST_BA_031"}]},
    )
    # readonly 可读；全站共享：另一把 key 也能看到同一份列表
    other = api_client.get(BASE, headers=_headers(readonly_key))
    assert other.status_code == 200
    other_records = other.json()["data"]["records"]
    assert [r["orderNo"] for r in other_records] == ["TEST_BA_031"]
    # 匿名 401
    assert api_client.get(BASE).status_code == 401


def test_validation_rejects_bad_payload(api_client, readwrite_key) -> None:
    blank = api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={"records": [{"orderNo": "   "}]},
    )
    assert blank.status_code == 422

    naive_ts = api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={"records": [{"orderNo": "TEST_BA_040", "createdAt": "2026-11-01 00:00:00"}]},
    )
    assert naive_ts.status_code == 422

    bad_source = api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={"records": [{"orderNo": "TEST_BA_041", "source": "unknown"}]},
    )
    assert bad_source.status_code == 422
