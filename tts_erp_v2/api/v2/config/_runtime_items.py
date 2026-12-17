"""runtime configuration 条目端点：创建、草稿、预览、发布、修订列表、回滚、退役、恢复与快照。"""


from __future__ import annotations


import json
from datetime import UTC, datetime
from hashlib import sha256
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, NoResultFound
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import (
    get_session,
    require_cookie_csrf,
    require_role_at_least,
)
from tts_erp_v2.db.models.config import (
    RuntimeConfigItem,
    RuntimeConfigRevision,
)
from tts_erp_v2.db.optimistic import OptimisticConflictError
from tts_erp_v2.device_agents.policy import invalidate
from tts_erp_v2.runtime_config.enum_map import (
    ENUM_MAP_CONFIG_KEY,
    validate_enum_map_runtime,
    validate_enum_map_schema,
)
from tts_erp_v2.runtime_config.repository import (
    get_item,
    lock_referenced_secrets,
    publish,
    published_revision,
    save_draft,
)
from tts_erp_v2.runtime_config.validation import (
    DEVICE_DEFAULT_KEY,
    ConfigValidationError,
    infer_schema,
    validate_payload,
    validate_runtime_mutation,
    validate_schema,
)
from tts_erp_v2.runtime_config.workflow import (
    CandidateValidationError,
    ConfigRevisionNotFound,
    ConfigVersionConflict,
    check_versions,
    review_candidate,
)


from ._enum_map import _enum_map_unavailable
from ._models import (
    RuntimeCandidatePreview,
    RuntimeConfigCreate,
    RuntimeDraftUpdate,
    RuntimePublish,
    RuntimeRollback,
    RuntimeSchemaPreview,
)
from ._router import router
from ._runtime_helpers import (
    _active_runtime_item_or_409,
    _detail_out,
    _published_out,
    _runtime_actor,
    _runtime_item_or_404,
    _validation_error,
)


@router.get("/runtime/items")
def list_runtime_config_items(
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
    include_retired: bool = Query(default=False, alias="includeRetired"),
) -> dict[str, list[dict[str, Any]]]:
    """List runtime keys; retired records are operator-only and opt-in."""
    if include_retired:
        require_role_at_least(request, "readwrite")
    statement = select(RuntimeConfigItem).order_by(RuntimeConfigItem.config_key)
    if not include_retired:
        statement = statement.where(RuntimeConfigItem.retired_at.is_(None))
    items = sess.execute(statement).scalars()
    return {"items": [_published_out(sess, item) for item in items]}


@router.post("/runtime/schema/preview")
def preview_runtime_config_schema(
    body: RuntimeSchemaPreview,
    request: Request,
) -> dict[str, dict[str, Any]]:
    """Infer the same permissive schema used when an item is created without one."""
    require_role_at_least(request, "readwrite")
    return {"jsonSchema": infer_schema(body.payload)}


