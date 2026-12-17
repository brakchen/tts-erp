"""enum-map 兼容路由（只读投影与已退役写入）及其 503/410 错误助手。"""


from __future__ import annotations


from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy.exc import NoResultFound
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import (
    get_session,
    require_cookie_csrf,
    require_role_at_least,
)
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
    """Project only the active published runtime key; never read legacy rows."""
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


def _enum_map_retired() -> HTTPException:
    return HTTPException(
        status_code=410,
        detail={
            "code": "enum_map_management_retired",
            "configKey": ENUM_MAP_CONFIG_KEY,
            "hint": "Manage ui.enum_map.v1 at /v2/pages/runtime-configs",
        },
    )


# ── GET /v2/config/enum-map/list — 带 id 的完整列表（管理页面用）──


@router.get("/enum-map/list")
def list_enum_map(sess: Annotated[Session, Depends(get_session)]) -> list[dict]:
    """Retained route for authenticated legacy clients; no legacy-table access."""
    raise _enum_map_retired()


# ── PUT /v2/config/enum-map — 新增/更新单条 ────────────────────────


@router.put("/enum-map")
def upsert_enum_map(
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> dict:
    """Freeze legacy writes after the normal role and cookie-CSRF checks."""
    require_role_at_least(request, "readwrite")
    require_cookie_csrf(request)

    raise _enum_map_retired()


# ── DELETE /v2/config/enum-map/{id} ─────────────────────────────────


@router.delete("/enum-map/{id}")
def delete_enum_map(
    id: int,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> dict:
    """Retired command; it never deletes or accesses legacy rows."""
    require_role_at_least(request, "readwrite")
    require_cookie_csrf(request)
    raise _enum_map_retired()
