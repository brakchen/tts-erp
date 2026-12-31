"""Provider-neutral video generation routes.

Secrets stay server-side: profiles store credential references only, and paid
provider operations are never executed synchronously by these endpoints.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from minio.error import S3Error
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import (
    get_session,
    require_cookie_csrf,
    require_role_at_least,
)
from tts_erp_v2.db.models.config import RuntimeConfigSecret
from tts_erp_v2.db.models.runninghub import (
    GenerationArtifact,
    GenerationAttempt,
    GenerationBatch,
    GenerationJob,
    ProviderProfile,
    ProviderResource,
    WorkflowVersion,
    new_id,
)
from tts_erp_v2.proxy.errors import DecryptionError, SigningError
from tts_erp_v2.runtime_config.repository import RetiredSecretError, upsert_secret
from tts_erp_v2.runninghub.media import MediaError, ObjectStore
from tts_erp_v2.runninghub.planner import (
    PlanError,
    asset_snapshot,
    max_batch_jobs,
)
from tts_erp_v2.runninghub.repository import request_termination
from tts_erp_v2.runninghub.workflow import WORKFLOW_ID as RUNNINGHUB_WORKFLOW_ID
from tts_erp_v2.runninghub.workflow import digest
from tts_erp_v2.storage.minio_client import MinioConfigError
from tts_erp_v2.video_generation import registry
from tts_erp_v2.video_generation.contracts import (
    MAX_SEED,
    ContractError,
    JobSnapshot,
    ProviderError,
)
from tts_erp_v2.video_generation.registry import RegistryError

from ._schemas import (
    VideoGenerationBatchIn,
    VideoGenerationCancelIn,
    VideoGenerationEstimateIn,
    VideoGenerationMediaRefIn,
    VideoGenerationProviderProfileIn,
    VideoGenerationStartIn,
    VideoGenerationWorkflowBindingIn,
)

SessionDep = Annotated[Session, Depends(get_session)]

UNSUBMITTED_JOB_STATES = ("PLANNED", "DEFERRED")
SKU_INVENTORY_NOTE = (
    "SKU 列表来自供应商规格查询，仅供参考，不代表实时库存或可用余量；"
    "实际可购卡数与库存以确认支付后创建实例的结果为准。"
)

_CREDENTIAL_SECRET_KEYS = {
    "apikey",
    "api_key",
    "apisecret",
    "api_secret",
    "secret",
    "secretkey",
    "secret_key",
    "password",
    "token",
    "accesstoken",
    "access_token",
    "privatekey",
    "private_key",
}


class SafeInputRoute(APIRoute):
    """Never echo rejected credential or payload values in 422 responses."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def safe_handler(request: Request):
            try:
                return await handler(request)
            except RequestValidationError as error:
                return JSONResponse(
                    status_code=422,
                    content={
                        "detail": [
                            {
                                "loc": item["loc"],
                                "type": item["type"],
                                "msg": "Invalid request field",
                            }
                            for item in error.errors()
                        ]
                    },
                )

        return safe_handler


def gate(request: Request) -> None:
    role = "readonly" if request.method in {"GET", "HEAD", "OPTIONS"} else "readwrite"
    require_role_at_least(request, role)
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        require_cookie_csrf(request)


router = APIRouter(
    prefix="/v2/video-generation",
    tags=["video-generation"],
    dependencies=[Depends(gate)],
    route_class=SafeInputRoute,
)


def get_store() -> ObjectStore:
    return ObjectStore()


def get_provider_adapter(session: Session, profile: ProviderProfile) -> Any:
    """Build an adapter for read-only SKU queries; tests inject a fake here."""
    if profile.provider == "aigate":
        try:
            from tts_erp_v2.video_generation.providers.aigate import AigateAdapter
        except ImportError:
            raise ProviderError(
                "PROVIDER_ADAPTER_UNAVAILABLE", kind="CONFIGURATION"
            ) from None
        kwargs: dict[str, Any] = {
            "credential_ref": profile.credential_ref,
            "session": session,
            "config": profile.config or {},
        }
        base_url = (profile.config or {}).get("baseUrl")
        if base_url:
            kwargs["base_url"] = base_url
        return AigateAdapter(**kwargs)
    raise ProviderError("PROVIDER_ADAPTER_UNAVAILABLE", kind="CONFIGURATION")


