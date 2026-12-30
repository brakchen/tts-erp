"""Provider-neutral restart-safe worker built on ProviderAdapter contracts.

RunningHub keeps its original stages, quota rows, single paid create, durable
taskId handoff, AssetUpload cache and raw/final MinIO archival. Provider-profile
batches (``batch.config["providerProfileId"]`` or non-runninghub ``provider``)
allocate ``ProviderResource`` cards for the batch, run at most one active job
per card and release batch resources once the batch reaches a terminal state.
"""

from __future__ import annotations

import hashlib
import inspect
import logging
import mimetypes
import os
import re
import tempfile
import time
from collections.abc import Callable, Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy import update as sa_update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.runninghub import (
    AssetUpload,
    CloudQuota,
    GenerationArtifact,
    GenerationAttempt,
    GenerationBatch,
    GenerationJob,
    ProviderProfile,
    ProviderResource,
    WorkflowVersion,
    new_id,
)
from tts_erp_v2.outfit_video.qc_bridge import enqueue_generated_artifact
from tts_erp_v2.proxy.errors import DecryptionError, SigningError
from tts_erp_v2.proxy.token_service import load_runninghub_api_key
from tts_erp_v2.runninghub.client import (
    FATAL_CONFIGURATION_CODES,
    RemoteError,
    RunningHubClient,
    sanitize,
)
from tts_erp_v2.runninghub.media import MediaError, ObjectStore
from tts_erp_v2.runninghub.repository import (
    LEASE,
    STOPPING_BATCH_STATES,
    complete_batch,
    lock_state,
    owned,
    pause_failure,
    recover_and_claim,
    reserve,
    reserve_for_resource,
    resource_busy,
)
from tts_erp_v2.runninghub.workflow import WorkflowError, digest, prepare
from tts_erp_v2.video_generation.contracts import (
    AttemptSnapshot,
    JobSnapshot,
    OutputRef,
    ProviderAdapter,
    ProviderCommand,
    ProviderError,
    ProviderUpdate,
    ResourceSnapshot,
)
from tts_erp_v2.video_generation.providers.runninghub import RunningHubAdapter
from tts_erp_v2.video_generation.registry import PreparedWorkflow

log = logging.getLogger(__name__)

TERMINAL_BATCH_STATES = {"SUCCEEDED", "TERMINATED", "CANCELLED"}
CODE_RE = re.compile(r"[A-Z_]{1,80}")


