"""Readonly enum compatibility and retired management contracts."""

from __future__ import annotations

from typing import cast

import pytest
from fastapi import HTTPException
from sqlalchemy import delete
from sqlalchemy.orm import Session
from starlette.requests import Request

from tts_erp_v2.api.v2 import config
from tts_erp_v2.db.models.config import (
    EnumMap,
    RuntimeConfigItem,
    RuntimeConfigRevision,
)
from tts_erp_v2.runtime_config.enum_map import ENUM_MAP_CONFIG_KEY, ENUM_MAP_SCHEMA

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]
ENUM_TYPE = "TEST_ENUM_RUNTIME"
BODY = {"enum_type": ENUM_TYPE, "enum_value": "TEST_value", "label_zh": "TEST_legacy", "sort_order": 2}


@pytest.fixture(autouse=True)
def cleanup_owned_enum_state(db_engine):
    def clear() -> None:
        with Session(db_engine) as session:
            session.execute(delete(RuntimeConfigRevision).where(RuntimeConfigRevision.config_key == ENUM_MAP_CONFIG_KEY))
            session.execute(delete(RuntimeConfigItem).where(RuntimeConfigItem.config_key == ENUM_MAP_CONFIG_KEY))
            session.execute(delete(EnumMap).where(EnumMap.enum_type == ENUM_TYPE))
            session.commit()

    clear()
    yield
    clear()


