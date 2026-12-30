from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from tests.video_generation.fixtures import workflow_graph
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
from tts_erp_v2.runninghub.client import RunningHubClient
from tts_erp_v2.runninghub.media import sha256
from tts_erp_v2.runninghub.repository import (
    RESOURCE_BUSY_JOB_STATUSES,
    request_termination,
)
from tts_erp_v2.runninghub.worker import Worker as LegacyWorker
from tts_erp_v2.runninghub.workflow import digest
from tts_erp_v2.video_generation.contracts import (
    AttemptSnapshot,
    JobSnapshot,
    OutputRef,
    ProviderCommand,
    ProviderError,
    ProviderUpdate,
    ResourceSnapshot,
    ResourceUpdate,
)
from tts_erp_v2.video_generation.providers.runninghub import RunningHubAdapter
from tts_erp_v2.video_generation.worker import Worker

pytestmark = [pytest.mark.domain_api]


def _job_snapshot(**overrides: Any) -> JobSnapshot:
    values: dict[str, Any] = {
        "id": "TEST_job_unit",
        "batch_id": "TEST_batch_unit",
        "mode": "live",
        "workflow_id": "2111762608670990337",
        "workflow_version": 1,
        "inputs": {
            "image": {
                "bucket": "TEST_bucket",
                "objectKey": "TEST_image.png",
                "contentType": "image/png",
            },
            "video": {
                "bucket": "TEST_bucket",
                "objectKey": "TEST_video.mp4",
                "contentType": "video/mp4",
            },
        },
        "seed": 123,
        "identity": {"identity": "TEST_identity"},
        "config": {
            "workflowId": "2111762608670990337",
            "instanceType": "plus",
        },
    }
    values.update(overrides)
    return JobSnapshot(**values)


class _DictWorkflow(dict):
    @property
    def graph(self) -> dict[str, Any]:
        return self["graph"]  # type: ignore[return-value]


@pytest.mark.layer_unit
def test_runninghub_adapter_create_query_cancel_contracts() -> None:
    calls: list[httpx.Request] = []
    state = {"query": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.headers["Authorization"] == "Bearer TEST_rh_secret"
        if request.url.path == "/task/openapi/create":
            import json

            body = json.loads(request.content)
            assert body["workflowId"] == "2111762608670990337"
            assert body["instanceType"] == "plus"
            assert isinstance(body["workflow"], str)
            assert body["apiKey"] == "TEST_rh_secret"
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "taskId": "90071992547409931234567",
                        "taskStatus": "QUEUED",
                    },
                },
            )
        if request.url.path == "/openapi/v2/query":
            state["query"] += 1
            return httpx.Response(
                200,
                json={
                    "taskId": "90071992547409931234567",
                    "status": "SUCCESS" if state["query"] > 1 else "RUNNING",
                    "usage": {"consumeCoins": "0.25"},
                    "results": [
                        {
                            "url": "https://result.example/compare.mp4?sig=TEST",
                            "nodeId": "188",
                            "outputType": "mp4",
                        },
                        {
                            "fileUrl": "https://result.example/main.mp4?sig=TEST",
                            "nodeId": "150",
                            "outputType": "mp4",
                        },
                    ],
                },
            )
        if request.url.path == "/task/openapi/cancel":
            return httpx.Response(
                200, json={"code": 0, "data": None, "msg": "TEST_rh_secret"}
            )
        raise AssertionError(request.url.path)

    client = RunningHubClient("TEST_rh_secret", transport=httpx.MockTransport(handler))
    try:
        adapter = RunningHubAdapter(client)
        workflow = _DictWorkflow(
            graph=workflow_graph(),
            nodeInfoList=[],
        )
        submitted = adapter.advance(
            ProviderCommand(
                action="submit",
                job=_job_snapshot(),
                attempt=AttemptSnapshot(id="TEST_attempt_unit", number=1),
                workflow=workflow,
            )
        )
        assert submitted.remote_id == "90071992547409931234567"
        assert submitted.status == "QUEUED"
        assert "TEST_rh_secret" not in repr(submitted.receipt)
        attempt = AttemptSnapshot(
            id="TEST_attempt_unit",
            number=1,
            task_id=submitted.remote_id,
        )
        running = adapter.advance(
            ProviderCommand(
                action="refresh",
                job=_job_snapshot(),
                attempt=attempt,
                workflow=workflow,
            )
        )
        assert running.status == "RUNNING"
        done = adapter.advance(
            ProviderCommand(
                action="refresh",
                job=_job_snapshot(),
                attempt=attempt,
                workflow=workflow,
            )
        )
        assert done.status == "SUCCEEDED"
        assert done.output is not None
        assert done.output.value == "https://result.example/main.mp4?sig=TEST"
        assert done.usage == {"consumeCoins": "0.25"}
        assert "sig=TEST" not in repr(done.receipt)
        cancelled = adapter.advance(
            ProviderCommand(
                action="cancel",
                job=_job_snapshot(),
                attempt=attempt,
                workflow=workflow,
            )
        )
        assert cancelled.status == "CANCELLED"
        assert cancelled.receipt == {"code": 0, "data": None, "msg": "[redacted]"}
        assert len([r for r in calls if r.url.path.endswith("/create")]) == 1
    finally:
        client.close()