def _actor(request: Request) -> str:
    return (
        "user:" + str(request.scope.get("user_id"))
        if request.scope.get("user_id")
        else "key:" + str(request.scope.get("api_key_id", "operator"))
    )


def _public_config(config: dict[str, Any] | None) -> dict[str, Any]:
    hidden = {"credentialref", "apikey", "api_key", "secret", "password", "token"}
    return {
        k: v
        for k, v in (config or {}).items()
        if k.lower() not in hidden and "secret" not in k.lower()
    }


_SECRET_REFERENCE = re.compile(r"^secret://([a-z0-9_.-]{1,128})$")
_SECRET_NAME = re.compile(r"^[a-z0-9_.-]{1,128}$")


def _provider_secret_name(provider_id: str) -> str:
    """Deterministic, collision-resistant config-center secret name for a profile API key."""
    safe = re.sub(r"[^a-z0-9_.-]", "-", provider_id.lower())[:48]
    digest = hashlib.sha256(provider_id.encode("utf-8")).hexdigest()[:16]
    return f"vg-{safe}-{digest}-api-key"


def _credential_out(
    session: Session, profile: ProviderProfile
) -> dict[str, Any]:
    ref = profile.credential_ref or ""
    if ref.startswith("secret://"):
        match = _SECRET_REFERENCE.fullmatch(ref)
        if match is None:
            return {"source": "config_center", "configured": False, "secretName": None,
                    "fingerprint": None, "updatedAt": None, "retired": False}
        row = session.get(RuntimeConfigSecret, match.group(1))
        retired = bool(row is not None and row.retired_at is not None)
        return {
            "source": "config_center",
            "configured": bool(row is not None and not retired),
            "secretName": match.group(1),
            "fingerprint": row.fingerprint if row is not None else None,
            "updatedAt": (
                row.updated_at.isoformat()
                if row is not None and row.updated_at is not None
                else None
            ),
            "retired": retired,
        }
    if ref.startswith("env:"):
        name = ref[4:]
        return {
            "source": "env",
            "configured": bool(os.environ.get(name, "").strip()),
            "secretName": name,
            "fingerprint": None,
            "updatedAt": None,
            "retired": False,
        }
    if ref.startswith("integration:"):
        return {
            "source": "integration",
            "configured": None,
            "secretName": ref[12:],
            "fingerprint": None,
            "updatedAt": None,
            "retired": False,
        }
    return {"source": "none", "configured": False, "secretName": None,
            "fingerprint": None, "updatedAt": None, "retired": False}


def _profile_out(session: Session, profile: ProviderProfile) -> dict[str, Any]:
    return {
        "id": profile.id,
        "provider": profile.provider,
        "config": _public_config(profile.config),
        "concurrency": profile.concurrency,
        "priority": profile.priority,
        "enabled": profile.enabled,
        "credential": _credential_out(session, profile),
        "workflowBindings": profile.workflow_bindings or {},
        "defaultWorkflows": profile.default_workflows or [],
        "createdAt": profile.created_at,
    }


