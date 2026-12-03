"""Reserved enum runtime key validation at every publication boundary."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.config import RuntimeConfigItem, RuntimeConfigRevision
from tts_erp_v2.runtime_config.enum_map import (
    ENUM_MAP_CONFIG_KEY,
    ENUM_MAP_SCHEMA,
    project_enum_map,
    validate_enum_map_payload,
)
from tts_erp_v2.runtime_config.repository import (
    publish,
    save_draft,
    secret_is_referenced_by_active_config,
)
from tts_erp_v2.runtime_config.validation import ConfigValidationError, infer_schema
from tts_erp_v2.runtime_config.workflow import (
    CandidateValidationError,
    review_candidate,
)

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]
ENTRY = {"enumType": "TEST_custom_category", "enumValue": "TEST_value", "labelZh": "TEST_标签", "sortOrder": 0}
PAYLOAD = {"entries": [ENTRY]}
DUPLICATE = {"entries": [ENTRY, {**ENTRY, "labelZh": "TEST_duplicate"}]}
BASE = f"/v2/config/runtime/items/{ENUM_MAP_CONFIG_KEY}"


@pytest.fixture(autouse=True)
def clean_enum_key(db_engine):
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


def _create(api_client, headers: dict[str, str], payload: dict = PAYLOAD):
    response = api_client.post(
        "/v2/config/runtime/items", headers=headers,
        json={"configKey": ENUM_MAP_CONFIG_KEY, "displayName": "TEST_枚举运行配置", "jsonSchema": ENUM_MAP_SCHEMA, "draftPayload": payload},
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.parametrize("field,value", [
    ("enumType", ""), ("enumType", "T" * 65),
    ("enumValue", ""), ("enumValue", "T" * 129),
    ("labelZh", ""), ("labelZh", "T" * 257),
    ("sortOrder", -1), ("sortOrder", 2147483648),
    ("sortOrder", True), ("sortOrder", 0.0), ("sortOrder", "0"),
])
def test_enum_field_bounds_do_not_coerce(field: str, value) -> None:
    with pytest.raises(ConfigValidationError):
        validate_enum_map_payload({"entries": [{**ENTRY, field: value}]})


@pytest.mark.parametrize("payload", [{}, {"entries": [], "TEST_extra": True}, {"entries": [{**ENTRY, "TEST_extra": True}]}, DUPLICATE, {"entries": [None]}, {"entries": [{"enumType": "TEST_missing"}]}])
def test_enum_payload_rejects_missing_extra_and_duplicate_fields(payload) -> None:
    with pytest.raises(ConfigValidationError):
        validate_enum_map_payload(payload)


def test_enum_text_is_raw_categories_are_open_and_projection_is_stable() -> None:
    entries = [
        {"enumType": " TEST_unlisted ", "enumValue": " TEST_value ", "labelZh": " TEST_label ", "sortOrder": 2147483647},
        {"enumType": " TEST_unlisted ", "enumValue": "TEST_first", "labelZh": "TEST_first", "sortOrder": 0},
    ]
    before = deepcopy(entries)
    result = project_enum_map({"entries": entries})
    assert result == {" TEST_unlisted ": {"TEST_first": "TEST_first", " TEST_value ": " TEST_label "}}
    assert list(result[" TEST_unlisted "]) == ["TEST_first", " TEST_value "]
    assert entries == before


@pytest.mark.parametrize("schema", [None, {}, {"type": "object"}, infer_schema(PAYLOAD)])
def test_enum_create_cannot_use_generic_inference_or_permissive_schema(
    api_client, readwrite_key, schema,
) -> None:
    response = api_client.post(
        "/v2/config/runtime/items", headers=_headers(readwrite_key),
        json={"configKey": ENUM_MAP_CONFIG_KEY, "displayName": "TEST_bad_schema", "jsonSchema": schema, "draftPayload": PAYLOAD},
    )
    assert response.status_code == 422, response.text
    assert "fixed" in response.text


def test_enum_create_rejects_duplicate_pairs(api_client, readwrite_key) -> None:
    response = api_client.post(
        "/v2/config/runtime/items", headers=_headers(readwrite_key),
        json={"configKey": ENUM_MAP_CONFIG_KEY, "displayName": "TEST_duplicate", "jsonSchema": ENUM_MAP_SCHEMA, "draftPayload": DUPLICATE},
    )
    assert response.status_code == 422 and "unique" in response.text


def test_enum_duplicate_guard_covers_draft_preview_both_publish_modes_and_repository(
    api_client, db_engine, readwrite_key,
) -> None:
    headers = _headers(readwrite_key)
    created = _create(api_client, headers)
    draft_version = created["draftVersion"]
    invalid = {"expectedDraftVersion": draft_version, "payload": DUPLICATE}
    assert api_client.put(BASE + "/draft", headers=headers, json=invalid).status_code == 422
    invalid["expectedPublishedVersion"] = None
    preview = api_client.post(BASE + "/preview", headers=headers, json=invalid)
    assert preview.status_code == 422 and preview.json()["detail"]["code"] == "runtime_business_invalid"
    candidate = api_client.post(BASE + "/publish", headers=headers, json=invalid)
    assert candidate.status_code == 422 and candidate.json()["detail"]["code"] == "runtime_business_invalid"
    with Session(db_engine) as session:
        item = session.get(RuntimeConfigItem, ENUM_MAP_CONFIG_KEY)
        with pytest.raises(ConfigValidationError, match="unique"):
            publish(session, item=item, payload=DUPLICATE, comment="TEST_bypass", actor="TEST_actor")
        with pytest.raises(ConfigValidationError, match="unique"):
            save_draft(session, item=item, payload=DUPLICATE)
        assert item.draft_version == draft_version and item.published_version is None
        # Simulate an old/corrupt draft to exercise saved-draft publication too.
        item.draft_payload = deepcopy(DUPLICATE)
        session.commit()
    legacy = api_client.post(BASE + "/publish", headers=headers, json={"expectedDraftVersion": draft_version})
    assert legacy.status_code == 422 and "unique" in legacy.text
    with Session(db_engine) as session:
        assert session.execute(select(RuntimeConfigRevision).where(RuntimeConfigRevision.config_key == ENUM_MAP_CONFIG_KEY)).first() is None


def test_enum_schema_guard_covers_existing_item_mutations(api_client, db_engine, readwrite_key) -> None:
    headers = _headers(readwrite_key)
    _create(api_client, headers)
    with Session(db_engine) as session:
        item = session.get(RuntimeConfigItem, ENUM_MAP_CONFIG_KEY)
        item.json_schema = {"type": "object"}
        session.commit()
    body = {"expectedDraftVersion": 1, "payload": PAYLOAD}
    assert api_client.put(BASE + "/draft", headers=headers, json=body).status_code == 422
    body["expectedPublishedVersion"] = None
    preview = api_client.post(BASE + "/preview", headers=headers, json=body)
    assert preview.status_code == 422 and preview.json()["detail"]["code"] == "runtime_schema_invalid"
    assert api_client.post(BASE + "/publish", headers=headers, json=body).status_code == 422
    assert api_client.post(BASE + "/publish", headers=headers, json={"expectedDraftVersion": 1}).status_code == 422
    with Session(db_engine) as session:
        item = session.get(RuntimeConfigItem, ENUM_MAP_CONFIG_KEY)
        with pytest.raises(ConfigValidationError, match="fixed"):
            publish(session, item=item, payload=PAYLOAD, comment=None, actor="TEST_actor")


@pytest.mark.parametrize("broken", ["payload", "null_payload", "schema", "rollout", "missing_revision"])
def test_enum_broken_publication_fails_closed_in_read_snapshot_rollback_restore(
    api_client, db_engine, readwrite_key, readonly_key, broken: str,
) -> None:
    headers = _headers(readwrite_key)
    with Session(db_engine) as session:
        item = RuntimeConfigItem(config_key=ENUM_MAP_CONFIG_KEY, display_name="TEST_broken", json_schema=deepcopy(ENUM_MAP_SCHEMA), draft_version=2, published_version=1)
        session.add(item)
        session.flush()
        if broken == "schema":
            item.json_schema = {"type": "object"}
        if broken != "missing_revision":
            session.add(RuntimeConfigRevision(config_key=ENUM_MAP_CONFIG_KEY, version=1, payload=None if broken == "null_payload" else deepcopy(DUPLICATE if broken == "payload" else PAYLOAD), rollout=[{"TEST_old": True}] if broken == "rollout" else [], created_by="TEST_actor"))
        session.commit()
    read = api_client.get("/v2/config/enum-map", headers=_headers(readonly_key))
    assert read.status_code == 503, read.text
    snapshot = api_client.get("/v2/config/runtime/snapshot", headers=headers)
    assert snapshot.status_code == 503, snapshot.text
    rollback = api_client.post(BASE + "/rollback", headers=headers, json={"expectedDraftVersion": 2, "targetVersion": 1})
    assert rollback.status_code == (404 if broken == "missing_revision" else 422), rollback.text
    with Session(db_engine) as session:
        item = session.get(RuntimeConfigItem, ENUM_MAP_CONFIG_KEY)
        item.retired_at = datetime.now(UTC)
        session.commit()
    assert api_client.get("/v2/config/enum-map", headers=_headers(readonly_key)).json() == {}
    restored = api_client.post(BASE + "/restore", headers=headers)
    assert restored.status_code == 409, restored.text
    with Session(db_engine) as session:
        assert session.get(RuntimeConfigItem, ENUM_MAP_CONFIG_KEY).retired_at is not None


def test_enum_historical_sidecar_cannot_be_used_as_candidate_provenance(
    api_client, db_engine, readwrite_key,
) -> None:
    headers = _headers(readwrite_key)
    _create(api_client, headers)
    with Session(db_engine) as session:
        session.add(RuntimeConfigRevision(config_key=ENUM_MAP_CONFIG_KEY, version=1, payload=deepcopy(PAYLOAD), rollout=[{"TEST_retired": True}], created_by="TEST_actor"))
        session.commit()
    response = api_client.post(BASE + "/preview", headers=headers, json={"expectedDraftVersion": 1, "expectedPublishedVersion": None, "payload": PAYLOAD, "sourceRevisionVersion": 1})
    assert response.status_code == 422 and response.json()["detail"]["code"] == "runtime_source_rollout_invalid"


def test_enum_secret_prefixes_are_literal_without_weakening_other_keys(
    api_client, db_engine, readwrite_key, readonly_key,
) -> None:
    headers = _headers(readwrite_key)
    payload = {"entries": [{**ENTRY, "enumValue": "secret://test_enum_literal", "labelZh": "secret://TEST_LITERAL"}]}
    _create(api_client, headers, payload)
    response = api_client.post(BASE + "/publish", headers=headers, json={"expectedDraftVersion": 1})
    assert response.status_code == 200, response.text
    assert api_client.get("/v2/config/enum-map", headers=_headers(readonly_key)).json() == {ENTRY["enumType"]: {"secret://test_enum_literal": "secret://TEST_LITERAL"}}
    assert api_client.post(BASE + "/retire", headers=headers).status_code == 200
    assert api_client.post(BASE + "/restore", headers=headers).status_code == 200
    with Session(db_engine) as session:
        assert secret_is_referenced_by_active_config(session, "test_enum_literal") is False
        ordinary = RuntimeConfigItem(config_key="test_enum.ordinary", display_name="TEST_ordinary", json_schema={"type": "object"}, draft_version=0)
        with pytest.raises(CandidateValidationError) as caught:
            review_candidate(session, item=ordinary, payload={"token": "secret://test_enum_missing"})
        assert caught.value.code == "runtime_secret_unavailable"