@router.post("/runtime/items", status_code=201)
def create_runtime_config_item(
    body: RuntimeConfigCreate,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> dict[str, Any]:
    require_role_at_least(request, "readwrite")
    require_cookie_csrf(request)
    existing = sess.get(RuntimeConfigItem, body.config_key)
    if existing is not None:
        detail = (
            "runtime config is retired; restore it instead"
            if existing.retired_at is not None
            else "runtime config key already exists"
        )
        raise HTTPException(status_code=409, detail=detail)
    try:
        if body.config_key == ENUM_MAP_CONFIG_KEY:
            validate_enum_map_schema(body.json_schema)
        if body.json_schema is None:
            if body.draft_payload is None:
                raise ConfigValidationError(
                    "draftPayload is required when jsonSchema is omitted"
                )
            json_schema = infer_schema(body.draft_payload)
        else:
            json_schema = body.json_schema
        validate_schema(json_schema)
        if body.draft_payload is not None:
            validate_payload(body.draft_payload, json_schema)
        validate_runtime_mutation(
            body.config_key, json_schema=json_schema,
            **({"payload": body.draft_payload} if body.draft_payload is not None else {}),
        )
    except ConfigValidationError as exc:
        raise _validation_error(exc) from exc
    item = RuntimeConfigItem(
        config_key=body.config_key,
        display_name=body.display_name,
        json_schema=json_schema,
        draft_payload=body.draft_payload,
        draft_version=1 if body.draft_payload is not None else 0,
    )
    sess.add(item)
    try:
        sess.commit()
    except IntegrityError as exc:
        sess.rollback()
        raise HTTPException(
            status_code=409, detail="runtime config key already exists"
        ) from exc
    return _detail_out(sess, item)


@router.get("/runtime/items/{config_key}")
def get_runtime_config_item(
    config_key: str,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> dict[str, Any]:
    require_role_at_least(request, "readwrite")
    return _detail_out(sess, _runtime_item_or_404(sess, config_key))


@router.put("/runtime/items/{config_key}/draft")
def save_runtime_config_draft(
    config_key: str,
    body: RuntimeDraftUpdate,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> dict[str, Any]:
    require_role_at_least(request, "readwrite")
    require_cookie_csrf(request)
    item = _active_runtime_item_or_409(sess, config_key)
    if body.expected_draft_version != item.draft_version:
        raise HTTPException(
            status_code=409, detail="draft version conflict; reload before saving"
        )
    try:
        validate_payload(body.payload, item.json_schema)
        validate_runtime_mutation(
            config_key, json_schema=item.json_schema, payload=body.payload
        )
    except ConfigValidationError as exc:
        raise _validation_error(exc) from exc
    try:
        save_draft(sess, item=item, payload=body.payload)
        sess.commit()
    except OptimisticConflictError as exc:
        sess.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _detail_out(sess, item)


@router.post("/runtime/items/{config_key}/preview")
def preview_runtime_config_candidate(
    config_key: str,
    body: RuntimeCandidatePreview,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> dict[str, Any]:
    """Check a candidate against the observed versions without writing anything."""
    require_role_at_least(request, "readwrite")
    require_cookie_csrf(request)
    item = _active_runtime_item_or_409(sess, config_key)
    try:
        check_versions(
            item,
            expected_draft_version=body.expected_draft_version,
            expected_published_version=body.expected_published_version,
        )
        review = review_candidate(
            sess, item=item, payload=body.payload,
            source_revision_version=body.source_revision_version,
        )
    except CandidateValidationError as exc:
        raise HTTPException(status_code=422, detail={"code": exc.code}) from exc
    except ConfigVersionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ConfigRevisionNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "configKey": config_key,
        "draftVersion": item.draft_version,
        "publishedVersion": item.published_version,
        "hasChanges": review.has_changes,
        "publishedText": review.published_text,
        "candidateText": review.candidate_text,
        "sourceRevisionVersion": body.source_revision_version,
    }


@router.post("/runtime/items/{config_key}/publish")
def publish_runtime_config_item(
    config_key: str,
    body: RuntimePublish,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> dict[str, Any]:
    require_role_at_least(request, "readwrite")
    require_cookie_csrf(request)
    candidate_mode = "payload" in body.model_fields_set
    actor = _runtime_actor(request)

    def attempt() -> RuntimeConfigRevision:
        item = _active_runtime_item_or_409(sess, config_key)
        try:
            check_versions(
                item,
                expected_draft_version=body.expected_draft_version,
                expected_published_version=body.expected_published_version,
                check_published_version="expected_published_version" in body.model_fields_set,
            )
            payload = body.payload if candidate_mode else item.draft_payload
            if payload is None:
                raise ConfigValidationError("a draft payload is required before publishing")
            review = review_candidate(
                sess, item=item, payload=payload,
                source_revision_version=body.source_revision_version,
            )
            if candidate_mode and not review.has_changes:
                raise HTTPException(
                    status_code=409, detail="candidate matches current published configuration"
                )
            revision = publish(
                sess,
                item=item,
                payload=payload,
                comment=body.comment,
                actor=actor,
            )
        except CandidateValidationError as exc:
            if candidate_mode:
                raise HTTPException(status_code=422, detail={"code": exc.code}) from exc
            raise _validation_error(exc) from exc
        except ConfigVersionConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ConfigRevisionNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ConfigValidationError, KeyError) as exc:
            if candidate_mode:
                # repository.publish repeats business/reference checks inside
                # the publish attempt; keep its defensive failures controlled.
                code = (
                    "runtime_secret_unavailable"
                    if isinstance(exc, KeyError)
                    else "runtime_business_invalid"
                )
                raise HTTPException(status_code=422, detail={"code": code}) from exc
            raise _validation_error(exc) from exc
        sess.commit()
        return revision

    try:
        # Publication atomically checks both observed versions in the database,
        # including races with draft saves and retirement.
        revision = attempt()
    except OptimisticConflictError as exc:
        sess.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail="draft version conflict; reload before publishing",
        ) from exc
    return {"configKey": config_key, "publishedVersion": revision.version}


@router.get("/runtime/items/{config_key}/revisions")
def list_runtime_config_revisions(
    config_key: str,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> dict[str, list[dict[str, Any]]]:
    require_role_at_least(request, "readwrite")
    _runtime_item_or_404(sess, config_key)
    rows = sess.execute(
        select(RuntimeConfigRevision)
        .where(RuntimeConfigRevision.config_key == config_key)
        .order_by(RuntimeConfigRevision.version.desc())
    ).scalars()
    return {
        "items": [
            {
                "version": row.version,
                "payload": row.payload,
                "comment": row.comment,
                "createdBy": row.created_by,
                "createdAt": row.created_at.isoformat(),
            }
            for row in rows
        ]
    }


@router.post("/runtime/items/{config_key}/rollback")
def rollback_runtime_config_item(
    config_key: str,
    body: RuntimeRollback,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> dict[str, Any]:
    """Republish a historical revision as a higher immutable version."""
    require_role_at_least(request, "readwrite")
    require_cookie_csrf(request)
    actor = _runtime_actor(request)

    def attempt() -> tuple[RuntimeConfigRevision, int]:
        item = _active_runtime_item_or_409(sess, config_key)
        if body.expected_draft_version != item.draft_version:
            raise HTTPException(
                status_code=409, detail="draft version conflict; reload before rolling back"
            )
        target = sess.execute(
            select(RuntimeConfigRevision).where(
                RuntimeConfigRevision.config_key == config_key,
                RuntimeConfigRevision.version == body.target_version,
            )
        ).scalar_one_or_none()
        if target is None:
            raise HTTPException(status_code=404, detail="runtime config revision not found")
        try:
            # A revision may predate the rollout retirement, so validate the stored
            # sidecar too: retained rollout data must never become active behavior.
            validate_runtime_mutation(
                config_key, json_schema=item.json_schema,
                payload=target.payload, rollout=target.rollout
            )
            revision = publish(
                sess,
                item=item,
                payload=target.payload,
                comment=body.comment or f"rollback to version {target.version}",
                actor=actor,
            )
        except (ConfigValidationError, KeyError) as exc:
            raise _validation_error(exc) from exc
        sess.commit()
        return revision, target.version

    try:
        # Historical publication uses the same atomic version predicate.
        revision, rolled_back_from = attempt()
    except OptimisticConflictError as exc:
        sess.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail="draft version conflict; reload before publishing",
        ) from exc
    return {
        "configKey": config_key,
        "publishedVersion": revision.version,
        "rolledBackFrom": rolled_back_from,
    }


@router.post("/runtime/items/{config_key}/retire")
def retire_runtime_config_item(
    config_key: str,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> dict[str, str]:
    """Retire a key without deleting its immutable audit history."""
    require_role_at_least(request, "readwrite")
    require_cookie_csrf(request)
    item = get_item(sess, config_key)
    if item is None:
        raise HTTPException(status_code=404, detail="runtime config not found")
    if config_key == DEVICE_DEFAULT_KEY:
        raise HTTPException(status_code=409, detail="设备助手默认配置不能归档")
    if item.retired_at is None:
        # Optimistic CAS: a concurrent retire already retired the key when the
        # predicate misses; both outcomes are identical, so the request stays
        # idempotently successful (replaces the former row lock).
        sess.execute(
            update(RuntimeConfigItem)
            .where(
                RuntimeConfigItem.config_key == config_key,
                RuntimeConfigItem.retired_at.is_(None),
            )
            .values(
                retired_at=datetime.now(UTC),
                retired_by=_runtime_actor(request),
            )
        )
        invalidate(sess, config_key)
        sess.commit()
    return {"configKey": item.config_key, "status": "retired"}


@router.post("/runtime/items/{config_key}/restore")
def restore_runtime_config_item(
    config_key: str,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> dict[str, str]:
    require_role_at_least(request, "readwrite")
    require_cookie_csrf(request)
    item = get_item(sess, config_key)
    if item is None:
        raise HTTPException(status_code=404, detail="runtime config not found")
    try:
        if config_key == ENUM_MAP_CONFIG_KEY:
            validate_enum_map_schema(item.json_schema)
            if item.draft_payload is not None:
                validate_enum_map_runtime(config_key, payload=item.draft_payload)
        revision = published_revision(sess, item)
        if revision is not None:
            validate_enum_map_runtime(
                config_key, payload=revision.payload, rollout=revision.rollout
            )
    except (ConfigValidationError, NoResultFound) as exc:
        raise HTTPException(status_code=409, detail="published runtime config is invalid") from exc
    if revision is not None and config_key != ENUM_MAP_CONFIG_KEY:
        missing = lock_referenced_secrets(sess, revision.payload)
        if missing:
            names = ", ".join(sorted(missing))
            raise HTTPException(
                status_code=409,
                detail=(
                    "published payload references secrets that are retired or "
                    f"missing: {names}; restore them first"
                ),
            )
    # Optimistic CAS: restore only while still retired; a concurrent restore
    # already produced the same active state (replaces the former row lock).
    restored = sess.scalar(
        update(RuntimeConfigItem)
        .where(
            RuntimeConfigItem.config_key == config_key,
            RuntimeConfigItem.retired_at.is_not(None),
        )
        .values(retired_at=None, retired_by=None)
        .returning(RuntimeConfigItem.config_key)
    )
    if restored:
        invalidate(sess, config_key)
    sess.commit()
    return {"configKey": item.config_key, "status": "active"}


@router.get("/runtime/snapshot")
def runtime_config_snapshot(
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> Response:
    """Return each active published default payload/version with ETag caching.

    Secret references stay references here: no HTTP route ever decrypts them.
    """
    items = sess.execute(
        select(RuntimeConfigItem)
        .where(
            RuntimeConfigItem.published_version.is_not(None),
            RuntimeConfigItem.retired_at.is_(None),
        )
        .order_by(RuntimeConfigItem.config_key)
    ).scalars()
    values: dict[str, dict[str, Any]] = {}
    versions: dict[str, int] = {}
    for item in items:
        try:
            if item.config_key == ENUM_MAP_CONFIG_KEY:
                validate_enum_map_schema(item.json_schema)
            revision = published_revision(sess, item)
            if revision is not None:
                validate_enum_map_runtime(
                    item.config_key, payload=revision.payload, rollout=revision.rollout
                )
        except (ConfigValidationError, NoResultFound) as exc:
            if item.config_key == ENUM_MAP_CONFIG_KEY:
                raise _enum_map_unavailable() from exc
            raise
        assert revision is not None
        values[item.config_key] = {
            "version": revision.version,
            "payload": revision.payload,
        }
        versions[item.config_key] = revision.version
    etag_material = {"versions": versions}
    etag = (
        '"'
        + sha256(json.dumps(etag_material, sort_keys=True).encode()).hexdigest()
        + '"'
    )
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return JSONResponse(
        content={"items": values},
        headers={"ETag": etag, "Cache-Control": "private, max-age=60"},
    )
