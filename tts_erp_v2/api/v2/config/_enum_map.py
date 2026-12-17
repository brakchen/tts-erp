"""enum-map 只读业务投影路由及其 503 错误助手。"""


from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException
from sqlalchemy.exc import NoResultFound
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.runtime_config.enum_map import (
    ENUM_MAP_CONFIG_KEY,
    project_enum_map,
    validate_enum_map_runtime,
    validate_enum_map_schema,
)
from tts_erp_v2.runtime_config.repository import (
    get_item,
    published_revision,
)
from tts_erp_v2.runtime_config.validation import (
    ConfigValidationError,
)

from ._router import router

# ── GET /v2/config/enum-map — 一次性返回全量 ──────────────────────


@router.get("/enum-map")
def get_enum_map(sess: Annotated[Session, Depends(get_session)]) -> dict[str, dict[str, str]]:
    """Project only the active published runtime key."""
    item = get_item(sess, ENUM_MAP_CONFIG_KEY)
    if item is not None and item.retired_at is not None:
        return {}
    if item is None or item.published_version is None:
        raise _enum_map_unavailable()
    try:
        validate_enum_map_schema(item.json_schema)
        revision = published_revision(sess, item)
        assert revision is not None
        validate_enum_map_runtime(
            item.config_key, payload=revision.payload, rollout=revision.rollout
        )
        return project_enum_map(revision.payload)
    except (ConfigValidationError, NoResultFound) as exc:
        raise _enum_map_unavailable() from exc


def _enum_map_unavailable() -> HTTPException:
    return HTTPException(status_code=503, detail={"code": "enum_map_runtime_unavailable"})