@pytest.mark.layer_unit
@pytest.mark.parametrize(
    "response,kind,code",
    [
        (
            httpx.Response(200, json={"code": 416, "data": None, "msg": "balance"}),
            "DEFINITE_REJECTION",
            "CREATE_REJECTED",
        ),
        (
            httpx.Response(200, json={"code": 804, "data": None}),
            "SUBMISSION_UNKNOWN",
            "CREATE_RESPONSE_MISSING_TASK_ID",
        ),
        (
            httpx.Response(200, json={"code": 0, "data": {}}),
            "SUBMISSION_UNKNOWN",
            "CREATE_RESPONSE_MISSING_TASK_ID",
        ),
    ],
)
def test_runninghub_adapter_submit_rejections_are_classified(
    response: httpx.Response, kind: str, code: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return response

    client = RunningHubClient("TEST_rh_secret", transport=httpx.MockTransport(handler))
    try:
        adapter = RunningHubAdapter(client)
        workflow = _DictWorkflow(graph=workflow_graph(), nodeInfoList=[])
        with pytest.raises(ProviderError) as caught:
            adapter.advance(
                ProviderCommand(
                    action="submit",
                    job=_job_snapshot(),
                    attempt=AttemptSnapshot(id="TEST_attempt_err", number=1),
                    workflow=workflow,
                )
            )
        assert caught.value.kind == kind
        assert str(caught.value) == code
    finally:
        client.close()


@pytest.mark.layer_unit
def test_runninghub_adapter_single_create_no_retry_and_local_helpers(
    tmp_path: Path,
) -> None:
    attempts = {"count": 0}

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        raise httpx.ReadTimeout("TEST timeout", request=request)

    client = RunningHubClient(
        "TEST_rh_secret", transport=httpx.MockTransport(timeout_handler)
    )
    downloaded: list[tuple[str, Path]] = []
    adapter = RunningHubAdapter(
        client,
        downloader=lambda url, path: downloaded.append((url, path)),
    )
    try:
        with pytest.raises(ProviderError) as caught:
            adapter.advance(
                ProviderCommand(
                    action="submit",
                    job=_job_snapshot(),
                    attempt=AttemptSnapshot(id="TEST_attempt_timeout", number=1),
                    workflow=_DictWorkflow(graph=workflow_graph(), nodeInfoList=[]),
                )
            )
        assert caught.value.kind == "SUBMISSION_UNKNOWN"
        assert attempts["count"] == 1
        output = OutputRef(
            kind="http", value="https://result.example/a.mp4", node_id="150"
        )
        target = tmp_path / "TEST_out.mp4"
        adapter.download(output, target)
        assert downloaded == [(output.value, target)]
        assert adapter.list_skus("TEST_area") == []
        snap = ResourceSnapshot(
            id="TEST_res",
            batch_id="TEST_batch",
            provider_profile_id="TEST_profile",
            remote_id=None,
            sku_name=None,
            status="READY",
        )
        assert adapter.provision(snap, {}).status == "READY"
        assert adapter.release(snap).status == "RELEASED"
        dry = RunningHubAdapter(None)
        dry_submit = dry.advance(
            ProviderCommand(
                action="submit",
                job=_job_snapshot(mode="dry-run"),
                attempt=AttemptSnapshot(id="TEST_dry_attempt", number=1),
                workflow=_DictWorkflow(graph=workflow_graph(), nodeInfoList=[]),
            )
        )
        assert dry_submit.remote_id == "dry-TEST_dry_attempt"
    finally:
        client.close()


@pytest.mark.layer_unit
def test_legacy_worker_module_download_monkeypatch_hook(monkeypatch: Any) -> None:
    import tts_erp_v2.runninghub.worker as legacy_module

    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(
        legacy_module,
        "download",
        lambda url, destination: seen.append((url, str(destination))),
    )
    worker = LegacyWorker.__new__(LegacyWorker)
    output = OutputRef(kind="http", value="https://example.com/TEST.mp4", node_id="150")
    worker._download_output(RunningHubAdapter(None), output, Path("TEST_target.mp4"))
    assert seen == [("https://example.com/TEST.mp4", "TEST_target.mp4")]


class _MemoryStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def fetch(self, source: dict[str, Any], destination: Path) -> str:
        destination.parent.mkdir(parents=True, exist_ok=True)
        payload = (
            b"TEST_video_payload"
            if str(source.get("contentType", "")).startswith("video")
            else b"TEST_image_payload"
        )
        destination.write_bytes(payload)
        return sha256(destination)

    def put(self, path: Path, key: str) -> dict[str, Any]:
        destination = self.root / key
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, destination)
        return {"bucket": "TEST_outputs", "objectKey": key, "sha256": sha256(path)}

    def fetch_artifact(self, artifact: Any, destination: Path) -> None:
        shutil.copyfile(self.root / artifact.object_key, destination)