def _valid_credential_ref(provider: str, ref: str) -> bool:
    if ref.startswith("secret://"):
        return bool(_SECRET_REFERENCE.fullmatch(ref))
    if ref.startswith("env:"):
        name = ref[4:]
        if provider == "aigate":
            return bool(re.fullmatch(r"AIGATE_[A-Z0-9_]*API_KEY", name))
        if provider == "runninghub":
            return bool(re.fullmatch(r"RUNNINGHUB_[A-Z0-9_]*API_KEY", name))
        return bool(re.fullmatch(r"[A-Z][A-Z0-9_]*API_KEY", name))
    if ref.startswith("integration:"):
        return bool(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", ref[12:]))
    return False


def _assert_no_plaintext_secrets(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            normalized = str(key).replace("-", "_").lower()
            if normalized in _CREDENTIAL_SECRET_KEYS:
                raise HTTPException(422, "PLAINTEXT_SECRET_FORBIDDEN")
            _assert_no_plaintext_secrets(item)
    elif isinstance(value, list):
        for item in value:
            _assert_no_plaintext_secrets(item)


def _batch(session: Session, batch_id: str, *, lock: bool = False) -> GenerationBatch:
    query = select(GenerationBatch).where(GenerationBatch.id == batch_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = session.scalar(query)
    if row is None:
        raise HTTPException(404, "BATCH_NOT_FOUND")
    return row


def _profile(session: Session, profile_id: str) -> ProviderProfile:
    row = session.get(ProviderProfile, profile_id)
    if row is None:
        raise HTTPException(404, "PROVIDER_PROFILE_NOT_FOUND")
    return row


def _resource_out(row: ProviderResource) -> dict[str, Any]:
    return {
        "id": row.id,
        "batchId": row.batch_id,
        "providerProfileId": row.provider_profile_id,
        "skuName": row.sku_name,
        "status": row.status,
        "remoteId": row.remote_id,
        "error": row.error,
        "createdAt": row.created_at,
    }


def _job_summary(job: GenerationJob) -> dict[str, Any]:
    inputs = job.inputs or {}
    image = inputs.get("image") or {}
    video = inputs.get("video") or {}
    public_keys = ("assetId", "filename", "contentType", "sizeBytes")
    return {
        "id": job.id,
        "batchId": job.batch_id,
        "status": job.status,
        "seed": job.seed,
        "error": job.error,
        "identity": job.identity,
        "attemptId": job.current_attempt_id,
        "productImage": {k: image[k] for k in public_keys if k in image},
        "referenceVideo": {k: video[k] for k in public_keys if k in video},
        "createdAt": job.created_at,
    }


def _batch_out(
    session: Session, batch: GenerationBatch, *, detail: bool = False
) -> dict[str, Any]:
    if detail:
        jobs = list(
            session.scalars(
                select(GenerationJob)
                .where(GenerationJob.batch_id == batch.id)
                .order_by(GenerationJob.created_at, GenerationJob.id)
            )
        )
        counts: dict[str, int] = {}
        for job in jobs:
            counts[job.status] = counts.get(job.status, 0) + 1
        total = len(jobs)
    else:
        counts = dict(
            session.execute(
                select(GenerationJob.status, func.count())
                .where(GenerationJob.batch_id == batch.id)
                .group_by(GenerationJob.status)
            ).all()
        )
        total = sum(counts.values())
        jobs = []
    config = batch.config or {}
    out: dict[str, Any] = {
        "id": batch.id,
        "requestId": batch.id,
        "mode": batch.mode,
        "status": batch.status,
        "error": batch.error,
        "workflowId": config.get("logicalWorkflowId") or config.get("workflowId"),
        "workflowVersion": config.get("workflowVersion"),
        "jobCount": total,
        "total": total,
        "counts": counts,
        "config": _public_config(config),
        "providerProfileId": config.get("providerProfileId"),
        "skuName": config.get("skuName"),
        "gpuCount": config.get("gpuCount"),
        "createdAt": batch.created_at,
        "createdBy": batch.created_by,
    }
    if detail:
        resources = session.scalars(
            select(ProviderResource)
            .where(ProviderResource.batch_id == batch.id)
            .order_by(ProviderResource.created_at, ProviderResource.id)
        )
        out["jobs"] = [_job_summary(job) for job in jobs]
        out["resources"] = [_resource_out(row) for row in resources]
    return out


def _resolve_media_source(
    session: Session, ref: VideoGenerationMediaRefIn, kind: Literal["image", "video"]
) -> dict[str, Any]:
    prefix = "image/" if kind == "image" else "video/"
    if ref.assetId is None:
        raise HTTPException(422, "MEDIA_ASSET_ID_REQUIRED")
    try:
        source = asset_snapshot(session, ref.assetId, kind)
    except PlanError as error:
        raise HTTPException(422, str(error)) from None
    if not str(source.get("contentType", "")).startswith(prefix):
        raise HTTPException(422, f"FROZEN_{kind.upper()}_REQUIRED")
    return source


def _artifact_items(session: Session, job: GenerationJob) -> list[dict[str, Any]]:
    rows = (
        session.execute(
            select(GenerationArtifact)
            .join(
                GenerationAttempt, GenerationAttempt.id == GenerationArtifact.attempt_id
            )
            .where(GenerationAttempt.job_id == job.id)
            .order_by(GenerationArtifact.created_at, GenerationArtifact.id)
        )
        .scalars()
        .all()
    )
    store = None
    if rows:
        try:
            store = get_store()
        except MinioConfigError:
            store = None
    return [
        {
            "id": row.id,
            "attemptId": row.attempt_id,
            "kind": row.kind,
            "spec": row.spec,
            "sha256": row.sha256,
            "objectKey": row.object_key,
            "url": store.url(row.bucket, row.object_key) if store else None,
            "captionUrl": (
                store.url(row.bucket, row.caption_object_key)
                if store and row.caption_object_key
                else None
            ),
            "captionLanguage": row.caption_language,
        }
        for row in rows
    ]


@router.get("/providers")
def list_providers(session: SessionDep) -> dict[str, Any]:
    rows = session.scalars(
        select(ProviderProfile).order_by(
            ProviderProfile.priority, ProviderProfile.created_at, ProviderProfile.id
        )
    )
    return {"items": [_profile_out(session, row) for row in rows]}


@router.put("/providers/{provider_id}")
def put_provider(
    provider_id: str, body: VideoGenerationProviderProfileIn, session: SessionDep
) -> dict[str, Any]:
    if len(provider_id) > 100 or not provider_id.strip():
        raise HTTPException(422, "INVALID_PROVIDER_PROFILE_ID")
    profile = session.get(ProviderProfile, provider_id)
    provider = body.provider or (profile.provider if profile else "aigate")
    _assert_no_plaintext_secrets(body.config)
    if body.apiKey is not None and body.credentialRef is not None:
        raise HTTPException(422, "AMBIGUOUS_CREDENTIAL")
    credential_ref = body.credentialRef
    if body.apiKey is not None:
        api_key = body.apiKey.strip()
        if not api_key:
            raise HTTPException(422, "INVALID_CREDENTIAL_REFERENCE")
        existing = _SECRET_REFERENCE.fullmatch(profile.credential_ref or "") if profile else None
        secret_name = existing.group(1) if existing is not None else _provider_secret_name(provider_id)
        if not _SECRET_NAME.fullmatch(secret_name):
            raise HTTPException(422, "INVALID_CREDENTIAL_REFERENCE")
        try:
            upsert_secret(session, name=secret_name, value=api_key)
        except RetiredSecretError:
            raise HTTPException(409, "CREDENTIAL_SECRET_RETIRED") from None
        credential_ref = f"secret://{secret_name}"
    elif credential_ref is None and profile is None:
        credential_ref = f"secret://{_provider_secret_name(provider_id)}"
    if credential_ref is not None and not _valid_credential_ref(
        provider, credential_ref
    ):
        raise HTTPException(422, "INVALID_CREDENTIAL_REFERENCE")
    if profile is None:
        profile = ProviderProfile(
            id=provider_id,
            provider=provider,
            credential_ref=credential_ref or f"secret://{_provider_secret_name(provider_id)}",
            config=body.config,
            concurrency=body.concurrency,
            priority=body.priority,
            enabled=body.enabled,
        )
        session.add(profile)
    else:
        profile.provider = provider
        if credential_ref is not None:
            profile.credential_ref = credential_ref
        profile.config = body.config
        profile.concurrency = body.concurrency
        profile.priority = body.priority
        profile.enabled = body.enabled
    session.commit()
    return _profile_out(session, profile)


@router.post("/providers/{provider_id}/workflow-bindings")
def add_workflow_binding(
    provider_id: str, body: VideoGenerationWorkflowBindingIn, session: SessionDep
) -> dict[str, Any]:
    profile = _profile(session, provider_id)
    key = f"{body.workflowId}@{body.workflowVersion}"
    try:
        workflow_contract = registry.workflow_contract(
            body.workflowId, body.workflowVersion
        )
        if profile.provider not in workflow_contract.providers:
            raise RegistryError("PROVIDER_WORKFLOW_UNSUPPORTED")
    except RegistryError as error:
        raise HTTPException(422, str(error)) from None

    version_row: WorkflowVersion | None = None
    if body.graph is not None:
        try:
            binding = registry.bind_workflow(
                body.workflowId,
                body.workflowVersion,
                provider=profile.provider,
                graph=body.graph,
                validation=body.validation,
            )
        except RegistryError as error:
            raise HTTPException(422, str(error)) from None
        content_hash = digest({"graph": binding.graph, "validation": body.validation})
        stored_workflow_id = (
            RUNNINGHUB_WORKFLOW_ID
            if profile.provider == "runninghub"
            else body.workflowId
        )
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:id, 0))"),
            {"id": "vg-workflow:" + content_hash},
        )
        version_row = session.scalar(
            select(WorkflowVersion).where(
                WorkflowVersion.workflow_id == stored_workflow_id,
                WorkflowVersion.content_hash == content_hash,
            )
        )
        if version_row is None:
            version_row = WorkflowVersion(
                id=new_id(),
                workflow_id=stored_workflow_id,
                content_hash=content_hash,
                graph=binding.graph,
                validation=body.validation,
            )
            session.add(version_row)
            session.flush()
    elif body.workflowVersionId is not None:
        version_row = session.get(WorkflowVersion, body.workflowVersionId)
        if version_row is None:
            raise HTTPException(422, "WORKFLOW_VERSION_MISSING")
        expected_workflow_id = (
            RUNNINGHUB_WORKFLOW_ID
            if profile.provider == "runninghub"
            else body.workflowId
        )
        if version_row.workflow_id != expected_workflow_id:
            raise HTTPException(422, "WORKFLOW_VERSION_MISMATCH")
        try:
            registry.bind_workflow(
                body.workflowId,
                body.workflowVersion,
                provider=profile.provider,
                graph=version_row.graph,
                validation=version_row.validation,
            )
        except RegistryError:
            raise HTTPException(422, "WORKFLOW_VERSION_MISMATCH") from None
    else:
        raise HTTPException(422, "WORKFLOW_GRAPH_OR_VERSION_REQUIRED")

    profile.workflow_bindings = {
        **(profile.workflow_bindings or {}),
        key: version_row.id,
    }
    defaults = list(profile.default_workflows or [])
    if body.default and key not in defaults:
        defaults.insert(0, key)
    elif key in defaults:
        defaults.remove(key)
        defaults.insert(0, key)
    profile.default_workflows = defaults
    session.commit()
    return {
        **_profile_out(session, profile),
        "bindingKey": key,
        "workflowVersionId": version_row.id,
    }


