"""runtime configuration 路由共用助手：操作人、条目查找/409 守卫、密钥名校验、输出组装与错误包装。"""


from __future__ import annotations


from typing import Any

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.config import (
    RuntimeConfigItem,
)
from tts_erp_v2.runtime_config.repository import (
    get_item,
    published_revision,
)
from tts_erp_v2.runtime_config.validation import (
    ConfigValidationError,
)


def _runtime_actor(request: Request) -> str:
    key_hash = request.scope.get("api_key_hash")
    if isinstance(key_hash, str) and key_hash:
        return f"api_key:{key_hash[:16]}"
    return "browser-session"


def _runtime_item_or_404(sess: Session, config_key: str) -> RuntimeConfigItem:
    item = sess.get(RuntimeConfigItem, config_key)
    if item is None:
        raise HTTPException(status_code=404, detail="runtime config not found")
    return item


def _active_runtime_item_or_409(sess: Session, config_key: str) -> RuntimeConfigItem:
    item = get_item(sess, config_key)
    if item is None:
        raise HTTPException(status_code=404, detail="runtime config not found")
    if item.retired_at is not None:
        raise HTTPException(
            status_code=409, detail="runtime config is retired; restore it first"
        )
    return item


def _validate_secret_name(name: str) -> None:
    if (
        not name
        or len(name) > 128
        or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789_.-" for char in name)
    ):
        raise HTTPException(
            status_code=422,
            detail="secret name must use lowercase letters, digits, dot, dash, or underscore",
        )


def _published_out(sess: Session, item: RuntimeConfigItem) -> dict[str, Any]:
    revision = published_revision(sess, item)
    return {
        "configKey": item.config_key,
        "displayName": item.display_name,
        "publishedVersion": item.published_version,
        "hasDraft": item.draft_payload is not None,
        "updatedAt": item.updated_at.isoformat(),
        "publishedAt": revision.created_at.isoformat() if revision else None,
        "retiredAt": item.retired_at.isoformat() if item.retired_at else None,
    }


def _detail_out(sess: Session, item: RuntimeConfigItem) -> dict[str, Any]:
    revision = published_revision(sess, item)
    return {
        **_published_out(sess, item),
        "jsonSchema": item.json_schema,
        "draftPayload": item.draft_payload,
        "draftVersion": item.draft_version,
        "publishedPayload": revision.payload if revision else None,
    }


def _validation_error(
    exc: ConfigValidationError | KeyError | ValueError,
) -> HTTPException:
    return HTTPException(status_code=422, detail=str(exc))