class _FakeProviderAdapter:
    def __init__(self, *, running_ticks: int = 1) -> None:
        self.running_ticks = running_ticks
        self.provision_calls: list[str] = []
        self.release_calls: list[str] = []
        self.submit_calls: list[tuple[str, str, str | None]] = []
        self.refresh_calls: list[str] = []
        self.cancel_calls: list[str] = []
        self.download_calls: list[str] = []
        self.active_on_resource: dict[str, str] = {}
        self.max_active_on_resource = 0
        self.fail_submit_unknown = False
        self.query_failures_remaining = 0
        self.block_until_cancel = False

    def provision(
        self, resource: ResourceSnapshot, config: dict[str, Any]
    ) -> ResourceUpdate:
        self.provision_calls.append(resource.id)
        return ResourceUpdate(
            remote_id="INST_" + resource.id.replace("-", "")[:16],
            status="READY",
            provider_state={"sku": resource.sku_name},
        )

    def release(self, resource: ResourceSnapshot) -> ResourceUpdate:
        self.release_calls.append(resource.id)
        return ResourceUpdate(remote_id=resource.remote_id, status="RELEASED")

    def list_skus(self, area_name: str) -> list[dict[str, Any]]:
        return []

    def advance(self, command: ProviderCommand) -> ProviderUpdate:
        if command.action == "submit":
            attempt_id = command.attempt.id
            resource_id = command.resource.id if command.resource else None
            if resource_id is not None:
                assert resource_id not in self.active_on_resource
                self.active_on_resource[resource_id] = attempt_id
                self.max_active_on_resource = max(
                    self.max_active_on_resource,
                    sum(
                        1
                        for owner in self.active_on_resource.values()
                        if owner == attempt_id
                    ),
                )
            self.submit_calls.append((command.job.id, attempt_id, resource_id))
            if self.fail_submit_unknown:
                if resource_id is not None:
                    self.active_on_resource.pop(resource_id, None)
                raise ProviderError("FAKE_CREATE_TIMEOUT", kind="SUBMISSION_UNKNOWN")
            task_id = "FAKE_TASK_" + attempt_id
            return ProviderUpdate(
                remote_id=task_id,
                status="QUEUED",
                provider_state={"remoteStep": 0},
                receipt={"taskId": task_id},
            )
        if command.action == "refresh":
            attempt_id = command.attempt.id
            self.refresh_calls.append(attempt_id)
            if self.query_failures_remaining > 0:
                self.query_failures_remaining -= 1
                raise ProviderError("FAKE_QUERY_UNAVAILABLE", kind="READ_UNAVAILABLE")
            resource_id = command.resource.id if command.resource else None
            assert command.workflow is not None
            if resource_id is not None:
                assert self.active_on_resource.get(resource_id) in {None, attempt_id}
            seen = self.refresh_calls.count(attempt_id)
            if self.block_until_cancel or seen <= self.running_ticks:
                return ProviderUpdate(
                    remote_id=command.attempt.task_id,
                    status="RUNNING",
                    provider_state={"remoteStep": seen},
                )
            if resource_id is not None:
                self.active_on_resource.pop(resource_id, None)
            return ProviderUpdate(
                remote_id=command.attempt.task_id,
                status="SUCCEEDED",
                provider_state={"remoteStep": seen},
                output=OutputRef(
                    kind="http",
                    value="https://example.com/FAKE_" + attempt_id + ".mp4",
                    node_id="150",
                ),
                usage={"consumeCoins": "0.05"},
            )
        if command.action == "cancel":
            resource_id = command.resource.id if command.resource else None
            self.cancel_calls.append(command.attempt.task_id or "")
            if resource_id is not None:
                self.active_on_resource.pop(resource_id, None)
            return ProviderUpdate(status="CANCELLED", receipt={"cancelled": True})
        raise AssertionError(command.action)

    def download(self, output: OutputRef, destination: Path) -> None:
        self.download_calls.append(output.value)
        destination.write_bytes(b"TEST_video_payload")