@router.get("/workflows")
def list_workflows() -> dict[str, Any]:
    items = []
    for contract in registry.CONTRACTS.values():
        items.append(
            {
                "key": f"{contract.workflow_id}@{contract.version}",
                "workflowId": contract.workflow_id,
                "workflowVersion": contract.version,
                "providers": list(contract.providers),
                "outputNode": contract.output_node,
                "outputSpec": contract.output_spec,
                "benchmarkSeconds": (
                    float(contract.benchmark_seconds)
                    if contract.benchmark_seconds is not None
                    else None
                ),
            }
        )
    return {"items": items}


@router.get("/providers/{provider_id}/skus")
def list_provider_skus(
    provider_id: str,
    session: SessionDep,
    areaName: str = Query(..., min_length=1, max_length=100),
) -> dict[str, Any]:
    profile = _profile(session, provider_id)
    adapter = None
    try:
        adapter = get_provider_adapter(session, profile)
        skus = adapter.list_skus(areaName)
    except ProviderError as error:
        status_code = (
            503 if error.kind in {"CONFIGURATION", "READ_UNAVAILABLE"} else 502
        )
        raise HTTPException(status_code, str(error)) from None
    except (SigningError, DecryptionError, ValueError):
        raise HTTPException(503, "CREDENTIAL_UNAVAILABLE") from None
    finally:
        close = getattr(adapter, "close", None)
        if callable(close):
            close()
    return {
        "providerProfileId": profile.id,
        "provider": profile.provider,
        "areaName": areaName,
        "items": list(skus),
        "fetchedAt": datetime.now(UTC),
        "note": SKU_INVENTORY_NOTE,
    }


