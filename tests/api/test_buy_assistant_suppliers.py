"""/v2/buy-assistant/suppliers 端点测试。

覆盖：批量上报 upsert、按店铺名批量查询、值变化写变更日志、
角色门禁（GET readonly 可读 / 写需 readwrite）、校验拒绝非法数据、
过期软删记录对 GET 不可见且重新上报自动复活、过期未清扫记录查询时
同样不返回、同值上报刷新保留期时间戳、上报与清扫并发的行锁序列化。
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


def test_expired_unswept_record_hidden_from_get(
    api_client, readwrite_key, db_engine
) -> None:
    """已过 7 天有效期但尚未被定时任务清扫的行，GET 同样不返回。

    清扫每小时一次，查询按 updated_at 过滤兜底，避免清扫间隙内
    插件拿到过期支揽率直接展示。
    """
    from datetime import UTC, datetime, timedelta

    from sqlalchemy.orm import Session

    from tts_erp_v2.db.models.plugin import BuyAssistantSupplier

    user_id = "2218000000072"
    shop_name = "TEST_BA_过期未清扫"
    stale_at = datetime.now(UTC) - timedelta(days=8)
    with Session(bind=db_engine) as sess:
        sess.add(
            BuyAssistantSupplier(
                seller_user_id=user_id,
                seller_member_id=f"b2b-{user_id}c1844",
                shop_name=shop_name,
                zhil_rate="91.0%",
                shop_data=[{"dataKey": "支揽率", "dataValue": "91.0%"}],
                created_by="TEST_retention",
                created_at=stale_at,
                updated_at=stale_at,
            )
        )
        sess.commit()

    listed = api_client.get(
        BASE, headers=_headers(readwrite_key), params={"names": shop_name}
    )
    assert listed.status_code == 200
    assert listed.json()["data"]["records"] == []


def test_identical_report_refreshes_retention_timestamp(
    api_client, readwrite_key, db_engine, db_session
) -> None:
    """值完全相同的上报也刷新 updated_at，保留期从本次上报重新起算。

    上报行与未上报的对照行同样落在原过期 deadline 之前：deadline 之后
    执行清扫时，上报行因时间戳已刷新而存活，对照行被软删。清扫走
    db_session 的 savepoint，teardown 回滚不影响共享库。
    """
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from tts_erp_v2.db.models.plugin import BuyAssistantSupplier
    from tts_erp_v2.plugin.buy_assistant.repository import (
        soft_delete_stale_suppliers,
    )

    user_id = "2218000000082"
    control_id = "2218000000083"
    shop_name = "TEST_BA_同值续期"
    record = _record(user_id, shop_name, "91.0%")
    six_days_ago = datetime.now(UTC) - timedelta(days=6)
    with Session(bind=db_engine) as sess:
        for uid, name in ((user_id, shop_name), (control_id, "TEST_BA_同值续期对照")):
            sess.add(
                BuyAssistantSupplier(
                    seller_user_id=uid,
                    seller_member_id=f"b2b-{uid}c1844",
                    shop_name=name,
                    zhil_rate="91.0%",
                    shop_data=[{"dataKey": "支揽率", "dataValue": "91.0%"}],
                    created_by="TEST_retention",
                    created_at=six_days_ago,
                    updated_at=six_days_ago,
                )
            )
        sess.commit()

    # 值完全相同的重复上报：unchanged、不写日志，但刷新 updated_at 续期
    repost = api_client.post(
        BASE, headers=_headers(readwrite_key), json={"records": [record]}
    )
    assert repost.status_code == 200
    data = repost.json()["data"]
    assert data["unchanged"] == [user_id]
    assert data["logged"] == 0

    # 原过期 deadline（创建后 7 天）过后执行清扫：上报行存活，对照行被软删
    after_deadline = datetime.now(UTC) + timedelta(days=2)
    soft_delete_stale_suppliers(db_session, now=after_deadline)
    rows = db_session.execute(
        select(BuyAssistantSupplier).where(
            BuyAssistantSupplier.seller_user_id.in_([user_id, control_id])
        )
    ).scalars().all()
    by_uid = {row.seller_user_id: row for row in rows}
    assert by_uid[user_id].deleted_at is None
    assert by_uid[control_id].deleted_at is not None


def test_report_lock_blocks_concurrent_sweep(db_engine) -> None:
    """上报与清扫并发时按行锁序列化。

    上报的 SELECT ... FOR UPDATE 先持锁时，清扫的 UPDATE 被阻塞到上报
    提交，随后按提交后的行重评估条件：updated_at 已刷新，跳过该行——
    新上报的数据不会被并发清扫标记 deleted_at 而对 GET 隐藏。反过来
    清扫先持锁时，上报的 FOR UPDATE 等清扫提交后重读到 deleted_at，
    走复活路径清掉标记（API 层的覆盖见
    test_soft_deleted_record_hidden_and_resurrected）。
    """
    import threading
    import time
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select, update
    from sqlalchemy.orm import Session

    from tts_erp_v2.db.models.plugin import BuyAssistantSupplier
    from tts_erp_v2.plugin.buy_assistant.repository import (
        SupplierRecordIn,
        upsert_suppliers,
    )

    user_id = "2218000000084"
    identity = f"user:{user_id}"
    shop_name = "TEST_BA_并发清扫"
    stale_at = datetime.now(UTC) - timedelta(days=8)
    cutoff = datetime.now(UTC) - timedelta(days=7)
    deleted_at = datetime.now(UTC)
    with Session(bind=db_engine) as sess:
        sess.add(
            BuyAssistantSupplier(
                seller_user_id=user_id,
                seller_member_id=f"b2b-{user_id}c1844",
                shop_name=shop_name,
                zhil_rate="91.0%",
                shop_data=[{"dataKey": "支揽率", "dataValue": "91.0%"}],
                created_by="TEST_retention",
                created_at=stale_at,
                updated_at=stale_at,
            )
        )
        sess.commit()

    swept: list[int] = []
    errors: list[BaseException] = []

    def _sweep() -> None:
        """模拟 retention 清扫对同一行的 UPDATE（全表清扫的等价子集）。"""
        try:
            with Session(bind=db_engine) as sess:
                stmt = (
                    update(BuyAssistantSupplier)
                    .where(BuyAssistantSupplier.deleted_at.is_(None))
                    .where(BuyAssistantSupplier.updated_at < cutoff)
                    .where(BuyAssistantSupplier.seller_identity == identity)
                    .values(deleted_at=deleted_at)
                )
                swept.append(sess.execute(stmt).rowcount)
                sess.commit()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    upsert_sess = Session(bind=db_engine)
    try:
        result = upsert_suppliers(
            upsert_sess,
            created_by="TEST_concurrent",
            records=[
                SupplierRecordIn(
                    shop_name=shop_name,
                    zhil_rate="94.0%",
                    seller_member_id=f"b2b-{user_id}c1844",
                    seller_user_id=user_id,
                    offer_id="1077829223060",
                    shop_data=[{"dataKey": "支揽率", "dataValue": "94.0%"}],
                )
            ],
        )
        assert result.updated == [user_id]

        thread = threading.Thread(target=_sweep)
        thread.start()
        # 让清扫的 UPDATE 先撞上上报持有的行锁
        time.sleep(0.5)
        upsert_sess.commit()
        thread.join(timeout=30)
        assert not thread.is_alive()
    finally:
        upsert_sess.close()

    assert not errors, errors
    # 上报提交后清扫重评估：updated_at 已刷新为当前时间，跳过该行
    assert swept == [0]
    with Session(bind=db_engine) as check:
        row = check.execute(
            select(BuyAssistantSupplier).where(
                BuyAssistantSupplier.seller_identity == identity
            )
        ).scalar_one()
        assert row.deleted_at is None
        assert row.zhil_rate == "94.0%"
        check.delete(row)
        check.commit()


def test_sweep_locks_in_id_order_and_skips_renewed_row(db_engine) -> None:
    """清扫按主键升序加锁，与上报一致，杜绝双向持锁死锁。

    两行过期记录的 updated_at 顺序与主键顺序相反（B 主键更大但更旧）：
    若清扫按时间顺序加锁，会拿到 B 再等 A，与只持 B 的上报死锁。清扫改为
    按主键升序 SELECT FOR UPDATE 后，先锁 A 再等上报提交，随后按提交后的
    行重评估过期条件：B 已被上报刷新续期，跳过不删，只软删 A。
    """
    import threading
    import time
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from tts_erp_v2.db.models.plugin import BuyAssistantSupplier
    from tts_erp_v2.plugin.buy_assistant.repository import (
        SupplierRecordIn,
        soft_delete_stale_suppliers,
        upsert_suppliers,
    )

    uid_a = "2218000000085"
    uid_b = "2218000000086"
    now = datetime.now(UTC)
    with Session(bind=db_engine) as sess:
        # A 先建（主键小）但 updated_at 较新；B 后建（主键大）但更旧——
        # 时间顺序与主键顺序相反
        sess.add(
            BuyAssistantSupplier(
                seller_user_id=uid_a,
                seller_member_id=f"b2b-{uid_a}c1844",
                shop_name="TEST_BA_锁序A",
                zhil_rate="91.0%",
                shop_data=[{"dataKey": "支揽率", "dataValue": "91.0%"}],
                created_by="TEST_retention",
                created_at=now - timedelta(days=8),
                updated_at=now - timedelta(days=8),
            )
        )
        sess.add(
            BuyAssistantSupplier(
                seller_user_id=uid_b,
                seller_member_id=f"b2b-{uid_b}c1844",
                shop_name="TEST_BA_锁序B",
                zhil_rate="91.0%",
                shop_data=[{"dataKey": "支揽率", "dataValue": "91.0%"}],
                created_by="TEST_retention",
                created_at=now - timedelta(days=9),
                updated_at=now - timedelta(days=9),
            )
        )
        sess.commit()

    swept: list[int] = []
    errors: list[BaseException] = []

    def _sweep() -> None:
        try:
            with Session(bind=db_engine) as sess:
                swept.append(soft_delete_stale_suppliers(sess))
                sess.commit()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    upsert_sess = Session(bind=db_engine)
    try:
        # 上报刷新 B 并持有 B 的行锁，不提交；清扫随后按主键顺序先锁 A，
        # 在 B 上阻塞到上报提交
        result = upsert_suppliers(
            upsert_sess,
            created_by="TEST_concurrent",
            records=[
                SupplierRecordIn(
                    shop_name="TEST_BA_锁序B",
                    zhil_rate="94.0%",
                    seller_member_id=f"b2b-{uid_b}c1844",
                    seller_user_id=uid_b,
                    offer_id="1077829223060",
                    shop_data=[{"dataKey": "支揽率", "dataValue": "94.0%"}],
                )
            ],
        )
        assert result.updated == [uid_b]

        thread = threading.Thread(target=_sweep)
        thread.start()
        time.sleep(0.5)
        upsert_sess.commit()
        thread.join(timeout=30)
        assert not thread.is_alive()
    finally:
        upsert_sess.close()

    assert not errors, errors
    # B 已被上报刷新续期，清扫只软删 A
    assert swept == [1]
    with Session(bind=db_engine) as check:
        rows = check.execute(
            select(BuyAssistantSupplier).where(
                BuyAssistantSupplier.seller_user_id.in_([uid_a, uid_b])
            )
        ).scalars().all()
        by_uid = {row.seller_user_id: row for row in rows}
        assert by_uid[uid_a].deleted_at is not None
        assert by_uid[uid_b].deleted_at is None
        assert by_uid[uid_b].zhil_rate == "94.0%"
        for row in rows:
            check.delete(row)
        check.commit()
