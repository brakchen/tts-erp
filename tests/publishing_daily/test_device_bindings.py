from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2 import daily_video as api
from tts_erp_v2.db.models.publishing_daily import DailyDeviceBinding, DailyEvent
from tts_erp_v2.publishing.daily import device_control, repository
from tts_erp_v2.publishing.daily.domain import DailyError

pytestmark = [pytest.mark.domain_api]

SHOP_PK = 4
SHOP_ID = "TEST_SHOP_DEVICE_DELETE"
BASE = "/v2/daily-video/device-bindings"


def client(db_session: Session, *, role: str = "readwrite", method: str = "bearer") -> TestClient:
    app = FastAPI()

    @app.middleware("http")
    async def authenticated(request, call_next):
        request.scope.update(api_key_role=role, api_key_hash="TEST_key_hash", auth_method=method)
        return await call_next(request)

    app.include_router(api.router)
    app.dependency_overrides[get_session] = lambda: db_session
    return TestClient(app)


def shop(db_session: Session) -> None:
    db_session.execute(text(
        "INSERT INTO commerce.shops (id, platform, shop_id) OVERRIDING SYSTEM VALUE "
        "VALUES (:id, 'tiktok', :shop_id) ON CONFLICT DO NOTHING"
    ), {"id": SHOP_PK, "shop_id": SHOP_ID})
    db_session.flush()


def create(browser: TestClient, serial: str, *, index: int, expected_version: int = 0,
           shop_pk: int = SHOP_PK) -> dict:
    response = browser.put(f"{BASE}/{serial}", json={
        "requestId": "TEST_create_" + uuid4().hex,
        "shopPk": shop_pk, "machineLabel": "TEST-machine", "machineIndex": index,
        "enabled": True, "expectedVersion": expected_version,
    })
    assert response.status_code == 200, response.text
    return response.json()


def delete(browser: TestClient, *bindings: dict, request_id: str | None = None,
           expected: list[int] | None = None):
    versions = expected or [binding["rowVersion"] for binding in bindings]
    return browser.post(f"{BASE}/batch-delete", json={
        "requestId": request_id or "TEST_delete_" + uuid4().hex,
        "items": [
            {"deviceSerial": binding["deviceSerial"], "expectedVersion": version}
            for binding, version in zip(bindings, versions, strict=True)
        ],
    })


def binding_row(db_session: Session, serial: str) -> DailyDeviceBinding:
    db_session.expire_all()
    row = db_session.get(DailyDeviceBinding, serial)
    assert row is not None
    return row


def test_list_and_admission_map_exclude_soft_deleted_bindings(db_session: Session) -> None:
    shop(db_session)
    with client(db_session) as browser:
        kept = create(browser, "TESTDEVA", index=1)
        removed = create(browser, "TESTDEVB", index=2)
        assert delete(browser, removed).status_code == 200

    listed = client(db_session).get(BASE).json()["items"]
    assert [item["deviceSerial"] for item in listed] == [kept["deviceSerial"]]
    assert "TESTDEVB" not in repository.device_binding_map(db_session)


def test_batch_delete_soft_deletes_rows_and_keeps_per_device_audit(db_session: Session) -> None:
    shop(db_session)
    with client(db_session) as browser:
        first = create(browser, "TESTDEVA", index=1)
        second = create(browser, "TESTDEVB", index=2)
        result = delete(browser, first, second)

    assert result.status_code == 200
    assert result.json()["deleted"] == 2
    assert result.json()["serverTime"]
    for binding in (first, second):
        row = binding_row(db_session, binding["deviceSerial"])
        assert row.deleted_at is not None
        assert row.enabled is False
        assert row.version == 2
    events = list(db_session.scalars(select(DailyEvent).where(
        DailyEvent.kind == "device.binding_deleted",
        DailyEvent.payload["deviceSerial"].astext.in_(["TESTDEVA", "TESTDEVB"]),
    )))
    assert len(events) == 2
    assert {event.payload["version"] for event in events} == {2}


def test_batch_delete_conflict_deletes_nothing(db_session: Session) -> None:
    shop(db_session)
    with client(db_session) as browser:
        first = create(browser, "TESTDEVA", index=1)
        second = create(browser, "TESTDEVB", index=2)
        result = delete(browser, first, second, expected=[first["rowVersion"], second["rowVersion"] + 1])

    assert result.status_code == 409
    assert result.json()["detail"]["code"] == "VERSION_CONFLICT"
    for serial in ("TESTDEVA", "TESTDEVB"):
        row = binding_row(db_session, serial)
        assert row.deleted_at is None
        assert row.enabled is True


def test_batch_delete_of_missing_or_already_deleted_binding_is_not_found(db_session: Session) -> None:
    shop(db_session)
    with client(db_session) as browser:
        binding = create(browser, "TESTDEVA", index=1)
        assert delete(browser, {**binding, "deviceSerial": "TESTGONE"}).status_code == 404
        assert delete(browser, binding).status_code == 200
        again = delete(browser, {**binding, "rowVersion": binding["rowVersion"] + 1})

    assert again.status_code == 404
    assert again.json()["detail"]["code"] == "DEVICE_BINDING_NOT_FOUND"


def test_batch_delete_replays_the_same_request_id_without_deleting_twice(db_session: Session) -> None:
    shop(db_session)
    with client(db_session) as browser:
        binding = create(browser, "TESTDEVA", index=1)
        request_id = "TEST_replay_" + uuid4().hex
        first = delete(browser, binding, request_id=request_id)
        second = delete(browser, binding, request_id=request_id)

    assert first.status_code == second.status_code == 200
    assert first.json()["deleted"] == second.json()["deleted"] == 1
    assert binding_row(db_session, "TESTDEVA").version == 2

    with client(db_session) as browser:
        other = create(browser, "TESTDEVB", index=2)
        reused = delete(browser, other, request_id=request_id)

    assert reused.status_code == 409
    assert reused.json()["detail"]["code"] == "IDEMPOTENCY_CONFLICT"