def _build_resource_batch(
    sessions: Any,
    *,
    job_count: int,
    gpu_count: int,
    provider: str = "TEST_fake",
    mode: str = "live",
) -> dict[str, str]:
    with sessions() as session, session.begin():
        profile = ProviderProfile(
            id="TEST_profile_" + new_id(),
            provider=provider,
            credential_ref="env:TEST_FAKE_API_KEY",
            config={"areaName": "TEST_area"},
            concurrency=gpu_count,
            priority=10,
            enabled=True,
            workflow_bindings={},
            default_workflows=[],
        )
        version = WorkflowVersion(
            id="TEST_wfv_" + new_id(),
            workflow_id="2111762608670990337",
            content_hash=digest({"marker": profile.id}),
            graph=workflow_graph(),
            validation={
                "valid": True,
                "seedNodes": [
                    {"nodeId": "129", "fieldName": "noise_seed", "offset": 0}
                ],
            },
        )
        batch_id = "TEST_batch_" + new_id()
        batch = GenerationBatch(
            id=batch_id,
            request_hash=digest(batch_id),
            mode=mode,
            status="ACTIVE",
            config={
                "provider": provider,
                "providerProfileId": profile.id,
                "skuName": "5090-32GB",
                "gpuCount": gpu_count,
                "workflowId": "motion-sol16",
                "workflowVersion": 1,
                "workflowVersionId": version.id,
                "pollIntervalSeconds": 0,
            },
        )
        session.add_all([profile, version, batch])
        session.flush()
        if mode == "dry-run":
            for _ in range(gpu_count):
                session.add(
                    ProviderResource(
                        id="TEST_resource_" + new_id(),
                        batch_id=batch_id,
                        provider_profile_id=profile.id,
                        sku_name="TEST_simulated_gpu",
                        status="READY",
                        provider_state={"simulated": True},
                    )
                )
        job_ids = []
        for index in range(job_count):
            job = GenerationJob(
                id="TEST_job_" + new_id(),
                batch_id=batch_id,
                identity=f"TEST_identity_{profile.id}_{index}",
                inputs={
                    "image": {
                        "bucket": "TEST_media",
                        "objectKey": f"TEST_image_{index}.png",
                        "filename": f"TEST_image_{index}.png",
                        "contentType": "image/png",
                    },
                    "video": {
                        "bucket": "TEST_media",
                        "objectKey": f"TEST_video_{index}.mp4",
                        "filename": f"TEST_video_{index}.mp4",
                        "contentType": "video/mp4",
                    },
                    "clip": index + 1,
                    "archivePath": f"成果/TEST/{index}.mp4",
                    "style": "TEST_style",
                    "skuLabel": "TEST_sku",
                    "humanName": "TEST_human",
                    "archiveTemplateName": "TEST_template-v1",
                },
                seed=1000 + index,
                status="PLANNED",
            )
            session.add(job)
            job_ids.append(job.id)
    return {
        "batch": batch_id,
        "profile": profile.id,
        **{f"job{i}": j for i, j in enumerate(job_ids)},
    }


