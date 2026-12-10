"""/v2/buy-assistant/suppliers 端点测试。

覆盖：批量上报 upsert、按店铺名批量查询、值变化写变更日志、
角色门禁（GET readonly 可读 / 写需 readwrite）、校验拒绝非法数据、
过期软删记录对 GET 不可见且重新上报自动复活。
"""

from __future__ import annotations

import pytest

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]

BASE = "/v2/buy-assistant/suppliers"


def _headers(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _record(
    user_id: str = "2218000000099",
    shop_name: str = "TEST_BA_供应商A",
    zhil_rate: str = "99.8%",
    **kw: object,
) -> dict[str, object]:
    body: dict[str, object] = {
        "sellerUserId": user_id,
        "sellerMemberId": f"b2b-{user_id}c1844",
        "shopName": shop_name,
        "offerId": "1077829223060",
        "zhilRate": zhil_rate,
        "shopData": [{"dataKey": "支揽率", "dataValue": zhil_rate}],
    }
    body.update(kw)
    return body


def _login_record(
    member_id: str = "aijockjock",
    shop_name: str = "TEST_BA_登录名店铺",
    zhil_rate: str = "97.5%",
    **kw: object,
) -> dict[str, object]:
    body: dict[str, object] = {
        "sellerMemberId": member_id,
        "shopName": shop_name,
        "offerId": "1046755512150",
        "zhilRate": zhil_rate,
        "shopData": [{"dataKey": "支揽率", "dataValue": zhil_rate}],
    }
    body.update(kw)
    return body


def test_post_and_get_suppliers(api_client, readwrite_key) -> None:
    response = api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={
            "records": [
                _record("2218000000001", "TEST_BA_供应商A", "99.8%"),
                _record("2218000000002", "TEST_BA_供应商B", "85.5%"),
            ]
        },
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["created"] == ["2218000000001", "2218000000002"]
    assert data["updated"] == []
    assert data["unchanged"] == []
    assert data["logged"] == 0

    listed = api_client.get(
        BASE,
        headers=_headers(readwrite_key),
        params={"names": ["TEST_BA_供应商A", "TEST_BA_供应商B", "TEST_BA_不存在"]},
    )
    assert listed.status_code == 200
    records = listed.json()["data"]["records"]
    by_name = {r["shopName"]: r for r in records}
    assert set(by_name) == {"TEST_BA_供应商A", "TEST_BA_供应商B"}
    assert by_name["TEST_BA_供应商A"]["zhilRate"] == "99.8%"
    assert by_name["TEST_BA_供应商A"]["sellerUserId"] == "2218000000001"
    assert by_name["TEST_BA_供应商A"]["createdBy"].startswith("key:")
    # 空名 / 空白名被过滤，不报 422
    blank = api_client.get(
        BASE,
        headers=_headers(readwrite_key),
        params={"names": ["  ", "TEST_BA_供应商B", "TEST_BA_供应商B"]},
    )
    assert blank.status_code == 200
    assert [r["shopName"] for r in blank.json()["data"]["records"]] == ["TEST_BA_供应商B"]


def test_update_same_value_writes_no_log(api_client, readwrite_key) -> None:
    api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={"records": [_record("2218000000011", "TEST_BA_供应商C", "90.0%")]},
    )
    # 值完全相同的重复上报：unchanged，不写日志；offer 变化静默更新
    dup = api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={
            "records": [
                _record(
                    "2218000000011",
                    "TEST_BA_供应商C",
                    "90.0%",
                    offerId="9999999999999",
                )
            ]
        },
    )
    assert dup.status_code == 200
    data = dup.json()["data"]
    assert data["unchanged"] == ["2218000000011"]
    assert data["logged"] == 0

    records = api_client.get(
        BASE, headers=_headers(readwrite_key), params={"names": "TEST_BA_供应商C"}
    ).json()["data"]["records"]
    assert records[0]["lastOfferId"] == "9999999999999"