@pytest.mark.parametrize("items,code", [
    (None, "INVALID_ITEMS"),
    ([], "INVALID_ITEMS"),
    ("TEST_not-a-list", "INVALID_ITEMS"),
    (["TEST_not-a-mapping"], "INVALID_ITEMS"),
    ([{"deviceSerial": "TESTDEVA", "expectedVersion": 1},
      {"deviceSerial": "TESTDEVA", "expectedVersion": 1}], "INVALID_ITEMS"),
    ([{"deviceSerial": "TEST-bad", "expectedVersion": 1}], "DEVICE_SERIAL_INVALID"),
    ([{"deviceSerial": "TESTDEVA"}], "EXPECTED_VERSION_REQUIRED"),
    ([{"deviceSerial": "TESTDEVA", "expectedVersion": 0}], "EXPECTED_VERSION_REQUIRED"),
    ([{"deviceSerial": f"TEST{i:04d}", "expectedVersion": 1} for i in range(201)], "INVALID_ITEMS"),
])
def test_batch_delete_rejects_invalid_items_before_writing(
    db_session: Session, items: object, code: str,
) -> None:
    body: dict = {"requestId": "TEST_invalid_" + uuid4().hex}
    if items is not None:
        body["items"] = items
    with client(db_session) as browser:
        result = browser.post(f"{BASE}/batch-delete", json=body)
    assert result.status_code == 422
    assert result.json()["detail"]["code"] == code


def test_batch_delete_keeps_role_and_csrf_gates(db_session: Session) -> None:
    body = {"requestId": "TEST_gate", "items": [
        {"deviceSerial": "TESTDEVA", "expectedVersion": 1}]}
    with client(db_session, role="readonly") as browser:
        assert browser.post(f"{BASE}/batch-delete", json=body).status_code == 403
    with client(db_session, method="cookie") as browser:
        assert browser.post(f"{BASE}/batch-delete", json=body).status_code == 403


def test_soft_delete_releases_the_machine_slot_for_another_device(db_session: Session) -> None:
    shop(db_session)
    with client(db_session) as browser:
        first = create(browser, "TESTDEVA", index=1)
        busy = browser.put(f"{BASE}/TESTDEVB", json={
            "requestId": "TEST_live_" + uuid4().hex, "shopPk": SHOP_PK,
            "machineLabel": "TEST-machine", "machineIndex": 1,
            "enabled": True, "expectedVersion": 0,
        })
        assert busy.status_code == 409
        assert busy.json()["detail"]["code"] == "MACHINE_INDEX_TAKEN"
        assert delete(browser, first).status_code == 200
        replaced = create(browser, "TESTDEVB", index=1)

    assert replaced["deviceSerial"] == "TESTDEVB"
    assert replaced["machineIndex"] == 1


def test_recreating_a_deleted_serial_revives_the_row(db_session: Session) -> None:
    shop(db_session)
    with client(db_session) as browser:
        binding = create(browser, "TESTDEVA", index=1)
        assert delete(browser, binding).status_code == 200
        revived = create(browser, "TESTDEVA", index=3)

    row = binding_row(db_session, "TESTDEVA")
    assert row.deleted_at is None
    assert row.enabled is True
    assert row.machine_index == 3
    assert row.version == 3
    assert revived["rowVersion"] == 3
    event = db_session.scalar(select(DailyEvent).where(
        DailyEvent.kind == "device.binding_changed",
        DailyEvent.payload["deviceSerial"].astext == "TESTDEVA",
    ).order_by(DailyEvent.id.desc()))
    assert event is not None and event.payload["revived"] is True


def test_deleted_device_cannot_open_remote_control(db_session: Session) -> None:
    shop(db_session)
    with client(db_session) as browser:
        binding = create(browser, "TESTDEVA", index=1)
        assert delete(browser, binding).status_code == 200

    with pytest.raises(DailyError) as error:
        device_control._binding(db_session, "TESTDEVA")
    assert error.value.code == "DEVICE_NOT_BOUND"


def test_binding_rows_carry_the_shop_alias(db_session: Session) -> None:
    shop(db_session)
    with client(db_session) as browser:
        without_alias = create(browser, "TESTDEVA", index=1)
        db_session.execute(text(
            "UPDATE commerce.shops SET shop_alias = :alias WHERE id = :id"
        ), {"alias": "TEST-4店-North", "id": SHOP_PK})
        db_session.flush()
        with_alias = create(browser, "TESTDEVB", index=2)

    assert without_alias["shopAlias"] is None
    assert with_alias["shopAlias"] == "TEST-4店-North"
    # 列表按店铺当前别名读取，不是写入时的快照。
    listed = client(db_session).get(BASE).json()["items"]
    assert [item["shopAlias"] for item in listed] == ["TEST-4店-North", "TEST-4店-North"]


def test_list_filters_still_apply_after_soft_delete(db_session: Session) -> None:
    shop(db_session)
    with client(db_session) as browser:
        first = create(browser, "TESTDEVA", index=1)
        second = create(browser, "TESTDEVB", index=2)
        assert delete(browser, first).status_code == 200

    listed = client(db_session).get(f"{BASE}?shopPk={SHOP_PK}").json()["items"]
    assert [item["deviceSerial"] for item in listed] == [second["deviceSerial"]]
    other_shop = client(db_session).get(f"{BASE}?shopPk={SHOP_PK + 1}").json()["items"]
    assert other_shop == []
    assert db_session.scalar(select(func.count()).select_from(DailyDeviceBinding)) == 2