@pytest.fixture()
def worker_sessions(db_session: Any) -> Iterator[Any]:
    connection = db_session.connection()
    factory = sessionmaker(
        bind=connection,
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    )
    yield factory


@pytest.mark.layer_integration
def test_fake_provider_pool_reuses_cards_and_releases_at_batch_end(
    worker_sessions: Any, tmp_path: Path
) -> None:
    ids = _build_resource_batch(worker_sessions, job_count=4, gpu_count=2)
    fake = _FakeProviderAdapter(running_ticks=2)
    worker = Worker(
        worker_sessions,
        _MemoryStore(tmp_path),
        adapters={"TEST_fake": fake},
    )
    try:
        for _ in range(400):
            with worker_sessions() as session:
                batch = session.get(GenerationBatch, ids["batch"])
                resources = list(
                    session.scalars(
                        select(ProviderResource).where(
                            ProviderResource.batch_id == batch.id
                        )
                    )
                )
                if (
                    batch.status == "SUCCEEDED"
                    and len(resources) == 2
                    and all(r.status == "RELEASED" for r in resources)
                ):
                    break
            worker.run_once()
        with worker_sessions() as session:
            batch = session.get(GenerationBatch, ids["batch"])
            assert batch.status == "SUCCEEDED", batch.status
            jobs = list(
                session.scalars(
                    select(GenerationJob).where(GenerationJob.batch_id == batch.id)
                )
            )
            assert all(job.status == "SUCCEEDED" for job in jobs)
            assert all(
                session.scalar(
                    select(GenerationArtifact.id).where(
                        GenerationArtifact.attempt_id == job.current_attempt_id,
                        GenerationArtifact.kind == "final",
                    )
                )
                for job in jobs
            )
            resources = list(
                session.scalars(
                    select(ProviderResource).where(
                        ProviderResource.batch_id == batch.id
                    )
                )
            )
            assert all(r.status == "RELEASED" for r in resources)
            active_pairs = set(
                session.execute(
                    select(GenerationAttempt.resource_id, GenerationJob.status)
                    .join(
                        GenerationJob,
                        GenerationJob.current_attempt_id == GenerationAttempt.id,
                    )
                    .where(
                        GenerationJob.batch_id == batch.id,
                        GenerationJob.status.in_(RESOURCE_BUSY_JOB_STATUSES),
                    )
                ).all()
            )
            assert active_pairs == set()
        assert len(fake.provision_calls) == 2
        assert len(fake.submit_calls) == 4
        assert len({row[2] for row in fake.submit_calls}) == 2
        assert len(fake.release_calls) == 2
        assert fake.max_active_on_resource <= 1
    finally:
        worker.close()


@pytest.mark.layer_integration
def test_aigate_dry_run_never_constructs_a_live_adapter(
    worker_sessions: Any, tmp_path: Path
) -> None:
    ids = _build_resource_batch(
        worker_sessions, job_count=2, gpu_count=2, provider="aigate", mode="dry-run"
    )
    factory_calls: list[str] = []

    def forbidden_factory(provider: str, *args: Any) -> Any:
        factory_calls.append(provider)
        raise AssertionError("dry-run must not construct a live provider")

    worker = Worker(
        worker_sessions,
        _MemoryStore(tmp_path),
        adapter_factory=forbidden_factory,
    )
    for _ in range(100):
        with worker_sessions() as session:
            batch = session.get(GenerationBatch, ids["batch"])
            resources = list(
                session.scalars(
                    select(ProviderResource).where(
                        ProviderResource.batch_id == batch.id
                    )
                )
            )
            if batch.status == "SUCCEEDED" and all(
                row.status == "RELEASED" for row in resources
            ):
                break
        worker.run_once()
    with worker_sessions() as session:
        jobs = list(
            session.scalars(
                select(GenerationJob).where(GenerationJob.batch_id == ids["batch"])
            )
        )
        assert [job.status for job in jobs] == ["SUCCEEDED", "SUCCEEDED"]
        assert all(
            session.scalar(
                select(GenerationArtifact.id).where(
                    GenerationArtifact.attempt_id == job.current_attempt_id,
                    GenerationArtifact.kind == "final",
                )
            )
            for job in jobs
        )
    assert factory_calls == []


