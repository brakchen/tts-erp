"""The fixed runtime contract for literal enum translation text."""

from __future__ import annotations

import json
from typing import Any

from tts_erp_v2.runtime_config.validation import ConfigValidationError, validate_payload

ENUM_MAP_CONFIG_KEY = "ui.enum_map.v1"
_UNSET = object()
ENUM_MAP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["entries"],
    "additionalProperties": False,
    "properties": {
        "entries": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["enumType", "enumValue", "labelZh", "sortOrder"],
                "additionalProperties": False,
                "properties": {
                    "enumType": {"type": "string", "minLength": 1, "maxLength": 64},
                    "enumValue": {"type": "string", "minLength": 1, "maxLength": 128},
                    "labelZh": {"type": "string", "minLength": 1, "maxLength": 256},
                    "sortOrder": {"type": "integer", "minimum": 0, "maximum": 2147483647},
                },
            },
        },
    },
}


def validate_enum_map_schema(schema: Any) -> None:
    """Require the immutable contract, rather than an inferred permissive schema."""
    try:
        same = json.dumps(schema, sort_keys=True, allow_nan=False) == json.dumps(
            ENUM_MAP_SCHEMA, sort_keys=True, allow_nan=False
        )
    except (TypeError, ValueError):
        same = False
    if not same:
        raise ConfigValidationError("ui.enum_map.v1 requires its fixed enum-map JSON Schema")


def validate_enum_map_payload(payload: Any) -> None:
    """Validate fields and pair uniqueness without trimming or coercing text."""
    validate_payload(payload, ENUM_MAP_SCHEMA)
    seen: set[tuple[str, str]] = set()
    for entry in payload["entries"]:
        pair = (entry["enumType"], entry["enumValue"])
        if pair in seen:
            raise ConfigValidationError("enum-map entries must have unique (enumType, enumValue) pairs")
        seen.add(pair)


def validate_enum_map_runtime(
    config_key: str,
    *,
    json_schema: Any = _UNSET,
    payload: Any = _UNSET,
    rollout: list[dict[str, Any]] | None = None,
) -> None:
    """Key-scoped guard shared by mutations and published readers."""
    if config_key != ENUM_MAP_CONFIG_KEY:
        return
    if json_schema is not _UNSET:
        validate_enum_map_schema(json_schema)
    if payload is not _UNSET:
        validate_enum_map_payload(payload)
    if rollout:
        raise ConfigValidationError("rollout is not supported for the enum map")


def project_enum_map(payload: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Build the established read response after rejecting invalid publications."""
    validate_enum_map_payload(payload)
    result: dict[str, dict[str, str]] = {}
    categories: dict[str, list[dict[str, Any]]] = {}
    for entry in payload["entries"]:
        categories.setdefault(entry["enumType"], []).append(entry)
    # Preserve category order from the published array (including the import's
    # database collation). Ties retain array order within each category.
    for category, entries in categories.items():
        result[category] = {
            entry["enumValue"]: entry["labelZh"]
            for entry in sorted(entries, key=lambda row: row["sortOrder"])
        }
    return result