@router.post("/batches", status_code=201)
def create_batch(
    body: VideoGenerationBatchIn, request: Request, session: SessionDep
) -> dict[str, Any]:
    try:
        contract = registry.workflow_contract(body.workflowId, body.workflowVersion)
    except RegistryError as error:
        raise HTTPException(422, str(error)) from None
    if len(body.items) > max_batch_jobs():
        raise HTTPException(422, "BATCH_SIZE_EXCEEDED")
    request_hash = digest(body.model_dump(mode="json"))
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:id, 0))"),
        {"id": "vg-plan:" + body.requestId},
    )
    existing = session.get(GenerationBatch, body.requestId)
    if existing is not None:
        if existing.request_hash != request_hash:
            raise HTTPException(409, "REQUEST_ID_REUSED_WITH_DIFFERENT_PLAN")
        return _batch_out(session, existing, detail=True)

    try:
        store = get_store()
        frozen_sources: dict[str, dict[str, Any]] = {}

        def freeze_one(
            source: dict[str, Any], kind: Literal["image", "video"]
        ) -> dict[str, Any]:
            token = (
                source.get("assetId")
                or digest({"b": source["bucket"], "k": source["objectKey"]})[:24]
            )
            key = f"sources/video-generation/{body.requestId}/{kind}-{token}"
            if key not in frozen_sources:
                frozen_sources[key] = {**source, **store.freeze(source, key)}
            return frozen_sources[key]

        batch = GenerationBatch(
            id=body.requestId,
            mode=body.mode,
            status="PLANNED",
            request_hash=request_hash,
            created_by=_actor(request),
            config={
                "workflowId": contract.workflow_id,
                "workflowVersion": contract.version,
                "outputNode": contract.output_node,
                "outputSpec": contract.output_spec,
                "spec": contract.output_spec,
                "benchmarkSeconds": (
                    str(contract.benchmark_seconds)
                    if contract.benchmark_seconds is not None
                    else None
                ),
            },
        )
        session.add(batch)
        session.flush()
        seeds: set[int] = set()
        for index, item in enumerate(body.items):
            image = freeze_one(
                _resolve_media_source(session, item.productImage, "image"), "image"
            )
            video = freeze_one(
                _resolve_media_source(session, item.referenceVideo, "video"),
                "video",
            )
            seed = item.seed
            if seed is None:
                seed = secrets.randbelow(MAX_SEED + 1)
                while seed in seeds:
                    seed = secrets.randbelow(MAX_SEED + 1)
            seeds.add(seed)
            identity = digest(
                {
                    "index": index,
                    "image": image["objectKey"],
                    "video": video["objectKey"],
                    "seed": seed,
                }
            )
            inputs = {
                "image": image,
                "video": video,
                "productImage": image,
                "referenceVideo": video,
            }
            job_id = new_id()
            JobSnapshot(
                id=job_id,
                batch_id=batch.id,
                mode=body.mode,
                workflow_id=contract.workflow_id,
                workflow_version=contract.version,
                inputs=inputs,
                seed=seed,
                identity={"key": identity},
                config={},
            ).validate()
            session.add(
                GenerationJob(
                    id=job_id,
                    batch_id=batch.id,
                    identity=identity,
                    inputs=inputs,
                    seed=seed,
                    status="PLANNED",
                )
            )
        session.flush()
        session.commit()
    except PlanError as error:
        raise HTTPException(422, str(error)) from None
    except ContractError as error:
        raise HTTPException(422, str(error)) from None
    except (S3Error, MinioConfigError, MediaError, OSError):
        raise HTTPException(503, "SOURCE_SNAPSHOT_FAILED") from None
    return _batch_out(session, batch, detail=True)


