"""RunningHub 账号与模板路由：配置、账号校验、恢复派发、工作流检查、模板列表与新增。"""


from __future__ import annotations

import hashlib
import re
from typing import Any

from fastapi import HTTPException, Query, Request
from minio.error import S3Error
from sqlalchemy import func, select, text, update

from tts_erp_v2.api.deps import require_role_at_least
from tts_erp_v2.db.models.media import DigitalHuman
from tts_erp_v2.db.models.runninghub import (
    CloudQuota,
    VideoTemplate,
    WorkflowVersion,
    new_id,
)
from tts_erp_v2.media.repository import asset_ids_for_digital_human
from tts_erp_v2.proxy.errors import DecryptionError, SigningError
from tts_erp_v2.proxy.token_service import load_runninghub_api_key
from tts_erp_v2.runninghub.client import RemoteError
from tts_erp_v2.runninghub.media import MediaError
from tts_erp_v2.runninghub.planner import (
    PlanError,
    asset_snapshot,
    max_batch_jobs,
    template_versions,
)
from tts_erp_v2.runninghub.workflow import SPEC, WorkflowError, digest, validate_graph
from tts_erp_v2.storage.minio_client import MinioConfigError

from ._runtime import SessionDep, _client, _profile, get_store, router
from ._schemas import CheckIn, ProfileIn, StartIn, TemplateIn


@router.get("/config")
def config(session: SessionDep) -> dict:
    profile = _profile(session)
    try:
        key = load_runninghub_api_key(session, profile.credential_ref)
        configured = True
    except (SigningError, DecryptionError):
        configured = False
        key = None
    quota = (
        session.get(CloudQuota, hashlib.sha256(key.encode()).hexdigest())
        if key
        else None
    )
    return {
        "credentialRef": profile.credential_ref,
        "credentialConfigured": configured,
        "dispatchPausedReason": quota.paused_reason if quota else None,
        "workflowId": profile.workflow_id,
        "instanceType": profile.instance_type,
        "concurrency": profile.concurrency,
        "workflowVersionId": profile.workflow_version_id,
        "spec": SPEC,
        "defaultMode": "dry-run",
    }


@router.put("/config")
def set_config(body: ProfileIn, request: Request, session: SessionDep) -> dict:
    require_role_at_least(request, "readwrite")
    if not re.fullmatch(
        r"env:RUNNINGHUB_[A-Z0-9_]*API_KEY|integration:[A-Za-z0-9_-]+",
        body.credentialRef,
    ):
        raise HTTPException(422, "INVALID_CREDENTIAL_REFERENCE")
    if body.workflowId != "2111762608670990337":
        raise HTTPException(422, "WORKFLOW_MAPPING_REQUIRED")
    profile = _profile(session)
    profile.credential_ref, profile.workflow_id = body.credentialRef, body.workflowId
    profile.instance_type, profile.concurrency = body.instanceType, body.concurrency
    try:
        key = load_runninghub_api_key(session, profile.credential_ref)
    except (SigningError, DecryptionError):
        key = None
    if key:
        # Single unconditional UPDATE: the written value does not depend on
        # the previously read state, so no row lock is needed (replaces
        # FOR UPDATE). A missing quota row is simply a no-op, as before.
        session.execute(
            update(CloudQuota)
            .where(CloudQuota.id == hashlib.sha256(key.encode()).hexdigest())
            # Only an explicit operator configuration can raise a previously lowered cap.
            .values(limit_count=body.concurrency)
        )
    session.commit()
    return config(session)


@router.post("/account")
def account(request: Request, session: SessionDep) -> dict:
    require_role_at_least(request, "readwrite")
    client = _client(session, _profile(session))
    try:
        return client.account()
    except RemoteError:
        raise HTTPException(502, "RUNNINGHUB_ACCOUNT_CHECK_FAILED") from None
    finally:
        client.close()


@router.post("/dispatch/resume")
def resume_dispatch(body: StartIn, request: Request, session: SessionDep) -> dict:
    require_role_at_least(request, "readwrite")
    if not body.confirmPaid:
        raise HTTPException(409, "EXPLICIT_PAID_CONFIRMATION_REQUIRED")
    try:
        key = load_runninghub_api_key(session, _profile(session).credential_ref)
    except (SigningError, DecryptionError):
        raise HTTPException(503, "CREDENTIAL_UNAVAILABLE") from None
    # Unconditional UPDATE: clearing paused_reason does not depend on the
    # current row state, so no row lock is needed (replaces FOR UPDATE).
    session.execute(
        update(CloudQuota)
        .where(CloudQuota.id == hashlib.sha256(key.encode()).hexdigest())
        .values(paused_reason=None)
    )
    session.commit()
    return {"resumed": True}


