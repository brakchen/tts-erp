"""Readonly enum business contract backed by the published runtime key."""

from __future__ import annotations

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.config import (
    RuntimeConfigItem,
    RuntimeConfigRevision,
)
from tts_erp_v2.runtime_config.enum_map import ENUM_MAP_CONFIG_KEY, ENUM_MAP_SCHEMA

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]
ENUM_TYPE = "TEST_ENUM_RUNTIME"


@pytest.fixture(autouse=True)
def cleanup_owned_enum_state(db_engine):
    def clear() -> None:
        with Session(db_engine) as session:
            session.execute(delete(RuntimeConfigRevision).where(RuntimeConfigRevision.config_key == ENUM_MAP_CONFIG_KEY))
            session.execute(delete(RuntimeConfigItem).where(RuntimeConfigItem.config_key == ENUM_MAP_CONFIG_KEY))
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
    api_client, readwrite_key, readonly_key,
) -> None:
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