@router.get("/batches")
def list_batches(
    session: SessionDep,
    limit: int = Query(30, ge=1, le=100),
    offset: int = Query(0, ge=0),
    status: str | None = Query(default=None, max_length=32),
) -> dict[str, Any]:
    filters = [GenerationBatch.status == status] if status else []
    total = session.scalar(
        select(func.count()).select_from(GenerationBatch).where(*filters)
    )
    rows = session.scalars(
        select(GenerationBatch)
        .where(*filters)
        .order_by(GenerationBatch.created_at.desc(), GenerationBatch.id)
        .limit(limit)
        .offset(offset)
    )
    return {
        "items": [_batch_out(session, row) for row in rows],
        "total": total or 0,
        "limit": limit,
        "offset": offset,
    }


@router.get("/batches/{batch_id}")
def get_batch(batch_id: str, session: SessionDep) -> dict[str, Any]:
    return _batch_out(session, _batch(session, batch_id), detail=True)


@router.post("/batches/{batch_id}/estimate")
def estimate_batch(
    batch_id: str, body: VideoGenerationEstimateIn, session: SessionDep
) -> dict[str, Any]:
    batch = _batch(session, batch_id)
    config = batch.config or {}
    workflow_id = str(config.get("workflowId") or "")
    workflow_version = int(config.get("workflowVersion") or 0)
    _profile(session, body.providerProfileId)
    job_count = (
        session.scalar(
            select(func.count())
            .select_from(GenerationJob)
            .where(GenerationJob.batch_id == batch.id)
        )
        or 0
    )
    try:
        contract = registry.workflow_contract(workflow_id, workflow_version)
        estimated = registry.estimate_duration(
            workflow_id,
            workflow_version,
            job_count=job_count,
            gpu_count=body.gpuCount,
        )
    except RegistryError as error:
        raise HTTPException(422, str(error)) from None
    benchmark = contract.benchmark_seconds or Decimal(0)
    completed_at = datetime.now(UTC) + timedelta(seconds=float(estimated))
    return {
        "batchId": batch.id,
        "providerProfileId": body.providerProfileId,
        "skuName": body.skuName,
        "workflowId": workflow_id,
        "workflowVersion": workflow_version,
        "jobCount": job_count,
        "gpuCount": body.gpuCount,
        "benchmarkSeconds": float(benchmark),
        "estimatedSeconds": float(estimated),
        "estimatedCompletedAt": completed_at.isoformat(),
        "assumptions": [
            "计算公式：ceil(jobCount / gpuCount) * benchmarkSeconds",
            "不含实例开机时间",
            "不含模型与素材下载时间",
            "不含云端排队时间",
            "不含人工复核时间",
        ],
    }