def test_changed_value_writes_log(api_client, readwrite_key, db_session) -> None:
    api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={"records": [_record("2218000000021", "TEST_BA_供应商D", "96.4%")]},
    )
    # 支揽率刷新：updated 且写一条日志
    updated = api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={"records": [_record("2218000000021", "TEST_BA_供应商D", "95.0%")]},
    )
    assert updated.status_code == 200
    data = updated.json()["data"]
    assert data["updated"] == ["2218000000021"]
    assert data["logged"] == 1

    records = api_client.get(
        BASE, headers=_headers(readwrite_key), params={"names": "TEST_BA_供应商D"}
    ).json()["data"]["records"]
    assert records[0]["zhilRate"] == "95.0%"
    assert records[0]["shopData"] == [{"dataKey": "支揽率", "dataValue": "95.0%"}]

    # 库内日志记录了变更前后快照
    from sqlalchemy import select

    from tts_erp_v2.db.models.plugin import (
        BuyAssistantSupplier,
        BuyAssistantSupplierLog,
    )

    supplier = db_session.execute(
        select(BuyAssistantSupplier).where(
            BuyAssistantSupplier.seller_user_id == "2218000000021"
        )
    ).scalar_one()
    logs = db_session.execute(
        select(BuyAssistantSupplierLog).where(
            BuyAssistantSupplierLog.supplier_id == supplier.id
        )
    ).scalars().all()
    assert len(logs) == 1
    assert logs[0].before_data["zhilRate"] == "96.4%"
    assert logs[0].after_data["zhilRate"] == "95.0%"
    assert logs[0].changed_by.startswith("key:")


def test_roles_and_validation(api_client, readwrite_key, readonly_key) -> None:
    # readonly 不能写
    denied = api_client.post(
        BASE,
        headers=_headers(readonly_key),
        json={"records": [_record("2218000000031", "TEST_BA_供应商E")]},
    )
    assert denied.status_code == 403

    api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={"records": [_record("2218000000031", "TEST_BA_供应商E")]},
    )
    # readonly 可读；匿名 401
    other = api_client.get(
        BASE, headers=_headers(readonly_key), params={"names": "TEST_BA_供应商E"}
    )
    assert other.status_code == 200
    assert api_client.get(BASE, params={"names": "TEST_BA_供应商E"}).status_code == 401

    # sellerUserId 非数字 / shopName 空白 → 422
    bad_uid = api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={"records": [_record("not_digits", "TEST_BA_供应商F")]},
    )
    assert bad_uid.status_code == 422

    blank_name = api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={"records": [_record("2218000000032", "   ")]},
    )
    assert blank_name.status_code == 422

    # 两个身份都没有 / sellerUserId 空白且无 memberId → 422
    missing_identity = api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={"records": [{"shopName": "TEST_BA_供应商G", "zhilRate": "90.0%"}]},
    )
    assert missing_identity.status_code == 422
    blank_identity = api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={
            "records": [
                {"sellerUserId": "  ", "shopName": "TEST_BA_供应商G", "zhilRate": "90.0%"}
            ]
        },
    )
    assert blank_identity.status_code == 422


def test_login_identity_record_without_user_id(api_client, readwrite_key) -> None:
    created = api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={"records": [_login_record()]},
    )
    assert created.status_code == 200
    assert created.json()["data"]["created"] == ["aijockjock"]

    rows = api_client.get(
        BASE, headers=_headers(readwrite_key), params={"names": "TEST_BA_登录名店铺"}
    ).json()["data"]["records"]
    assert len(rows) == 1
    assert rows[0]["sellerMemberId"] == "aijockjock"
    assert rows[0]["sellerUserId"] is None
    assert rows[0]["zhilRate"] == "97.5%"

    # 按 memberId upsert：同值 unchanged，改值 updated 且写日志
    dup = api_client.post(
        BASE, headers=_headers(readwrite_key), json={"records": [_login_record()]}
    )
    assert dup.json()["data"]["unchanged"] == ["aijockjock"]
    changed = api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={"records": [_login_record(zhil_rate="96.0%")]},
    )
    payload = changed.json()["data"]
    assert payload["updated"] == ["aijockjock"]
    assert payload["logged"] == 1

    # sellerUserId 传空串按缺省处理，不影响登录名身份
    blank_uid = api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={"records": [_login_record(zhil_rate="96.0%", sellerUserId="")]},
    )
    assert blank_uid.status_code == 200
    assert blank_uid.json()["data"]["unchanged"] == ["aijockjock"]


def test_legacy_user_id_only_client_uses_user_id_as_member(
    api_client, readwrite_key
) -> None:
    response = api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={
            "records": [
                {
                    "sellerUserId": "2218000000051",
                    "shopName": "TEST_BA_老客户端",
                    "zhilRate": "88.0%",
                }
            ]
        },
    )
    assert response.status_code == 200
    assert response.json()["data"]["created"] == ["2218000000051"]

    rows = api_client.get(
        BASE, headers=_headers(readwrite_key), params={"names": "TEST_BA_老客户端"}
    ).json()["data"]["records"]
    assert rows[0]["sellerMemberId"] == "2218000000051"
    assert rows[0]["sellerUserId"] == "2218000000051"