def _headers(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _publish(api_client, key: str, entries: list[dict]) -> None:
    created = api_client.post(
        "/v2/config/runtime/items", headers=_headers(key),
        json={"configKey": ENUM_MAP_CONFIG_KEY, "displayName": "TEST_枚举映射", "jsonSchema": ENUM_MAP_SCHEMA, "draftPayload": {"entries": entries}},
    )
    assert created.status_code == 201, created.text
    published = api_client.post(
        f"/v2/config/runtime/items/{ENUM_MAP_CONFIG_KEY}/publish", headers=_headers(key),
        json={"expectedDraftVersion": created.json()["draftVersion"]},
    )
    assert published.status_code == 200, published.text


def test_enum_read_uses_only_published_runtime_and_keeps_readonly_contract(
    api_client, db_engine, readwrite_key, readonly_key,
) -> None:
    with Session(db_engine) as session:
        session.add(EnumMap(**BODY))
        session.commit()
    unavailable = api_client.get("/v2/config/enum-map", headers=_headers(readonly_key))
    assert unavailable.status_code == 503
    assert unavailable.json()["detail"]["code"] == "enum_map_runtime_unavailable"
    entries = [{"enumType": ENUM_TYPE, "enumValue": "TEST_value", "labelZh": "TEST_published", "sortOrder": 2}]
    _publish(api_client, readwrite_key, entries)
    response = api_client.get("/v2/config/enum-map", headers=_headers(readonly_key))
    assert response.status_code == 200
    assert response.json() == {ENUM_TYPE: {"TEST_value": "TEST_published"}}
    saved = api_client.put(
        f"/v2/config/runtime/items/{ENUM_MAP_CONFIG_KEY}/draft", headers=_headers(readwrite_key),
        json={"expectedDraftVersion": 2, "payload": {"entries": [{**entries[0], "labelZh": "TEST_draft"}]}},
    )
    assert saved.status_code == 200, saved.text
    assert api_client.get("/v2/config/enum-map", headers=_headers(readonly_key)).json() == response.json()
    assert api_client.get("/v2/config/runtime/items", headers=_headers(readonly_key)).status_code == 403
    assert api_client.get("/v2/config/enum-map").status_code == 401


def test_enum_unpublished_fails_empty_publication_and_retirement_are_explicit(
    api_client, readwrite_key, readonly_key,
) -> None:
    headers = _headers(readwrite_key)
    created = api_client.post(
        "/v2/config/runtime/items", headers=headers,
        json={"configKey": ENUM_MAP_CONFIG_KEY, "displayName": "TEST_空映射", "jsonSchema": ENUM_MAP_SCHEMA},
    )
    assert created.status_code == 201, created.text
    assert api_client.get("/v2/config/enum-map", headers=_headers(readonly_key)).status_code == 503
    published = api_client.post(
        f"/v2/config/runtime/items/{ENUM_MAP_CONFIG_KEY}/publish", headers=headers,
        json={"expectedDraftVersion": 0, "expectedPublishedVersion": None, "payload": {"entries": []}},
    )
    assert published.status_code == 200, published.text
    assert api_client.get("/v2/config/enum-map", headers=_headers(readonly_key)).json() == {}
    assert api_client.post(f"/v2/config/runtime/items/{ENUM_MAP_CONFIG_KEY}/retire", headers=headers).status_code == 200
    retired = api_client.get("/v2/config/enum-map", headers=_headers(readonly_key))
    assert retired.status_code == 200 and retired.json() == {}
    snapshot = api_client.get("/v2/config/runtime/snapshot", headers=headers)
    assert snapshot.status_code == 200 and ENUM_MAP_CONFIG_KEY not in snapshot.json()["items"]


def _login(api_client, ua_user_factory, role: str) -> None:
    user = ua_user_factory("test_ua_enum_runtime", roles=(role,))
    response = api_client.post("/v2/auth/login", json={"username": user.username, "password": user.password})
    assert response.status_code == 200


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
@pytest.mark.parametrize("header", [None, "wrong"])
@pytest.mark.parametrize("role", ["operator", "admin"])
def test_retired_cookie_command_still_checks_csrf(
    api_client, ua_user_factory, method: str, header: str | None, role: str,
) -> None:
    _login(api_client, ua_user_factory, role)
    headers = {} if header is None else {"X-Requested-With": header}
    response = api_client.request(method, "/v2/config/enum-map" + ("/999999999" if method == "DELETE" else ""), headers=headers, json=BODY)
    assert response.status_code == 403
    assert "X-Requested-With" in response.json()["detail"]


@pytest.mark.parametrize("role", ["operator", "admin"])
def test_retired_cookie_management_returns_410_without_changing_legacy_rows(
    api_client, db_engine, ua_user_factory, role: str,
) -> None:
    with Session(db_engine) as session:
        row = EnumMap(**BODY)
        session.add(row)
        session.flush()
        row_id = row.id
        session.commit()
    _login(api_client, ua_user_factory, role)
    headers = {"X-Requested-With": "tts-erp"}
    for method, path in [("GET", "/v2/config/enum-map/list"), ("PUT", "/v2/config/enum-map"), ("DELETE", f"/v2/config/enum-map/{row_id}")]:
        response = api_client.request(method, path, headers=headers, json={})
        assert response.status_code == 410, response.text
        assert response.json()["detail"]["configKey"] == ENUM_MAP_CONFIG_KEY
    with Session(db_engine) as session:
        assert session.get(EnumMap, row_id).label_zh == BODY["label_zh"]


def test_retired_management_preserves_permission_tiers(api_client, readonly_key, readwrite_key) -> None:
    for method, path in [("PUT", "/v2/config/enum-map"), ("DELETE", "/v2/config/enum-map/999999999")]:
        response = api_client.request(method, path, headers=_headers(readonly_key))
        assert response.status_code == 403 and response.json()["detail"] == "requires readwrite"
        assert api_client.request(method, path, headers=_headers(readwrite_key)).status_code == 410
    assert api_client.get("/v2/config/enum-map/list", headers=_headers(readonly_key)).status_code == 410


def test_retired_commands_never_access_database_or_destructive_guard() -> None:
    class NoDatabase:
        def __getattr__(self, name):
            raise AssertionError(f"TEST retired command accessed session: {name}")

    request = Request({"type": "http", "method": "DELETE", "path": "/TEST_enum", "headers": [(b"x-requested-with", b"tts-erp")], "auth_method": "cookie", "api_key_role": "readwrite"})
    session = cast(Session, NoDatabase())
    for command in [lambda: config.upsert_enum_map(request, session), lambda: config.delete_enum_map(1, request, session), lambda: config.list_enum_map(session)]:
        with pytest.raises(HTTPException) as caught:
            command()
        assert caught.value.status_code == 410