@router.post("/batches/{batch_id}/start")
def start_batch(
    batch_id: str, body: VideoGenerationStartIn, session: SessionDep
) -> dict[str, Any]:
    batch = _batch(session, batch_id, lock=True)
    if batch.status in {"CANCELLED", "TERMINATED", "TERMINATING"}:
        raise HTTPException(409, "BATCH_NOT_STARTABLE")
    if batch.status == "SUCCEEDED":
        raise HTTPException(409, "BATCH_ALREADY_COMPLETE")
    config = batch.config or {}
    if batch.status == "ACTIVE":
        if (
            config.get("providerProfileId") == body.providerProfileId
            and config.get("skuName") == body.skuName
            and config.get("gpuCount") == body.gpuCount
        ):
            return _batch_out(session, batch, detail=True)
        raise HTTPException(409, "BATCH_ALREADY_STARTED")
    if batch.status != "PLANNED":
        raise HTTPException(409, "BATCH_NOT_STARTABLE")
    if batch.mode == "live" and not body.confirmPaid:
        raise HTTPException(409, "EXPLICIT_PAID_CONFIRMATION_REQUIRED")
    profile = _profile(session, body.providerProfileId)
    if not profile.enabled:
        raise HTTPException(409, "PROVIDER_PROFILE_DISABLED")
    workflow_id = str(config.get("logicalWorkflowId") or config.get("workflowId") or "")
    workflow_version = int(config.get("workflowVersion") or 0)
    try:
        contract = registry.workflow_contract(workflow_id, workflow_version)
        if profile.provider not in contract.providers:
            raise RegistryError("PROVIDER_WORKFLOW_UNSUPPORTED")
        estimated = registry.estimate_duration(
            workflow_id,
            workflow_version,
            job_count=int(_job_count(session, batch.id)),
            gpu_count=body.gpuCount,
        )
        estimated_seconds: float | None = float(estimated)
    except RegistryError as error:
        if str(error) in {
            "PROVIDER_WORKFLOW_UNSUPPORTED",
            "WORKFLOW_VERSION_NOT_FOUND",
        }:
            raise HTTPException(422, str(error)) from None
        estimated_seconds = None

    binding_key = f"{workflow_id}@{workflow_version}"
    workflow_version_id = (profile.workflow_bindings or {}).get(binding_key)
    if not workflow_version_id:
        raise HTTPException(422, "WORKFLOW_BINDING_REQUIRED")
    version_row = session.get(WorkflowVersion, workflow_version_id)
    if version_row is None:
        raise HTTPException(422, "WORKFLOW_VERSION_MISSING")
    expected_workflow_id = (
        RUNNINGHUB_WORKFLOW_ID if profile.provider == "runninghub" else workflow_id
    )
    if version_row.workflow_id != expected_workflow_id:
        raise HTTPException(422, "WORKFLOW_VERSION_MISMATCH")

    if profile.provider == "aigate":
        request_hash = digest(
            {
                "providerProfileId": profile.id,
                "skuName": body.skuName,
                "gpuCount": body.gpuCount,
            }
        )
        for _ in range(body.gpuCount):
            session.add(
                ProviderResource(
                    id=new_id(),
                    batch_id=batch.id,
                    provider_profile_id=profile.id,
                    sku_name=body.skuName,
                    status="READY" if batch.mode == "dry-run" else "PLANNED",
                    provider_state={"simulated": True}
                    if batch.mode == "dry-run"
                    else {},
                    request_hash=request_hash,
                )
            )
    batch.config = {
        **config,
        "logicalWorkflowId": workflow_id,
        "workflowId": (
            version_row.workflow_id if profile.provider == "runninghub" else workflow_id
        ),
        "providerWorkflowId": version_row.workflow_id,
        "providerProfileId": profile.id,
        "provider": profile.provider,
        "providerKey": profile.provider,
        "credentialRef": profile.credential_ref,
        "instanceType": (profile.config or {}).get("instanceType", "plus"),
        "concurrency": min(profile.concurrency, 5)
        if profile.provider == "runninghub"
        else profile.concurrency,
        "skuName": body.skuName,
        "gpuCount": body.gpuCount,
        "confirmPaid": body.confirmPaid,
        "workflowVersionId": version_row.id,
        "estimatedSeconds": estimated_seconds,
        "startedAt": datetime.now(UTC).isoformat(),
    }
    batch.status = "ACTIVE"
    batch.error = None
    session.commit()
    return _batch_out(session, batch, detail=True)