@router.post("/workflow/check")
def check_workflow(body: CheckIn, request: Request, session: SessionDep) -> dict:
    require_role_at_least(request, "readwrite")
    profile = _profile(session)
    try:
        graph: Any = body.graph
        if graph is None:
            client = _client(session, profile)
            try:
                graph = client.workflow(profile.workflow_id)
            finally:
                client.close()
        graph = validate_graph(graph, profile.workflow_id)
    except (WorkflowError, RemoteError) as error:
        raise HTTPException(422, str(error)) from None
    content_hash = digest(graph)
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:id,0))"),
        {"id": "rh-workflow:" + content_hash},
    )
    version = session.scalar(
        select(WorkflowVersion).where(
            WorkflowVersion.workflow_id == profile.workflow_id,
            WorkflowVersion.content_hash == content_hash,
        )
    )
    if not version:
        version = WorkflowVersion(
            workflow_id=profile.workflow_id,
            content_hash=content_hash,
            graph=graph,
            validation={"valid": True, "spec": SPEC},
        )
        session.add(version)
        session.flush()
    profile.workflow_version_id = version.id
    session.commit()
    return {
        "workflowVersionId": version.id,
        "contentHash": content_hash,
        "valid": True,
        "spec": SPEC,
    }


@router.get("/templates")
def templates(
    session: SessionDep,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict:
    versions = template_versions()
    rows = session.execute(
        select(VideoTemplate, DigitalHuman.name, versions.c.version)
        .join(DigitalHuman, DigitalHuman.id == VideoTemplate.human_id)
        .join(versions, versions.c.id == VideoTemplate.id)
        .where(DigitalHuman.deleted_at.is_(None))
        .order_by(VideoTemplate.created_at.desc(), VideoTemplate.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return {"items": [_template_out(t, name, version) for t, name, version in rows]}


def _template_out(template: VideoTemplate, human_name: str, version: int) -> dict:
    return {
        "id": template.id,
        "humanId": str(template.human_id),
        "humanName": human_name,
        "name": template.name,
        "version": version,
        "clips": [
            {"assetId": clip["assetId"], "filename": clip["filename"]}
            for clip in template.clips
        ],
    }


@router.post("/templates", status_code=201)
def add_template(body: TemplateIn, session: SessionDep) -> dict:
    human = session.get(DigitalHuman, int(body.humanId))
    if not human or human.deleted_at or human.status != "active":
        raise HTTPException(422, "ACTIVE_HUMAN_REQUIRED")
    if len(body.assetIds) > max_batch_jobs():
        raise HTTPException(422, "BATCH_SIZE_EXCEEDED")
    if len(set(body.assetIds)) != len(body.assetIds):
        raise HTTPException(422, "DISTINCT_REFERENCE_CLIPS_REQUIRED")
    linked = set(asset_ids_for_digital_human(session, human.id, include_pack_videos=True))
    try:
        sources = [asset_snapshot(session, i, "video") for i in body.assetIds]
        if any(int(source["assetId"]) not in linked for source in sources):
            raise PlanError("CLIPS_MUST_BELONG_TO_HUMAN")
        template_id = new_id()
        store = get_store()
        clips = [
            store.freeze(s, f"sources/templates/{template_id}/{index}")
            for index, s in enumerate(sources, 1)
        ]
        if len({clip["etag"] for clip in clips}) != len(clips):
            raise PlanError("DISTINCT_VIDEO_CONTENTS_REQUIRED")
    except PlanError as error:
        raise HTTPException(422, str(error)) from None
    except (S3Error, MinioConfigError, MediaError, OSError):
        raise HTTPException(503, "SOURCE_SNAPSHOT_FAILED") from None
    # Publish a version in order even when multiple operators finish copying at once.
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"rh-template:{human.id}:{body.name}"},
    )
    row = VideoTemplate(
        id=template_id,
        human_id=human.id,
        name=body.name,
        clips=clips,
        created_at=func.clock_timestamp(),
    )
    session.add(row)
    session.flush()
    versions = template_versions()
    version = session.scalar(select(versions.c.version).where(versions.c.id == row.id))
    result = _template_out(row, human.name, version)
    session.commit()
    return result