@pytest.mark.layer_integration
def test_fake_provider_unknown_submission_is_never_retried(
    worker_sessions: Any, tmp_path: Path
) -> None:
    ids = _build_resource_batch(worker_sessions, job_count=2, gpu_count=1)
    fake = _FakeProviderAdapter()
    fake.fail_submit_unknown = True
    worker = Worker(
        worker_sessions,
        _MemoryStore(tmp_path),
        adapters={"TEST_fake": fake},
    )
    for _ in range(8):
        worker.run_once()
    with worker_sessions() as session:
        batch = session.get(GenerationBatch, ids["batch"])
        assert batch.status == "PAUSED"
        jobs = list(
            session.scalars(
                select(GenerationJob).where(GenerationJob.batch_id == batch.id)
            )
        )
        unknown = [job for job in jobs if job.status == "SUBMISSION_UNKNOWN"]
        assert len(unknown) == 1
        attempt = session.get(GenerationAttempt, unknown[0].current_attempt_id)
        assert attempt.reserved and attempt.task_id is None
        resources = list(
            session.scalars(
                select(ProviderResource).where(ProviderResource.batch_id == batch.id)
            )
        )
        assert all(r.status != "RELEASED" for r in resources)
    assert len(fake.submit_calls) == 1
    assert fake.release_calls == []


@pytest.mark.layer_integration
def test_fake_provider_query_retry_and_termination_cancel(
    worker_sessions: Any, tmp_path: Path
) -> None:
    ids = _build_resource_batch(worker_sessions, job_count=1, gpu_count=1)
    fake = _FakeProviderAdapter(running_ticks=0)
    fake.query_failures_remaining = 2
    worker = Worker(
        worker_sessions,
        _MemoryStore(tmp_path),
        adapters={"TEST_fake": fake},
    )
    task_id_seen: str | None = None
    for _ in range(20):
        with worker_sessions() as session, session.begin():
            job = session.scalar(
                select(GenerationJob).where(GenerationJob.batch_id == ids["batch"])
            )
            if job.status == "SUCCEEDED":
                break
            for attempt in session.scalars(
                select(GenerationAttempt).where(GenerationAttempt.job_id == job.id)
            ):
                attempt.next_poll_at = None
        worker.run_once()
    with worker_sessions() as session:
        job = session.scalar(
            select(GenerationJob).where(GenerationJob.batch_id == ids["batch"])
        )
        assert job.status == "SUCCEEDED"
        attempt = session.get(GenerationAttempt, job.current_attempt_id)
        assert attempt.task_id and task_id_seen is None
        task_id_seen = attempt.task_id
    assert task_id_seen is not None
    assert fake.query_failures_remaining == 0
    assert len(fake.submit_calls) == 1

    other_ids = _build_resource_batch(worker_sessions, job_count=1, gpu_count=1)
    fake2 = _FakeProviderAdapter(running_ticks=50)
    fake2.block_until_cancel = True
    worker2 = Worker(
        worker_sessions,
        _MemoryStore(tmp_path / "second"),
        adapters={"TEST_fake": fake2},
    )
    worker2.run_once()
    worker2.run_once()
    with worker_sessions() as session, session.begin():
        batch = session.get(GenerationBatch, other_ids["batch"])
        request_termination(session, batch)
    for _ in range(10):
        with worker_sessions() as session:
            if session.get(GenerationBatch, other_ids["batch"]).status == "TERMINATED":
                break
        with worker_sessions() as session, session.begin():
            for attempt in session.scalars(select(GenerationAttempt)):
                attempt.next_poll_at = None
        worker2.run_once()
    with worker_sessions() as session:
        job = session.scalar(
            select(GenerationJob).where(GenerationJob.batch_id == other_ids["batch"])
        )
        assert job.status == "TERMINATED"
        assert session.get(GenerationBatch, other_ids["batch"]).status == "TERMINATED"
        resources = list(
            session.scalars(
                select(ProviderResource).where(
                    ProviderResource.batch_id == other_ids["batch"]
                )
            )
        )
        assert resources and all(r.status == "RELEASED" for r in resources)
    assert fake2.cancel_calls