def _job_count(session: Session, batch_id: str) -> int:
    return (
        session.scalar(
            select(func.count())
            .select_from(GenerationJob)
            .where(GenerationJob.batch_id == batch_id)
        )
        or 0
    )


@router.post("/batches/{batch_id}/cancel")
def cancel_batch(
    batch_id: str,
    session: SessionDep,
    body: VideoGenerationCancelIn | None = None,
) -> dict[str, Any]:
    batch = _batch(session, batch_id, lock=True)
    if batch.status in {"CANCELLED", "TERMINATED"}:
        return _batch_out(session, batch, detail=True)
    if batch.status == "SUCCEEDED":
        raise HTTPException(409, "BATCH_ALREADY_COMPLETE")
    has_resources = bool(
        session.scalar(
            select(func.count())
            .select_from(ProviderResource)
            .where(ProviderResource.batch_id == batch.id)
        )
    )
    if batch.status == "PLANNED" and not has_resources:
        session.execute(
            update(GenerationJob)
            .where(
                GenerationJob.batch_id == batch.id,
                GenerationJob.status.in_(UNSUBMITTED_JOB_STATES),
            )
            .values(status="CANCELLED")
        )
        batch.status = "CANCELLED"
        batch.error = None
    else:
        request_termination(session, batch)
    if body and body.reason:
        batch.config = {**(batch.config or {}), "cancelReason": body.reason}
    session.commit()
    return _batch_out(session, batch, detail=True)


@router.get("/jobs/{job_id}")
def get_job(job_id: str, session: SessionDep) -> dict[str, Any]:
    job = session.get(GenerationJob, job_id)
    if job is None:
        raise HTTPException(404, "JOB_NOT_FOUND")
    attempts = session.scalars(
        select(GenerationAttempt)
        .where(GenerationAttempt.job_id == job.id)
        .order_by(GenerationAttempt.number)
    )
    return {
        **_job_summary(job),
        "attempts": [
            {
                "id": row.id,
                "number": row.number,
                "taskId": row.task_id,
                "cloudStatus": row.cloud_status,
                "providerKey": row.provider_key,
                "providerProfileId": row.provider_profile_id,
                "resourceId": row.resource_id,
                "providerState": row.provider_state or {},
                "reserved": row.reserved,
                "usage": row.usage,
                "error": row.error,
                "cleanupStatus": row.cleanup_status,
                "createdAt": row.created_at,
            }
            for row in attempts
        ],
        "artifacts": _artifact_items(session, job),
    }


@router.get("/jobs/{job_id}/artifacts")
def get_job_artifacts(job_id: str, session: SessionDep) -> dict[str, Any]:
    job = session.get(GenerationJob, job_id)
    if job is None:
        raise HTTPException(404, "JOB_NOT_FOUND")
    return {"items": _artifact_items(session, job)}
