"""Current-clone authenticated data readback, NOT traffic canary/rollout.

Only TEST runtime enum + readonly API-key facts are inserted, after fresh child and
actual parent-session identity gates. No users/login/OAuth/business commands or
browser write capability is provided. The isolated wrapper owns DB teardown;
this fixture adds no destructive cleanup or production override.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import secrets
from copy import deepcopy
from dataclasses import dataclass, field

from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from scripts._test_db_connections import RunBinding, _process_state
from tests.support.frontend_p2_binding import (
    NONCE_HEADER,
    checked_session,
    current_binding,
    verify_attestation,
)
from tests.support.frontend_p2_live import VerifiedChild

REFUSAL = "P2 isolated data verification refused"


@dataclass(frozen=True)
class VerifiedDataProbe:
    child: VerifiedChild
    prefix: str
    revision_version: int
    enum_type: str
    enum_value: str
    label_zh: str
    key_name: str
    readonly_key: str = field(repr=False)


def _require_child(child: VerifiedChild) -> tuple[str, RunBinding]:
    child.require_live()
    value, binding = current_binding()
    parent, start = _process_state(child.pid)
    if (child.binding != binding or parent != os.getpid() or start != child.start
            or not 0 < child.port < 65536 or child.port == 9877
            or child.base != f"http://127.0.0.1:{child.port}"):
        raise ValueError(REFUSAL)
    return value, binding


def _bound_json(child: VerifiedChild, path: str, headers: dict[str, str] | None = None) -> object:
    _require_child(child)
    connection = http.client.HTTPConnection("127.0.0.1", child.port, timeout=5)
    try:
        connection.request("GET", path, headers=headers or {})
        response = connection.getresponse()
        body = response.read(1_048_577)
        verify_attestation(child.attestation, child.binding, nonce=child.nonce,
                           child_pid=child.pid, child_start=child.start,
                           http_nonce=response.getheader(NONCE_HEADER))
        if response.status != 200 or len(body) > 1_048_576:
            raise ValueError(REFUSAL)
        payload = json.loads(body)
        _require_child(child)
        return payload
    finally:
        connection.close()


def verify_probe_payload(expected: dict[str, str], payload: object) -> None:
    if isinstance(payload, dict) and all(
        isinstance(category, str) and isinstance(values, dict)
        and all(isinstance(value, str) and isinstance(label, str) for value, label in values.items())
        for category, values in payload.items()
    ):
        values = payload.get(expected["enum_type"])
        if isinstance(values, dict) and values.get(expected["enum_value"]) == expected["label_zh"]:
            return
    raise ValueError(REFUSAL)


def _publish_probe_enum(session: Session, marker: str) -> int:
    """Append a TEST fact using the sole runtime publication owner."""
    from tts_erp_v2.db.models.config import RuntimeConfigItem
    from tts_erp_v2.runtime_config.enum_map import (
        ENUM_MAP_CONFIG_KEY,
        ENUM_MAP_SCHEMA,
        validate_enum_map_runtime,
    )
    from tts_erp_v2.runtime_config.repository import (
        get_item,
        publish,
        published_revision,
    )

    item = get_item(session, ENUM_MAP_CONFIG_KEY)
    if item is None:
        item = RuntimeConfigItem(config_key=ENUM_MAP_CONFIG_KEY, display_name="TEST_P2_枚举映射",
                                 json_schema=deepcopy(ENUM_MAP_SCHEMA), draft_version=0)
        session.add(item)
        session.flush()
        entries = []
    else:
        if item.retired_at is not None or item.draft_payload is not None or item.published_version is None:
            raise ValueError(REFUSAL)
        revision = published_revision(session, item)
        if revision is None:
            raise ValueError(REFUSAL)
        validate_enum_map_runtime(item.config_key, json_schema=item.json_schema,
                                  payload=revision.payload, rollout=revision.rollout)
        entries = deepcopy(revision.payload["entries"])
    entries.append({"enumType": marker, "enumValue": marker, "labelZh": marker, "sortOrder": 0})
    revision = publish(session, item=item, payload={"entries": entries},
                       comment="TEST_P2_authenticated_probe", actor="TEST_frontend_p2")
    return revision.version


def require_data_probe(probe: VerifiedDataProbe) -> tuple[str, RunBinding]:
    """Revalidate actual authenticated facts before a planned next consumer.

    The earlier returned record alone is never a standing seed/write grant.
    """
    try:
        if (not isinstance(probe, VerifiedDataProbe) or probe.prefix not in ("", "/tts")
                or type(probe.revision_version) is not int or probe.revision_version < 1):
            raise ValueError(REFUSAL)
        _require_child(probe.child)
        expected = {"enum_type": probe.enum_type, "enum_value": probe.enum_value,
                    "label_zh": probe.label_zh}
        payload = _bound_json(probe.child, probe.prefix + "/v2/config/enum-map",
                              {"Authorization": "Bearer " + probe.readonly_key})
        verify_probe_payload(expected, payload)
        return _require_child(probe.child)
    except (ValueError, TypeError, KeyError, AttributeError, OSError, RecursionError,
            http.client.HTTPException, SQLAlchemyError):
        raise ValueError(REFUSAL) from None


def seed_and_check_canary(child: VerifiedChild, *, prefix: str = "") -> VerifiedDataProbe:
    """Readback only. Identity/readiness alone must not bypass any step here."""
    try:
        if prefix not in ("", "/tts"):
            raise ValueError(REFUSAL)
        _require_child(child)
        health = _bound_json(child, prefix + "/healthz")
        if not isinstance(health, dict) or health.get("auth_mode") != "enforce":
            raise ValueError(REFUSAL)
        value, binding = _require_child(child)
        engine = create_engine(value)
        try:
            from tts_erp_v2.db.models.security import ApiKey

            factory = sessionmaker(bind=engine, expire_on_commit=False)
            with checked_session(binding, engine, factory) as session:
                _require_child(child)
                # This is the SAME session whose actual bind and DB were checked.
                marker = "TEST_P2_" + secrets.token_hex(16)
                readonly_key = "ttserp_readonly_TEST_P2_" + secrets.token_hex(24)
                revision_version = _publish_probe_enum(session, marker)
                key = ApiKey(key_hash=hashlib.sha256(readonly_key.encode()).hexdigest(),
                             key_prefix=readonly_key[:16], name=marker, role="readonly", status="active")
                session.add(key)
                session.flush()
                expected = {"enum_type": marker, "enum_value": marker, "label_zh": marker}
                _require_child(child)
                session.commit()
        finally:
            engine.dispose()
        # First authenticated data request follows successful child/parent identity;
        # API-key lookup may update last_used_at, so it is not storage-pure.
        payload = _bound_json(child, prefix + "/v2/config/enum-map",
                              {"Authorization": "Bearer " + readonly_key})
        verify_probe_payload(expected, payload)
        _require_child(child)
        return VerifiedDataProbe(child=child, prefix=prefix, revision_version=revision_version,
                                 enum_type=marker, enum_value=marker, label_zh=marker,
                                 key_name=marker, readonly_key=readonly_key)
    except (ValueError, TypeError, KeyError, AttributeError, OSError, RecursionError,
            http.client.HTTPException, SQLAlchemyError):
        # No retry, no raw payload/credentials/DB exception message in diagnostics.
        raise ValueError(REFUSAL) from None
