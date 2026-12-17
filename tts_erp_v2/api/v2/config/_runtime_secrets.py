"""runtime configuration 密钥端点：列表、写入、退役与恢复。"""


from __future__ import annotations


from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Query, Request
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import (
    get_session,
    require_cookie_csrf,
    require_role_at_least,
)
from tts_erp_v2.db.models.config import (
    RuntimeConfigSecret,
)
from tts_erp_v2.runtime_config.repository import (
    RetiredSecretError,
    secret_is_referenced_by_active_config,
    upsert_secret,
)


from ._models import RuntimeSecretUpsert
from ._router import router
from ._runtime_helpers import _runtime_actor, _validate_secret_name


@router.get("/runtime/secrets")
def list_runtime_config_secrets(
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
    include_retired: bool = Query(default=False, alias="includeRetired"),
) -> dict[str, list[dict[str, Any]]]:
    """List secret metadata; encrypted values are never returned."""
    require_role_at_least(request, "readwrite")
    statement = select(RuntimeConfigSecret).order_by(RuntimeConfigSecret.name)
    if not include_retired:
        statement = statement.where(RuntimeConfigSecret.retired_at.is_(None))
    rows = sess.execute(statement).scalars()
    return {
        "items": [
            {
                "name": row.name,
                "ref": f"secret://{row.name}",
                "fingerprint": row.fingerprint,
                "updatedAt": row.updated_at.isoformat(),
                "retiredAt": row.retired_at.isoformat() if row.retired_at else None,
            }
            for row in rows
        ]
    }


@router.put("/runtime/secrets/{name}")
def save_runtime_config_secret(
    name: str,
    body: RuntimeSecretUpsert,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> dict[str, str]:
    require_role_at_least(request, "readwrite")
    require_cookie_csrf(request)
    _validate_secret_name(name)
    try:
        row = upsert_secret(sess, name=name, value=body.value)
    except RetiredSecretError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    sess.commit()
    return {
        "name": row.name,
        "ref": f"secret://{row.name}",
        "fingerprint": row.fingerprint,
    }


@router.post("/runtime/secrets/{name}/retire")
def retire_runtime_config_secret(
    name: str,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> dict[str, str]:
    """Retire an unreferenced secret; history remains encrypted and intact."""
    require_role_at_least(request, "readwrite")
    require_cookie_csrf(request)
    _validate_secret_name(name)
    # Kept FOR UPDATE on purpose: this lock pairs with the publish-side
    # lock_referenced_secrets — together they prevent a config revision being
    # published that references a secret retired in the same instant. That
    # cross-row check-then-act pair cannot be expressed optimistically.
    row = sess.execute(
        select(RuntimeConfigSecret)
        .where(RuntimeConfigSecret.name == name)
        .with_for_update()
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="runtime config secret not found")
    if row.retired_at is None and secret_is_referenced_by_active_config(sess, name):
        raise HTTPException(
            status_code=409, detail="secret is referenced by an active config or draft"
        )
    if row.retired_at is None:
        row.retired_at = datetime.now(UTC)
        row.retired_by = _runtime_actor(request)
        sess.commit()
    return {"name": row.name, "status": "retired"}


@router.post("/runtime/secrets/{name}/restore")
def restore_runtime_config_secret(
    name: str,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> dict[str, str]:
    require_role_at_least(request, "readwrite")
    require_cookie_csrf(request)
    _validate_secret_name(name)
    exists = sess.execute(
        select(RuntimeConfigSecret.name).where(RuntimeConfigSecret.name == name)
    ).scalar_one_or_none()
    if exists is None:
        raise HTTPException(status_code=404, detail="runtime config secret not found")
    # Optimistic CAS: restore only while still retired; a concurrent restore
    # already produced the same active state (replaces the former row lock).
    sess.execute(
        update(RuntimeConfigSecret)
        .where(
            RuntimeConfigSecret.name == name,
            RuntimeConfigSecret.retired_at.is_not(None),
        )
        .values(retired_at=None, retired_by=None)
    )
    sess.commit()
    return {"name": name, "status": "active"}