def test_same_shop_returns_latest_identity(api_client, readwrite_key) -> None:
    api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={"records": [_record("2218000000041", "TEST_BA_同店双身份", "90.0%")]},
    )
    api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={"records": [_login_record("aijockjock2", "TEST_BA_同店双身份", "95.0%")]},
    )
    rows = api_client.get(
        BASE,
        headers=_headers(readwrite_key),
        params={"names": "TEST_BA_同店双身份"},
    ).json()["data"]["records"]
    assert len(rows) == 1
    assert rows[0]["sellerMemberId"] == "aijockjock2"
    assert rows[0]["zhilRate"] == "95.0%"


def test_member_id_suffix_drift_keeps_one_row(
    api_client, readwrite_key, db_session
) -> None:
    from sqlalchemy import select

    from tts_erp_v2.db.models.plugin import BuyAssistantSupplier

    first = api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={
            "records": [
                _record(
                    "2218000000061",
                    "TEST_BA_后缀漂移",
                    "92.0%",
                    sellerMemberId="b2b-2218000000061c1111",
                )
            ]
        },
    )
    assert first.json()["data"]["created"] == ["2218000000061"]

    # 同一 sellerUserId、memberId 后缀变化：仍更新同一行，不新增
    second = api_client.post(
        BASE,
        headers=_headers(readwrite_key),
        json={
            "records": [
                _record(
                    "2218000000061",
                    "TEST_BA_后缀漂移",
                    "92.0%",
                    sellerMemberId="b2b-2218000000061c2222",
                )
            ]
        },
    )
    assert second.json()["data"]["unchanged"] == ["2218000000061"]

    rows = db_session.execute(
        select(BuyAssistantSupplier).where(
            BuyAssistantSupplier.shop_name == "TEST_BA_后缀漂移"
        )
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].seller_member_id == "b2b-2218000000061c2222"


def test_soft_deleted_record_hidden_and_resurrected(
    api_client, readwrite_key, db_engine
) -> None:
    """过期软删的记录对 GET 不可见；插件重新上报同一身份自动复活。

    用真实提交的 session（api_client 走独立连接，db_session 的 savepoint
    不可见）。直接 UPDATE deleted_at 模拟 retention job 的清扫结果，
    避免真实执行全库清扫误伤共享库里的其他过期行。
    """
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from tts_erp_v2.db.models.plugin import BuyAssistantSupplier

    user_id = "2218000000071"
    shop_name = "TEST_BA_过期复活"
    record = _record(user_id, shop_name, "91.0%")

    with Session(bind=db_engine) as sess:
        stale_at = datetime.now(UTC) - timedelta(days=8)
        sess.add(
            BuyAssistantSupplier(
                seller_user_id=user_id,
                seller_member_id=record["sellerMemberId"],
                shop_name=shop_name,
                zhil_rate="91.0%",
                shop_data=[{"dataKey": "支揽率", "dataValue": "91.0%"}],
                created_by="TEST_retention",
                created_at=stale_at,
                updated_at=stale_at,
            )
        )
        sess.commit()
        # 模拟 retention job：8 天未刷新 → 软删
        row = sess.execute(
            select(BuyAssistantSupplier).where(
                BuyAssistantSupplier.seller_user_id == user_id
            )
        ).scalar_one()
        row.deleted_at = datetime.now(UTC)
        sess.commit()

    # 软删后 GET 不可见
    listed = api_client.get(
        BASE, headers=_headers(readwrite_key), params={"names": shop_name}
    )
    assert listed.status_code == 200
    assert listed.json()["data"]["records"] == []

    # 重新上报同一身份：复活计入 updated，值未变不写日志
    repost = api_client.post(
        BASE, headers=_headers(readwrite_key), json={"records": [record]}
    )
    assert repost.status_code == 200
    data = repost.json()["data"]
    assert data["updated"] == [user_id]
    assert data["logged"] == 0

    rows = api_client.get(
        BASE, headers=_headers(readwrite_key), params={"names": shop_name}
    ).json()["data"]["records"]
    assert len(rows) == 1
    assert rows[0]["zhilRate"] == "91.0%"