class Worker:
    def __init__(
        self,
        sessions: Callable[[], Session],
        store: ObjectStore,
        client_factory: Callable[[str], RunningHubClient] | None = None,
        *,
        adapters: Mapping[str, ProviderAdapter] | None = None,
        adapter_factory: Callable[..., ProviderAdapter] | None = None,
        credential_loader: Callable[[Session, str], str] | None = None,
    ) -> None:
        self.sessions, self.store = sessions, store
        self.client_factory = client_factory or (
            lambda key: RunningHubClient(
                key, os.environ.get("RUNNINGHUB_BASE_URL", "https://www.runninghub.cn")
            )
        )
        self.adapters = dict(adapters or {})
        self.adapter_factory = adapter_factory
        self.credential_loader = credential_loader
        self._adapter_cache: dict[
            tuple[str, str | None, str | None], ProviderAdapter
        ] = {}

    def close(self) -> None:
        for adapter in self._adapter_cache.values():
            close = getattr(adapter, "close", None)
            if callable(close):
                close()
        self._adapter_cache.clear()

    @staticmethod
    def _is_resource_batch(config: dict[str, Any]) -> bool:
        return bool(config.get("providerProfileId")) and config.get("provider") not in {
            None,
            "runninghub",
        }

    def run_once(self) -> bool:
        # Recovery/tracking is considered before dispatch, including paused batches.
        with self.sessions() as session, session.begin():
            attempt_id = recover_and_claim(session)
        if not attempt_id:
            self._maintain_resources()
            with self.sessions() as session:
                ranked = (
                    select(
                        GenerationJob.id.label("job_id"),
                        func.row_number()
                        .over(
                            partition_by=GenerationJob.batch_id,
                            order_by=(
                                GenerationJob.created_at,
                                GenerationJob.inputs["clip"].as_integer(),
                                GenerationJob.id,
                            ),
                        )
                        .label("position"),
                    )
                    .join(GenerationBatch, GenerationBatch.id == GenerationJob.batch_id)
                    .where(
                        GenerationBatch.status == "ACTIVE",
                        GenerationJob.status == "PLANNED",
                    )
                    .subquery()
                )
                candidates = list(
                    session.scalars(
                        select(GenerationJob)
                        .join(ranked, ranked.c.job_id == GenerationJob.id)
                        .where(ranked.c.position == 1)
                        .order_by(GenerationJob.created_at)
                    )
                )
                checked_quotas: set[str] = set()
                batches_by_id: dict[str, GenerationBatch] = {}
                if candidates:
                    batches_by_id = {
                        row.id: row
                        for row in session.scalars(
                            select(GenerationBatch).where(
                                GenerationBatch.id.in_(
                                    {job.batch_id for job in candidates}
                                )
                            )
                        ).all()
                    }
                for job in sorted(candidates, key=lambda item: item.created_at):
                    batch = batches_by_id.get(job.batch_id)
                    if batch is None:
                        continue
                    config = batch.config or {}
                    if self._is_resource_batch(config):
                        attempt_id = self._claim_resource_job(session, job, batch)
                        session.commit()
                        if attempt_id:
                            break
                        continue
                    try:
                        key = (
                            load_runninghub_api_key(session, config["credentialRef"])
                            if batch.mode == "live"
                            else "dry-run"
                        )
                    except (SigningError, DecryptionError):
                        session.refresh(batch, with_for_update=True)
                        pause_failure(batch, "CREDENTIAL_UNAVAILABLE")
                        session.commit()
                        continue
                    quota_id = hashlib.sha256(key.encode()).hexdigest()
                    if quota_id in checked_quotas:
                        continue
                    checked_quotas.add(quota_id)
                    attempt_id = reserve(
                        session, job.id, quota_id, config["concurrency"]
                    )
                    session.commit()
                    if attempt_id:
                        break
        if not attempt_id:
            self._release_finished_resources()
            return False
        self.process(attempt_id)
        self._release_finished_resources()
        return True

    def _claim_resource_job(
        self, session: Session, job: GenerationJob, batch: GenerationBatch
    ) -> str | None:
        config = batch.config or {}
        profile_id = config.get("providerProfileId")
        if not profile_id:
            return None
        profile = session.get(ProviderProfile, profile_id)
        if profile is None or not profile.enabled:
            return None
        provider_key = profile.provider or config.get("provider") or "runninghub"
        quota_id = f"provider-profile:{profile.id}"
        quota_limit = int(config.get("concurrency") or profile.concurrency or 1)
        resources = list(
            session.scalars(
                select(ProviderResource)
                .where(
                    ProviderResource.batch_id == batch.id,
                    ProviderResource.provider_profile_id == profile.id,
                    ProviderResource.status == "READY",
                )
                .order_by(
                    ProviderResource.current_attempt_id.asc().nulls_first(),
                    ProviderResource.created_at,
                    ProviderResource.id,
                )
            )
        )
        for resource in resources:
            if resource_busy(session, resource.id):
                continue
            return reserve_for_resource(
                session,
                job.id,
                resource.id,
                quota_id,
                provider_key,
                profile.id,
                limit=quota_limit,
            )
        return None

    def _resolve_external_adapter(
        self,
        provider_key: str,
        config: dict[str, Any],
        profile: ProviderProfile | None,
        credential: str | None = None,
    ) -> ProviderAdapter:
        if provider_key in self.adapters:
            return self.adapters[provider_key]
        cache_key = (
            provider_key,
            profile.id if profile else None,
            str(
                config.get("credentialRef")
                or (profile.credential_ref if profile else "")
            ),
        )
        if self.adapter_factory is None and cache_key in self._adapter_cache:
            return self._adapter_cache[cache_key]
        if self.adapter_factory is not None:
            adapter = self.adapter_factory(provider_key, config, profile)
            self._adapter_cache[cache_key] = adapter
            return adapter
        if provider_key == "runninghub":
            return RunningHubAdapter(
                self.client_factory(credential) if credential else None
            )
        module = __import__(
            "tts_erp_v2.video_generation.providers." + provider_key,
            fromlist=["*"],
        )
        adapter_cls = getattr(
            module,
            "".join(part.capitalize() for part in provider_key.split("_")) + "Adapter",
            None,
        ) or getattr(module, "Adapter", None)
        if adapter_cls is None:
            raise ProviderError("PROVIDER_ADAPTER_UNAVAILABLE", kind="CONFIGURATION")
        kwargs: dict[str, Any] = {}
        try:
            params = inspect.signature(adapter_cls).parameters
        except (TypeError, ValueError):
            params = {}
        for name in ("key", "api_key", "credential"):
            if name in params and credential is not None:
                kwargs[name] = credential
                break
        if (
            "credential_ref" in params
            and profile is not None
            and profile.credential_ref
        ):
            kwargs["credential_ref"] = profile.credential_ref
        if "config" in params:
            merged = {**(profile.config if profile else {}), **config}
            kwargs["config"] = merged
        if not kwargs and credential is not None:
            adapter = adapter_cls(credential)
        else:
            adapter = adapter_cls(**kwargs)
        self._adapter_cache[cache_key] = adapter
        return adapter

    def _load_profile_credential(
        self,
        session: Session,
        provider_key: str,
        profile: ProviderProfile | None,
        config: dict[str, Any],
    ) -> str:
        reference = (
            profile.credential_ref
            if profile and profile.credential_ref
            else config.get("credentialRef")
        )
        if not isinstance(reference, str) or not reference:
            raise SigningError("PROVIDER_CREDENTIAL_REFERENCE_MISSING")
        if self.credential_loader is not None:
            return self.credential_loader(session, reference)
        if provider_key == "runninghub":
            return load_runninghub_api_key(session, reference)
        if provider_key == "aigate":
            from tts_erp_v2.proxy.token_service import load_aigate_api_key

            return load_aigate_api_key(session, reference)
        raise SigningError("PROVIDER_CREDENTIAL_LOADER_REQUIRED")

    def _external_adapter(
        self,
        provider_key: str,
        config: dict[str, Any],
        profile: ProviderProfile | None,
        mode: str,
        stage: str,
    ) -> ProviderAdapter:
        if provider_key in self.adapters:
            return self.adapters[provider_key]
        if mode != "live":
            return RunningHubAdapter(None)
        credential = None
        if mode == "live" and stage != "FINALIZING":
            with self.sessions() as session:
                credential = self._load_profile_credential(
                    session, provider_key, profile, config
                )
        return self._resolve_external_adapter(provider_key, config, profile, credential)

    def _maintain_resources(self) -> None:
        now = None
        with self.sessions() as session, session.begin():
            now = session.scalar(select(func.now()))
            batches = list(
                session.scalars(
                    select(GenerationBatch).where(GenerationBatch.status == "ACTIVE")
                )
            )
            pending: list[tuple[str, str, str, ResourceSnapshot]] = []
            for batch in batches:
                if batch.mode != "live":
                    continue
                config = batch.config or {}
                profile_id = config.get("providerProfileId")
                if not profile_id:
                    continue
                profile = session.get(ProviderProfile, profile_id)
                if (
                    profile is None
                    or not profile.enabled
                    or profile.provider == "runninghub"
                ):
                    continue
                provider_key = profile.provider or config.get("provider") or "aigate"
                raw_count = (
                    config.get("gpuCount")
                    or config.get("cardCount")
                    or profile.concurrency
                    or 1
                )
                try:
                    gpu_count = max(1, min(int(raw_count), 8))
                except (TypeError, ValueError):
                    gpu_count = 1
                existing = list(
                    session.scalars(
                        select(ProviderResource)
                        .where(
                            ProviderResource.batch_id == batch.id,
                            ProviderResource.provider_profile_id == profile.id,
                        )
                        .with_for_update()
                    )
                )
                sku_name = config.get("skuName") or config.get("sku")
                for _ in range(len(existing), gpu_count):
                    session.add(
                        ProviderResource(
                            batch_id=batch.id,
                            provider_profile_id=profile.id,
                            sku_name=sku_name,
                            status="PLANNED",
                            provider_state={},
                            receipt={},
                        )
                    )
                session.flush()
                candidates = session.scalars(
                    select(ProviderResource)
                    .where(
                        ProviderResource.batch_id == batch.id,
                        ProviderResource.status.in_(
                            ("PLANNED", "PROVISIONING", "UNKNOWN")
                        ),
                        ProviderResource.lease_until.is_(None)
                        | (ProviderResource.lease_until < now),
                    )
                    .order_by(ProviderResource.created_at, ProviderResource.id)
                )
                for row in candidates:
                    token = new_id()
                    row.lease_token = token
                    row.lease_until = now + timedelta(minutes=10)
                    pending.append(
                        (
                            row.id,
                            token,
                            provider_key,
                            profile.id,
                            self._resource_snapshot(row),
                        )
                    )
        for resource_id, token, provider_key, profile_id, snapshot in pending:
            self._provision_one(resource_id, token, provider_key, profile_id, snapshot)

    def _provision_one(
        self,
        resource_id: str,
        lease_token: str,
        provider_key: str,
        profile_id: str,
        snapshot: ResourceSnapshot,
    ) -> None:
        with self.sessions() as session:
            row = session.get(ProviderResource, resource_id)
            profile = session.get(ProviderProfile, profile_id)
            batch = session.get(GenerationBatch, row.batch_id) if row else None
            if row is None or profile is None or batch is None:
                return
            config = {**(profile.config or {}), **(batch.config or {})}
            mode = batch.mode
            try:
                credential = None
                if provider_key not in self.adapters and mode == "live":
                    credential = self._load_profile_credential(
                        session, provider_key, profile, batch.config or {}
                    )
                adapter = self._resolve_external_adapter(
                    provider_key, batch.config or {}, profile, credential
                )
            except (SigningError, DecryptionError, ProviderError) as error:
                self._save_resource_update(
                    resource_id,
                    None,
                    error=(
                        str(error)
                        if isinstance(error, ProviderError)
                        else "CREDENTIAL_UNAVAILABLE"
                    ),
                    rollback_status="PLANNED",
                    lease_token=lease_token,
                )
                return
        try:
            update = adapter.provision(snapshot, config)
        except ProviderError as error:
            next_status = (
                "UNKNOWN"
                if error.kind == "SUBMISSION_UNKNOWN"
                else "FAILED"
                if error.kind in {"DEFINITE_REJECTION", "CONFIGURATION"}
                else "PLANNED"
            )
            self._save_resource_update(
                resource_id,
                None,
                error=str(error),
                rollback_status=next_status,
                lease_token=lease_token,
            )
            return
        except Exception:  # noqa: BLE001 -- preserve uncertain paid instance creation
            self._save_resource_update(
                resource_id,
                None,
                error="PROVIDER_PROVISION_UNKNOWN",
                rollback_status="UNKNOWN",
                lease_token=lease_token,
            )
            return
        self._save_resource_update(
            resource_id,
            update,
            default_status="READY",
            lease_token=lease_token,
        )

    def _release_finished_resources(self) -> None:
        with self.sessions() as session:
            ids = list(
                session.scalars(
                    select(ProviderResource.id)
                    .join(
                        GenerationBatch,
                        GenerationBatch.id == ProviderResource.batch_id,
                    )
                    .where(
                        GenerationBatch.status.in_(TERMINAL_BATCH_STATES),
                        ProviderResource.status != "RELEASED",
                    )
                    .order_by(ProviderResource.created_at)
                    .limit(20)
                )
            )
        for resource_id in ids:
            self._release_one(resource_id)

    def _release_one(self, resource_id: str) -> None:
        with self.sessions() as session:
            row = session.get(ProviderResource, resource_id)
            if row is None or row.status == "RELEASED":
                return
            now = session.scalar(select(func.now()))
            if row.lease_until is not None and row.lease_until > now:
                return
            if resource_busy(session, row.id):
                return
            profile = session.get(ProviderProfile, row.provider_profile_id)
            batch = session.get(GenerationBatch, row.batch_id)
            if batch is None:
                return
            provider_key = (
                (profile.provider if profile else None)
                or (batch.config or {}).get("provider")
                or "runninghub"
            )
            snapshot = self._resource_snapshot(row)
            try:
                adapter = self._external_adapter(
                    provider_key, batch.config or {}, profile, batch.mode, "DOWNLOADING"
                )
            except (ProviderError, SigningError, DecryptionError, ValueError):
                return
        try:
            update = adapter.release(snapshot)
        except ProviderError as error:
            self._save_resource_update(
                resource_id, None, error=str(error), release_error=True
            )
            return
        except Exception:  # noqa: BLE001 -- release remains uncertain and retryable
            self._save_resource_update(
                resource_id, None, error="RESOURCE_RELEASE_UNKNOWN", release_error=True
            )
            return
        self._save_resource_update(
            resource_id, update, default_status="RELEASED", mark_released=True
        )

    @staticmethod
    def _resource_snapshot(row: ProviderResource) -> ResourceSnapshot:
        return ResourceSnapshot(
            id=row.id,
            batch_id=row.batch_id,
            provider_profile_id=row.provider_profile_id,
            remote_id=row.remote_id,
            sku_name=row.sku_name,
            status=row.status,
            provider_state=dict(row.provider_state or {}),
        )

    def _save_resource_update(
        self,
        resource_id: str,
        update: Any,
        *,
        default_status: str | None = None,
        error: str | None = None,
        rollback_status: str | None = None,
        release_error: bool = False,
        mark_released: bool = False,
        lease_token: str | None = None,
    ) -> None:
        with self.sessions() as session, session.begin():
            row = session.get(ProviderResource, resource_id)
            if row is None:
                return
            if lease_token is not None and row.lease_token != lease_token:
                return
            if lease_token is not None:
                row.lease_token = None
                row.lease_until = None
            if update is not None:
                if update.remote_id is not None:
                    row.remote_id = update.remote_id
                row.status = update.status or default_status or row.status
                row.provider_state = {
                    **(row.provider_state or {}),
                    **(update.provider_state or {}),
                }
                if update.receipt:
                    row.receipt = {**(row.receipt or {}), **update.receipt}
                row.error = update.error
            if error is not None:
                row.error = error
                if release_error:
                    row.receipt = {**(row.receipt or {}), "releaseError": error}
            if rollback_status is not None:
                row.status = rollback_status
            if rollback_status == "FAILED":
                batch = session.get(GenerationBatch, row.batch_id)
                if batch is not None:
                    pause_failure(batch, error or "RESOURCE_PROVISION_FAILED")
            if mark_released and row.status == "RELEASED":
                row.current_attempt_id = None
                session.execute(
                    sa_update(GenerationAttempt)
                    .where(GenerationAttempt.resource_id == row.id)
                    .values(cleanup_status="RELEASED", cleanup_error=None)
                )
            elif release_error and error is not None:
                session.execute(
                    sa_update(GenerationAttempt)
                    .where(GenerationAttempt.resource_id == row.id)
                    .values(cleanup_status="RELEASE_FAILED", cleanup_error=error)
                )

    @staticmethod
    def _job_snapshot(
        job: GenerationJob, batch: GenerationBatch, config: dict[str, Any]
    ) -> JobSnapshot:
        raw_version = config.get("workflowVersion")
        version = raw_version if type(raw_version) is int and raw_version > 0 else 1
        workflow_id = str(
            config.get("logicalWorkflowId") or config.get("workflowId") or "outfit-h3"
        )
        snapshot = JobSnapshot(
            id=job.id,
            batch_id=batch.id,
            mode=batch.mode,
            workflow_id=workflow_id,
            workflow_version=version,
            inputs=job.inputs or {},
            seed=job.seed,
            identity={"identity": job.identity},
            config=config,
        )
        return snapshot

    @staticmethod
    def _attempt_snapshot(attempt: GenerationAttempt) -> AttemptSnapshot:
        return AttemptSnapshot(
            id=attempt.id,
            number=attempt.number,
            task_id=attempt.task_id,
            resource_id=attempt.resource_id,
            provider_state=dict(attempt.provider_state or {}),
        )

    def process(self, attempt_id: str) -> None:
        with self.sessions() as session:
            attempt = session.get(GenerationAttempt, attempt_id)
            if attempt is None:
                return
            job = session.get(GenerationJob, attempt.job_id)
            if job is None:
                return
            batch = session.get(GenerationBatch, job.batch_id)
            token = attempt.lease_token
            stage = job.status
            mode = batch.mode
            config = batch.config or {}
            inputs = job.inputs or {}
            seed = job.seed
            provider_key = attempt.provider_key or "runninghub"
            provider_profile_id = attempt.provider_profile_id
            resource_id = attempt.resource_id
            quota_id = attempt.quota_id
            attempt_number = attempt.number
            attempt_state = dict(attempt.provider_state or {})
            task_id = attempt.task_id
            version_id = config.get("workflowVersionId")
            graph: dict[str, Any] = {}
            validation: dict[str, Any] = {}
            if version_id:
                version = session.get(WorkflowVersion, version_id)
                if version is not None:
                    graph, validation = version.graph or {}, version.validation or {}
            profile = (
                session.get(ProviderProfile, provider_profile_id)
                if provider_profile_id
                else None
            )
            if not graph and profile:
                key = f"{config.get('logicalWorkflowId') or config.get('workflowId')}@{config.get('workflowVersion', 1)}"
                binding_value = (profile.workflow_bindings or {}).get(key)
                if isinstance(binding_value, str):
                    version = session.get(WorkflowVersion, binding_value)
                    if version is not None:
                        graph, validation = (
                            version.graph or {},
                            version.validation or {},
                        )
                elif isinstance(binding_value, dict):
                    graph = binding_value.get("graph") or {}
                    validation = binding_value.get("validation") or {}
            resource_row = (
                session.get(ProviderResource, resource_id) if resource_id else None
            )
            resource_snap = (
                self._resource_snapshot(resource_row) if resource_row else None
            )
            job_snap = self._job_snapshot(job, batch, config)
            external_workflow = (
                None
                if provider_key == "runninghub"
                else {
                    "graph": graph or {},
                    "seedNodes": validation.get("seedNodes")
                    or config.get("seedNodes")
                    or [],
                    "outputNode": str(config.get("outputNode") or "150"),
                }
            )
            stopping = batch.status in STOPPING_BATCH_STATES

        client = None
        adapter: ProviderAdapter | None = None
        try:
            if stage == "PREPARING" and stopping:
                with self.sessions() as session, session.begin():
                    state = owned(session, attempt_id, token)
                    if state:
                        self._finish_termination(session, *state)
                return
            if provider_key == "runninghub" and provider_key not in self.adapters:
                if mode == "live" and stage != "FINALIZING":
                    with self.sessions() as session:
                        key = load_runninghub_api_key(session, config["credentialRef"])
                    if (
                        resource_id is None
                        and hashlib.sha256(key.encode()).hexdigest() != quota_id
                    ):
                        raise RemoteError("CREDENTIAL_REFERENCE_CHANGED")
                    client = self.client_factory(key)
                adapter = RunningHubAdapter(client)
            elif provider_key in self.adapters:
                adapter = self.adapters[provider_key]
            else:
                adapter = self._external_adapter(
                    provider_key, config, profile, mode, stage
                )
            attempt_snap = AttemptSnapshot(
                id=attempt_id,
                number=attempt_number,
                task_id=task_id,
                resource_id=resource_id,
                provider_state=attempt_state,
            )
            if stage == "PREPARING":
                self._prepare(
                    attempt_id,
                    token,
                    client,
                    config,
                    inputs,
                    seed,
                    graph,
                    adapter=adapter,
                    validation=validation,
                    resource=resource_snap,
                    job_snapshot=job_snap,
                    attempt_snapshot=attempt_snap,
                    provider_key=provider_key,
                )
            elif stage in {"QUEUED", "RUNNING"}:
                self._poll(
                    attempt_id,
                    token,
                    client,
                    adapter=adapter,
                    provider_key=provider_key,
                    workflow=external_workflow,
                )
            elif stage == "DOWNLOADING":
                self._download(
                    attempt_id,
                    token,
                    client,
                    adapter=adapter,
                    provider_key=provider_key,
                    workflow=external_workflow,
                    mode=mode,
                )
            elif stage == "FINALIZING":
                self._archive_result(attempt_id, token)
        except Exception as error:  # noqa: BLE001 -- boundary retains uncertain paid writes and emits only fixed diagnostics
            # Any unclassified exception is a local failure, never evidence that create failed.
            with self.sessions() as session, session.begin():
                state = owned(session, attempt_id, token)
                if state:
                    attempt, job, batch = state
                    if job.status == "SUBMITTING":
                        job.status, job.error = (
                            "SUBMISSION_UNKNOWN",
                            "CREATE_OUTCOME_REQUIRES_RECONCILIATION",
                        )
                    elif (
                        job.status == "PREPARING"
                        and batch.status in STOPPING_BATCH_STATES
                    ):
                        self._finish_termination(session, attempt, job, batch)
                        return
                    elif stage in {"QUEUED", "RUNNING"}:
                        if (
                            isinstance(error, (SigningError, DecryptionError))
                            or str(error) == "CREDENTIAL_REFERENCE_CHANGED"
                        ):
                            job.status, job.error = (
                                "TRACKING_INTERRUPTED",
                                "RESTORE_ORIGINAL_CREDENTIAL_REFERENCE",
                            )
                        else:
                            self._query_failure(session, attempt, job)
                    elif attempt.task_id and stage == "PREPARING":
                        job.status, job.error = (
                            "TRACKING_INTERRUPTED",
                            "RESUME_KNOWN_TASK_ID",
                        )
                    else:
                        job.status = {
                            "PREPARING": "PREPARATION_FAILED",
                            "DOWNLOADING": "DOWNLOAD_FAILED",
                            "FINALIZING": "FINALIZE_FAILED",
                        }.get(stage, "TRACKING_INTERRUPTED")
                        code = (
                            str(error).split(":", 1)[0]
                            if isinstance(
                                error,
                                (
                                    RemoteError,
                                    MediaError,
                                    WorkflowError,
                                    ProviderError,
                                ),
                            )
                            else "LOCAL_STAGE_FAILED"
                        )
                        job.error = (
                            code if CODE_RE.fullmatch(code) else "LOCAL_STAGE_FAILED"
                        )
                        receipt = (
                            error.receipt
                            if isinstance(error, (RemoteError, ProviderError))
                            else {}
                        )
                        if receipt:
                            attempt.receipt = {
                                **(attempt.receipt or {}),
                                "stageError": receipt,
                            }
                            if (
                                type(receipt.get("code")) is int
                                and receipt["code"] in FATAL_CONFIGURATION_CODES
                            ):
                                quota = session.get(CloudQuota, attempt.quota_id)
                                if quota is not None:
                                    quota.paused_reason = (
                                        "UPSTREAM_CONFIGURATION_REJECTED"
                                    )
                        if stage == "PREPARING":
                            attempt.reserved = False
                    attempt.error, attempt.lease_until = (
                        job.error or attempt.error,
                        None,
                    )
                    pause_failure(batch, job.error or job.status)
                    if batch.status == "TERMINATING":
                        complete_batch(session, batch)
            log.warning(
                "Generation stage interrupted: attempt=%s stage=%s", attempt_id, stage
            )
        finally:
            if client:
                client.close()

    def _uploaded(
        self,
        attempt_id: str,
        name: str,
        source: dict,
        path: Path,
        client: RunningHubClient | None,
    ) -> str:
        content_hash = self.store.fetch(source, path)
        with self.sessions() as session, session.begin():
            attempt = session.get(GenerationAttempt, attempt_id)
            attempt.asset_hashes = {
                **(attempt.asset_hashes or {}),
                name: content_hash,
            }
            now = session.scalar(select(func.now()))
            cached = session.scalar(
                select(AssetUpload).where(
                    AssetUpload.quota_id == attempt.quota_id,
                    AssetUpload.sha256 == content_hash,
                )
            )
            if (
                cached
                and attempt.number == 1
                and cached.uploaded_at > now - timedelta(hours=20)
            ):
                return cached.file_name
            quota_id = attempt.quota_id
        file_name = client.upload(path) if client else "dry-run/" + content_hash
        with self.sessions() as session, session.begin():
            statement = insert(AssetUpload).values(
                id=new_id(),
                quota_id=quota_id,
                sha256=content_hash,
                file_name=file_name,
                uploaded_at=func.now(),
            )
            session.execute(
                statement.on_conflict_do_update(
                    index_elements=["quota_id", "sha256"],
                    set_={"file_name": file_name, "uploaded_at": func.now()},
                )
            )
        return file_name

    def _prepare_external_workflow(
        self,
        job_snapshot: JobSnapshot,
        inputs: dict[str, Any],
        graph: dict[str, Any],
        validation: dict[str, Any],
        config: dict[str, Any],
        provider_key: str,
    ) -> dict[str, Any]:
        job_snapshot.validate()
        output_node = str(config.get("outputNode") or "150")
        seed_nodes = validation.get("seedNodes") or config.get("seedNodes") or []
        return {
            "graph": graph or {},
            "seedNodes": seed_nodes,
            "outputNode": output_node,
        }

    def _prepare(
        self,
        attempt_id: str,
        token: str,
        client: RunningHubClient | None,
        config: dict,
        inputs: dict,
        seed: int,
        graph: dict,
        *,
        adapter: ProviderAdapter | None = None,
        validation: dict[str, Any] | None = None,
        resource: ResourceSnapshot | None = None,
        job_snapshot: JobSnapshot | None = None,
        attempt_snapshot: AttemptSnapshot | None = None,
        provider_key: str = "runninghub",
    ) -> None:
        if job_snapshot is None:
            job_snapshot = JobSnapshot(
                id=attempt_id,
                batch_id=resource.batch_id if resource else "",
                mode="live" if client else "dry-run",
                workflow_id=str(config.get("workflowId") or ""),
                workflow_version=int(config.get("workflowVersion") or 1),
                inputs=inputs,
                seed=seed,
                identity={},
                config=config,
            )
        if provider_key == "runninghub":
            with tempfile.TemporaryDirectory(
                prefix="rh-prepare-", dir=os.environ.get("RUNNINGHUB_SPOOL_DIR")
            ) as directory:
                root = Path(directory)
                image_ext = (
                    mimetypes.guess_extension(inputs["image"]["contentType"]) or ".png"
                )
                video_ext = (
                    mimetypes.guess_extension(inputs["video"]["contentType"]) or ".mp4"
                )
                image = self._uploaded(
                    attempt_id,
                    "image",
                    inputs["image"],
                    root / ("image" + image_ext),
                    client,
                )
                video = self._uploaded(
                    attempt_id,
                    "video",
                    inputs["video"],
                    root / ("reference" + video_ext),
                    client,
                )
            wf_graph, nodes = prepare(
                graph, image, video, seed, config.get("instructions", {})
            )
            workflow: Any = PreparedWorkflow(
                graph=wf_graph,
                node_info_list=nodes,
                output_node=str(config.get("outputNode") or "150"),
                output_spec=config.get("spec") or {},
            )
        else:
            workflow = self._prepare_external_workflow(
                job_snapshot
                or JobSnapshot(
                    id=attempt_id,
                    batch_id=resource.batch_id if resource else "",
                    mode=config.get("mode", "live"),
                    workflow_id=str(config.get("workflowId") or ""),
                    workflow_version=int(config.get("workflowVersion") or 1),
                    inputs=inputs,
                    seed=seed,
                    identity={},
                    config=config,
                ),
                inputs,
                graph,
                validation or {},
                config,
                provider_key,
            )
        if adapter is None:
            adapter = RunningHubAdapter(client)
        body_builder = getattr(adapter, "build_create_body", None)
        if callable(body_builder):
            request_hash = digest(body_builder(workflow, job_snapshot))
        else:
            request_hash = digest(
                {
                    "workflow": workflow,
                    "seed": seed,
                    "resourceId": resource.id if resource else None,
                }
            )
        with self.sessions() as session, session.begin():
            state = owned(session, attempt_id, token)
            if not state:
                return
            attempt, job, batch = state
            # Stop requests win until the create intent is durable.
            if batch.status in STOPPING_BATCH_STATES:
                self._finish_termination(session, attempt, job, batch)
                return
            if (
                batch.status != "ACTIVE"
                or session.get(CloudQuota, attempt.quota_id).paused_reason
            ):
                job.status, attempt.reserved, attempt.lease_until = (
                    "PLANNED",
                    False,
                    None,
                )
                return
            attempt.request_hash, job.status = request_hash, "SUBMITTING"
        if attempt_snapshot is None:
            attempt_snapshot = AttemptSnapshot(
                id=attempt_id, number=1, task_id=None, provider_state={}
            )
        command = ProviderCommand(
            action="submit",
            job=job_snapshot,
            attempt=attempt_snapshot,
            workflow=workflow,
            resource=resource,
        )
        try:
            update = adapter.advance(command)
        except ProviderError as error:
            self._handle_submit_error(attempt_id, error)
            return
        poll_seconds = (
            10
            if provider_key == "runninghub"
            else int(config.get("pollIntervalSeconds", 10))
        )
        self._record_submit_result(
            attempt_id,
            update,
            provider_key=provider_key,
            is_live=job_snapshot.mode == "live",
            poll_seconds=poll_seconds,
        )

    @staticmethod
    def _merge_attempt_receipt(attempt: GenerationAttempt, extra: dict) -> None:
        attempt.receipt = {**(attempt.receipt or {}), **(extra or {})}

    def _handle_submit_error(self, attempt_id: str, error: ProviderError) -> None:
        if error.kind not in {"DEFINITE_REJECTION", "SUBMISSION_UNKNOWN"}:
            raise error
        with self.sessions() as session, session.begin():
            state = lock_state(session, attempt_id)
            if state is None:
                return
            attempt, job, batch = state
            self._merge_attempt_receipt(attempt, error.receipt)
            code = error.receipt.get("code")
            if error.kind == "DEFINITE_REJECTION":
                if (
                    job.current_attempt_id != attempt_id
                    or attempt.resolution is not None
                ):
                    return
                attempt.lease_until = None
                job.status, job.error, attempt.reserved = (
                    "FAILED",
                    "CREATE_REJECTED",
                    False,
                )
                attempt.cloud_status = "REJECTED"
                pause_failure(batch, job.error)
                if batch.status == "TERMINATING":
                    complete_batch(session, batch)
            else:
                if job.current_attempt_id == attempt_id and job.status == "SUBMITTING":
                    attempt.lease_until = None
                    reason = str(error)
                    job.status = "SUBMISSION_UNKNOWN"
                    job.error = (
                        reason
                        if CODE_RE.fullmatch(reason)
                        else "CREATE_OUTCOME_REQUIRES_RECONCILIATION"
                    )
                    pause_failure(batch, job.error)
            if type(code) is int and code in FATAL_CONFIGURATION_CODES:
                quota = session.get(CloudQuota, attempt.quota_id)
                if quota is not None:
                    quota.paused_reason = "UPSTREAM_CONFIGURATION_REJECTED"

    def _record_submit_result(
        self,
        attempt_id: str,
        update: ProviderUpdate,
        *,
        provider_key: str,
        is_live: bool,
        poll_seconds: int = 10,
    ) -> None:
        task_id = update.remote_id
        valid_id = (isinstance(task_id, str) and bool(task_id)) or (
            isinstance(task_id, int) and not isinstance(task_id, bool)
        )
        with self.sessions() as session, session.begin():
            state = lock_state(session, attempt_id)
            if state is None:
                return
            attempt, job, batch = state
            attempt.provider_state = {
                **(attempt.provider_state or {}),
                **(update.provider_state or {}),
            }
            # Saving taskId is deliberately independent of a possibly expired worker lease.
            if valid_id and attempt.task_id is None:
                attempt.task_id = str(task_id)
                attempt.reserved = True
                attempt.cloud_status = "ACCEPTED"
                if batch.status == "TERMINATED":
                    batch.status = "TERMINATING"
                if job.current_attempt_id == attempt_id:
                    job.status = (
                        "RUNNING"
                        if provider_key != "runninghub" and update.status == "RUNNING"
                        else "QUEUED"
                    )
                    attempt.lease_until = None
                    attempt.next_poll_at = session.scalar(
                        select(func.now())
                    ) + timedelta(
                        seconds=poll_seconds
                        if (is_live or provider_key != "runninghub")
                        and batch.status != "TERMINATING"
                        else 0
                    )
                else:
                    attempt.error = "LATE_ACCEPTANCE_REQUIRES_RECONCILIATION"
                    pause_failure(batch, attempt.error)
                    return
        # The accepted taskId is durable before parsing diagnostics.
        with self.sessions() as session, session.begin():
            state = lock_state(session, attempt_id)
            if state is None:
                return
            attempt, job, batch = state
            self._merge_attempt_receipt(attempt, update.receipt)
            code = (
                update.receipt.get("code")
                if isinstance(update.receipt, dict)
                and type(update.receipt.get("code")) is int
                else None
            )
            if attempt.task_id:
                if attempt.last_polled_at is None and "cancel" not in attempt.receipt:
                    cloud_status = (
                        update.provider_state.get("taskStatus")
                        or update.provider_state.get("cloudStatus")
                        or (update.status if update.status != "ACCEPTED" else None)
                        or "QUEUED"
                    )
                    attempt.cloud_status = str(cloud_status)
                if update.error:
                    attempt.error = update.error
                    pause_failure(batch, attempt.error)
            elif job.current_attempt_id != attempt_id or attempt.resolution is not None:
                return
            else:
                attempt.lease_until = None
                job.status, job.error = (
                    "SUBMISSION_UNKNOWN",
                    "CREATE_RESPONSE_MISSING_TASK_ID",
                )
                pause_failure(batch, job.error)
            if code in FATAL_CONFIGURATION_CODES:
                quota = session.get(CloudQuota, attempt.quota_id)
                if quota is not None:
                    quota.paused_reason = "UPSTREAM_CONFIGURATION_REJECTED"

    def _query_failure(
        self,
        session: Session,
        attempt: GenerationAttempt,
        job: GenerationJob,
        reason: str = "QUERY_INTERRUPTED",
    ) -> None:
        attempt.poll_failures += 1
        attempt.next_poll_at = session.scalar(select(func.now())) + timedelta(
            seconds=min(300, 10 * 2 ** min(attempt.poll_failures, 5))
        )
        attempt.lease_until = None
        attempt.error = reason
        if attempt.poll_failures >= 12:
            job.status, job.error = "TRACKING_INTERRUPTED", "RESUME_KNOWN_TASK_ID"

    @staticmethod
    def _finish_termination(
        session: Session,
        attempt: GenerationAttempt,
        job: GenerationJob,
        batch: GenerationBatch,
    ) -> None:
        job.status, job.error = "TERMINATED", None
        attempt.reserved = False
        attempt.error = attempt.lease_until = attempt.next_poll_at = None
        complete_batch(session, batch)

    def _poll_context(
        self, session: Session, attempt_id: str
    ) -> tuple[Any, Any, JobSnapshot, AttemptSnapshot, ResourceSnapshot | None] | None:
        attempt = session.get(GenerationAttempt, attempt_id)
        if attempt is None:
            return None
        job = session.get(GenerationJob, attempt.job_id)
        batch = session.get(GenerationBatch, job.batch_id)
        resource_row = (
            session.get(ProviderResource, attempt.resource_id)
            if attempt.resource_id
            else None
        )
        return (
            attempt,
            batch,
            self._job_snapshot(job, batch, batch.config or {}),
            self._attempt_snapshot(attempt),
            self._resource_snapshot(resource_row) if resource_row else None,
        )

    def _cancel(
        self,
        attempt_id: str,
        token: str,
        client: RunningHubClient | None,
        task_id: str,
        result: ProviderUpdate | None,
        *,
        adapter: ProviderAdapter | None = None,
        workflow: Any = None,
    ) -> None:
        adapter = adapter or RunningHubAdapter(client)
        with self.sessions() as session:
            ctx = self._poll_context(session, attempt_id)
        if ctx is None:
            return
        _, _, job_snap, attempt_snap, resource_snap = ctx
        failure = None
        try:
            cancel_update = adapter.advance(
                ProviderCommand(
                    action="cancel",
                    job=job_snap,
                    attempt=attempt_snap,
                    workflow=workflow,
                    resource=resource_snap,
                )
            )
            receipt = cancel_update.receipt or {}
        except ProviderError as error:
            failure = str(error)
            receipt = {**(error.receipt or {}), "error": failure}
        secrets = (client.key,) if client and isinstance(client.key, str) else ()
        with self.sessions() as session, session.begin():
            state = owned(session, attempt_id, token)
            if not state:
                return
            attempt, job, batch = state
            if result is not None:
                attempt.cloud_status = (
                    result.provider_state.get("cloudStatus")
                    or result.status
                    or attempt.cloud_status
                )
                self._record_query_update(attempt, result, secrets)
                attempt.last_polled_at = session.scalar(select(func.now()))
            attempt.receipt = {**(attempt.receipt or {}), "cancel": receipt}
            if failure:
                self._query_failure(session, attempt, job, "CANCELLATION_UNCONFIRMED")
                return
            self._finish_termination(session, attempt, job, batch)

    def _poll(
        self,
        attempt_id: str,
        token: str,
        client: RunningHubClient | None,
        *,
        adapter: ProviderAdapter | None = None,
        provider_key: str = "runninghub",
        workflow: Any = None,
    ) -> None:
        adapter = adapter or RunningHubAdapter(client)
        with self.sessions() as session:
            ctx = self._poll_context(session, attempt_id)
            if ctx is None:
                return
            attempt, batch, job_snap, attempt_snap, resource_snap = ctx
            task_id = attempt.task_id
            is_live = batch.mode == "live"
            stopping = batch.status == "TERMINATING"
            poll_seconds = (
                int((batch.config or {}).get("pollIntervalSeconds", 10))
                if provider_key != "runninghub"
                else (10 if is_live else 0)
            )
            if not is_live and provider_key != "runninghub":
                poll_seconds = int((batch.config or {}).get("pollIntervalSeconds", 0))
        if stopping and client is None and provider_key == "runninghub":
            self._cancel(
                attempt_id,
                token,
                None,
                task_id,
                None,
                adapter=adapter,
                workflow=workflow,
            )
            return
        try:
            update: ProviderUpdate | None = adapter.advance(
                ProviderCommand(
                    action="refresh",
                    job=job_snap,
                    attempt=attempt_snap,
                    workflow=workflow,
                    resource=resource_snap,
                )
            )
        except ProviderError as error:
            if error.kind == "REMOTE_FAILED":
                with self.sessions() as session, session.begin():
                    state = owned(session, attempt_id, token)
                    if state:
                        att, job, bat = state
                        att.reserved, job.status = False, "FAILED"
                        job.error = (
                            str(error)
                            if CODE_RE.fullmatch(str(error))
                            else "CLOUD_TASK_FAILED"
                        )
                        pause_failure(bat, job.error)
                        if bat.status == "TERMINATING":
                            complete_batch(session, bat)
                return
            if not stopping:
                raise RemoteError(str(error), receipt=error.receipt) from None
            update = None
        if stopping and (
            update is None or update.status not in {"SUCCEEDED", "FAILED"}
        ):
            self._cancel(
                attempt_id,
                token,
                client,
                task_id,
                update,
                adapter=adapter,
                workflow=workflow,
            )
            return
        if update is None:
            return
        secrets = (client.key,) if client and isinstance(client.key, str) else ()
        with self.sessions() as session, session.begin():
            state = owned(session, attempt_id, token)
            if not state:
                return
            attempt, job, batch = state
            if attempt.task_id is None and update.remote_id:
                attempt.task_id = str(update.remote_id)
            attempt.cloud_status = (
                update.provider_state.get("cloudStatus")
                or update.status
                or attempt.cloud_status
            )
            self._record_query_update(attempt, update, secrets)
            attempt.provider_state = {
                **(attempt.provider_state or {}),
                **(update.provider_state or {}),
            }
            attempt.last_polled_at = session.scalar(select(func.now()))
            attempt.poll_failures, attempt.error, attempt.lease_until = 0, None, None
            attempt.next_poll_at = attempt.last_polled_at + timedelta(
                seconds=poll_seconds
            )
            if update.status == "SUCCEEDED":
                job.status, attempt.reserved, attempt.next_poll_at = (
                    "DOWNLOADING",
                    False,
                    None,
                )
            elif update.status == "FAILED":
                job.status, job.error, attempt.reserved = (
                    "FAILED",
                    update.error or "CLOUD_TASK_FAILED",
                    False,
                )
                pause_failure(batch, job.error)
                if batch.status == "TERMINATING":
                    complete_batch(session, batch)
            elif update.status in {"QUEUED", "RUNNING"}:
                job.status = update.status
                if (attempt.last_polled_at - attempt.created_at).total_seconds() > 3600:
                    job.status, job.error = (
                        "TRACKING_INTERRUPTED",
                        "TRACKING_WAIT_LIMIT",
                    )
            else:
                attempt.error = "UNKNOWN_CLOUD_STATUS"
                pause_failure(batch, attempt.error)

    def _record_query_update(
        self,
        attempt: GenerationAttempt,
        update: ProviderUpdate,
        secrets: tuple[str, ...],
    ) -> None:
        query_receipt = sanitize(update.receipt or {}, secrets)
        attempt.receipt = {**(attempt.receipt or {}), "query": query_receipt}
        if update.usage:
            attempt.usage = {
                **(attempt.usage or {}),
                **sanitize(update.usage, secrets),
            }
        if isinstance(query_receipt.get("taskUsageList"), list):
            attempt.receipt = {
                **attempt.receipt,
                "taskUsageList": query_receipt["taskUsageList"],
            }

    def _artifact(
        self, session: Session, attempt_id: str, kind: str, stored: dict, spec: dict
    ) -> None:
        statement = insert(GenerationArtifact).values(
            id=new_id(),
            attempt_id=attempt_id,
            kind=kind,
            bucket=stored["bucket"],
            object_key=stored["objectKey"],
            sha256=stored["sha256"],
            spec=spec,
        )
        session.execute(
            statement.on_conflict_do_nothing(index_elements=["attempt_id", "kind"])
        )

    def _renew(self, attempt_id: str, token: str) -> None:
        with self.sessions() as session, session.begin():
            state = owned(session, attempt_id, token)
            if state is None:
                raise MediaError("WORKER_FENCED")
            state[0].lease_until = session.scalar(select(func.now())) + LEASE

    def _download_output(
        self, adapter: ProviderAdapter, output: OutputRef, destination: Path
    ) -> None:
        adapter.download(output, destination)

    def _download(
        self,
        attempt_id: str,
        token: str,
        client: RunningHubClient | None,
        *,
        adapter: ProviderAdapter | None = None,
        provider_key: str = "runninghub",
        workflow: Any = None,
        mode: str = "live",
    ) -> None:
        adapter = adapter or RunningHubAdapter(client)
        with self.sessions() as session:
            attempt = session.get(GenerationAttempt, attempt_id)
            existing = session.scalar(
                select(GenerationArtifact).where(
                    GenerationArtifact.attempt_id == attempt_id,
                    GenerationArtifact.kind == "raw",
                )
            )
            ctx = self._poll_context(session, attempt_id)
            job_inputs = session.get(GenerationJob, attempt.job_id).inputs or {}
        with tempfile.TemporaryDirectory(
            prefix="rh-download-", dir=os.environ.get("RUNNINGHUB_SPOOL_DIR")
        ) as directory:
            root = Path(directory)
            if not existing:
                if client is not None or (
                    provider_key != "runninghub" and mode == "live"
                ):
                    if ctx is None:
                        return
                    _, _, job_snap, attempt_snap, resource_snap = ctx
                    bind_resource = getattr(adapter, "bind_resource", None)
                    if callable(bind_resource) and resource_snap is not None:
                        bind_resource(resource_snap)
                    update = adapter.advance(
                        ProviderCommand(
                            action="refresh",
                            job=job_snap,
                            attempt=attempt_snap,
                            workflow=workflow,
                            resource=resource_snap,
                        )
                    )
                    secrets = (
                        (client.key,) if client and isinstance(client.key, str) else ()
                    )
                    with self.sessions() as session, session.begin():
                        state = owned(session, attempt_id, token)
                        if state is None:
                            return
                        self._record_query_update(state[0], update, secrets)
                        state[0].last_polled_at = session.scalar(select(func.now()))
                    if update.status != "SUCCEEDED":
                        raise MediaError("SUCCESS_RESULTS_UNAVAILABLE")
                    if update.output is None:
                        raise MediaError(
                            update.provider_state.get("outputError")
                            or "MAIN_VIDEO_CANDIDATES_INVALID"
                        )
                    raw = root / "raw.mp4"
                    self._renew(attempt_id, token)
                    self._download_output(adapter, update.output, raw)
                else:
                    source = job_inputs["video"]
                    raw = root / "raw.mp4"
                    self.store.fetch(source, raw)
                self._renew(attempt_id, token)
                if raw.stat().st_size == 0:
                    raise MediaError("EMPTY_VIDEO_RESULT")
                stored = self.store.put(raw, f"attempts/{attempt_id}/raw-{token}.mp4")
            with self.sessions() as session, session.begin():
                state = owned(session, attempt_id, token)
                if state:
                    if not existing:
                        self._artifact(session, attempt_id, "raw", stored, {})
                    state[1].status, state[0].lease_until, state[0].next_poll_at = (
                        "FINALIZING",
                        None,
                        None,
                    )

    def _archive_result(self, attempt_id: str, token: str) -> None:
        """Register the persisted cloud result unchanged, including older raw artifacts."""
        with self.sessions() as session:
            raw_artifact = session.scalar(
                select(GenerationArtifact).where(
                    GenerationArtifact.attempt_id == attempt_id,
                    GenerationArtifact.kind == "raw",
                )
            )
            if raw_artifact is None:
                raise MediaError("RAW_ARTIFACT_MISSING")
            stored = {
                "bucket": raw_artifact.bucket,
                "objectKey": raw_artifact.object_key,
                "sha256": raw_artifact.sha256,
            }
        with tempfile.TemporaryDirectory(
            prefix="rh-archive-", dir=os.environ.get("RUNNINGHUB_SPOOL_DIR")
        ) as directory:
            self.store.fetch_artifact(raw_artifact, Path(directory) / "raw.mp4")
        self._renew(attempt_id, token)
        with self.sessions() as session, session.begin():
            state = owned(session, attempt_id, token)
            if state:
                self._artifact(session, attempt_id, "final", stored, {})
                state[1].status, state[1].error, state[0].lease_until = (
                    "SUCCEEDED",
                    None,
                    None,
                )
                session.flush()
                final_artifact = session.scalar(
                    select(GenerationArtifact).where(
                        GenerationArtifact.attempt_id == attempt_id,
                        GenerationArtifact.kind == "final",
                    )
                )
                if final_artifact is None:
                    raise MediaError("FINAL_ARTIFACT_MISSING")
                enqueue_generated_artifact(session, final_artifact.id)
                complete_batch(session, state[2])


def main() -> None:
    import argparse

    from tts_erp_v2.db.base import get_session_factory

    parser = argparse.ArgumentParser(
        description="Persistent provider-neutral video generation worker"
    )
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    worker = Worker(get_session_factory(), ObjectStore())
    try:
        while True:
            worker.run_once()
            if args.once:
                return
            time.sleep(1)
    finally:
        worker.close()


if __name__ == "__main__":
    main()
