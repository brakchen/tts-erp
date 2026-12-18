"""RunningHub 测试：离线全链路、官方链模拟、节点错误与解析重试、下载与 HTTP 角色门禁 — 由 test_runninghub.py 无损拆分而来。"""


from __future__ import annotations

import hashlib
import json
import logging
import shutil
import zipfile
from unittest.mock import Mock

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.api._runninghub_harness import _patch_get_store, tick
from tts_erp_v2.api.v2 import runninghub as api
from tts_erp_v2.db.models.runninghub import (
    CloudQuota,
    GenerationArtifact,
    GenerationAttempt,
    GenerationBatch,
    GenerationJob,
    new_id,
)
from tts_erp_v2.runninghub.client import RemoteError, RunningHubClient
from tts_erp_v2.runninghub.media import (
    MediaError,
    archive_path,
    sha256,
)
from tts_erp_v2.runninghub.repository import reserve
from tts_erp_v2.runninghub.worker import Worker


def test_dry_run_full_chain_archives_six_originals_and_zip_plan(
    setup, media_store, monkeypatch
):
    worker = Worker(
        setup["sessions"],
        media_store,
        Mock(side_effect=AssertionError("must not call RunningHub")),
    )
    tick(worker, setup, 24)
    with setup["sessions"]() as session:
        batch = session.get(GenerationBatch, setup["batch"])
        assert batch.status == "SUCCEEDED"
        jobs = list(
            session.scalars(
                select(GenerationJob).where(GenerationJob.batch_id == batch.id)
            )
        )
        assert all(j.status == "SUCCEEDED" for j in jobs)
        assert len({archive_path(j.inputs) for j in jobs}) == 6
        assert {j.inputs["archiveTemplateName"] for j in jobs} == {"A-v1"}
        assert all(archive_path(j.inputs) == j.inputs["archivePath"] for j in jobs)
        assert all("/模板A-v1/" in j.inputs["archivePath"] for j in jobs)
        for job in jobs:
            artifacts = list(
                session.scalars(
                    select(GenerationArtifact).where(
                        GenerationArtifact.attempt_id == job.current_attempt_id
                    )
                )
            )
            assert {a.kind for a in artifacts} == {"raw", "final"}
            final = next(a for a in artifacts if a.kind == "final")
            raw = next(a for a in artifacts if a.kind == "raw")
            assert final.object_key == raw.object_key
            assert (
                final.sha256
                == raw.sha256
                == sha256(media_store.root / "TEST_reference.mp4")
            )
            assert final.spec == {}
            assert (
                media_store.root / final.object_key
            ).read_bytes() == b"TEST_original_video"

    _patch_get_store(monkeypatch, media_store)
    with setup["sessions"]() as session:
        response = api.export(setup["batch"], session)
        with zipfile.ZipFile(response.path) as exported:
            assert len(exported.namelist()) == 6
            assert all(
                name.endswith(".mp4") and ".." not in name.split("/")
                for name in exported.namelist()
            )
            assert len({name.rsplit("/", 1)[0] for name in exported.namelist()}) == 1
        response.background.func()


def test_create_timeout_never_resubmits_and_poll_failure_keeps_reservation(
    setup, media_store, monkeypatch
):
    monkeypatch.setenv("RUNNINGHUB_TEST_API_KEY", "TEST_key_" + new_id())
    fake = Mock()
    fake.key = "TEST_key"
    fake.upload.return_value = "openapi/TEST_uploaded.mp4"
    fake.create.side_effect = RemoteError("SUBMISSION_UNKNOWN", uncertain=True)
    with setup["sessions"]() as session, session.begin():
        session.get(GenerationBatch, setup["batch"]).mode = "live"
    worker = Worker(setup["sessions"], media_store, lambda key: fake)
    tick(worker, setup, 2)
    assert fake.create.call_count == 1
    with setup["sessions"]() as session, session.begin():
        job = session.scalar(
            select(GenerationJob).where(
                GenerationJob.batch_id == setup["batch"],
                GenerationJob.status == "SUBMISSION_UNKNOWN",
            )
        )
        attempt = session.get(GenerationAttempt, job.current_attempt_id)
        assert attempt.reserved and not attempt.task_id
        attempt.task_id, job.status = "TEST_known_" + new_id(), "RUNNING"
    fake.query.side_effect = RemoteError("UPSTREAM_UNAVAILABLE")
    tick(worker, setup)
    with setup["sessions"]() as session:
        attempt = session.get(GenerationAttempt, attempt.id)
        assert attempt.reserved
        assert session.get(GenerationJob, attempt.job_id).status == "RUNNING"
        assert fake.create.call_count == 1


def test_artifact_caption_upload_confirm_and_readback(readwrite_key, setup, memory_store, monkeypatch):
    from tts_erp_v2.middleware.auth import AuthMiddleware

    artifact_id = "TEST_artifact_caption"
    with setup["sessions"]() as session, session.begin():
        job = session.get(GenerationJob, setup["jobs"][0])
        session.add(CloudQuota(id="TEST_quota_caption", limit_count=1))
        session.add(GenerationAttempt(
            id="TEST_attempt_caption", job_id=job.id, number=1, quota_id="TEST_quota_caption",
        ))
        job.current_attempt_id = "TEST_attempt_caption"
        session.flush()
        artifact = GenerationArtifact(
            id=artifact_id, attempt_id=job.current_attempt_id, kind="final",
            bucket="TEST_outputs", object_key=artifact_id + ".mp4", spec={},
        )
        artifact.sha256 = hashlib.sha256(b"TEST_final").hexdigest()
        session.add(artifact)
    app = FastAPI()
    app.include_router(api.router)
    app.add_middleware(AuthMiddleware)
    _patch_get_store(monkeypatch, memory_store)
    client = TestClient(app, headers={"Authorization": f"Bearer {readwrite_key}"})
    content = b"WEBVTT\n\n00:00.000 --> 00:01.000\nTEST artifact caption"
    body = {"sizeBytes": len(content), "language": "zh-CN"}
    path = f"/v2/runninghub/jobs/{setup['jobs'][0]}/artifacts/{artifact_id}/caption"
    ticket = client.post(path + "/upload-url", json=body)
    assert ticket.status_code == 201, ticket.text
    assert ticket.json()["artifactId"] == artifact_id
    key = ticket.json()["object_key"]
    destination = memory_store.root / key
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(content)
    confirmed = client.post(path + "/confirm", json=body)
    assert confirmed.status_code == 200, confirmed.text
    items = client.get(f"/v2/runninghub/jobs/{setup['jobs'][0]}/artifacts").json()["items"]
    assert items[0]["captionLanguage"] == "zh-CN"
    assert items[0]["captionUrl"]


def test_api_roles_idempotency_resolve_retry_and_export(
    readwrite_key, setup, memory_store, monkeypatch
):
    from tts_erp_v2.middleware.auth import AuthMiddleware

    app = FastAPI()
    app.include_router(api.router)
    app.add_middleware(AuthMiddleware)
    _patch_get_store(monkeypatch, memory_store)
    client = TestClient(app, headers={"Authorization": f"Bearer {readwrite_key}"})
    rejected = client.put(
        "/v2/runninghub/config", json={"apiKey": "TEST_never_echo_this"}
    )
    assert rejected.status_code == 422 and "TEST_never_echo_this" not in rejected.text
    assert (
        client.post(
            "/v2/runninghub/plan",
            json={
                "images": [{**setup["image"], "source": "spu"}],
                "templateIds": [setup["template"]],
            },
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/v2/runninghub/plan",
            json={
                "images": [{**setup["image"], "source": "media"}],
                "templateIds": [setup["template"]],
            },
        ).status_code
        == 200
    )
    body = {
        "images": [setup["image"]],
        "templateIds": [setup["template"]],
        "requestId": "TEST_api_" + new_id(),
        "single": True,
    }
    setup["extraBatches"].append(body["requestId"])
    response = client.post("/v2/runninghub/batches", json=body)
    assert response.status_code == 201, response.text
    assert response.json()["mode"] == "dry-run" and response.json()["total"] == 6
    assert response.json()["counts"] == {"PLANNED": 1, "DEFERRED": 5}
    assert (
        client.post("/v2/runninghub/batches", json=body).json()["id"]
        == body["requestId"]
    )
    assert (
        client.post("/v2/runninghub/batches", json={**body, "mode": "live"}).status_code
        == 409
    )
    job = client.get(f"/v2/runninghub/batches/{body['requestId']}/jobs").json()[
        "items"
    ][0]
    assert client.post(f"/v2/runninghub/jobs/{job['id']}/recover").status_code == 409
    assert client.post(f"/v2/runninghub/jobs/{job['id']}/retry").status_code == 409
    assert (
        client.get(f"/v2/runninghub/batches/{body['requestId']}/export").status_code
        == 409
    )
    live = client.post(
        "/v2/runninghub/batches",
        json={**body, "requestId": "TEST_live_" + new_id(), "mode": "live"},
    ).json()
    setup["extraBatches"].append(live["id"])
    assert (
        client.post(f"/v2/runninghub/batches/{live['id']}/start", json={}).status_code
        == 409
    )
    assert (
        client.post(
            f"/v2/runninghub/batches/{live['id']}/start", json={"confirmPaid": True}
        ).status_code
        == 200
    )


def test_mock_official_chain_selects_main_node_and_storage_recovery(
    setup, media_store, monkeypatch
):
    import tts_erp_v2.runninghub.worker as worker_module

    key = "TEST_RH_" + new_id()
    monkeypatch.setenv("RUNNINGHUB_TEST_API_KEY", key)
    counts = {"create": 0, "upload": 0}

    def handler(request):
        if request.url.path.endswith("binary"):
            counts["upload"] += 1
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "fileName": "openapi/TEST_uploaded" + str(counts["upload"])
                    },
                },
            )
        if request.url.path.endswith("create"):
            counts["create"] += 1
            body = json.loads(request.content)
            assert isinstance(body["workflow"], str)
            assert json.loads(body["workflow"])["136"]["inputs"]["width"] == ["167", 1]
            assert type(body["nodeInfoList"][2]["fieldValue"]) is int
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "taskId": "90071992547409931234567",
                        "taskStatus": "QUEUED",
                        "promptTips": '{"result":true,"node_errors":{}}',
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "status": "SUCCESS",
                "usage": {"consumeCoins": "0.10"},
                "results": [
                    {
                        "url": "https://result.example/compare?sig=TEST%2Fkeep",
                        "nodeId": "188",
                        "outputType": "mp4",
                    },
                    {
                        "fileUrl": "https://result.example/main?sig=TEST%2Fkeep",
                        "nodeId": "150",
                        "fileType": "mp4",
                    },
                ],
            },
        )

    def candidate(url, destination):
        assert url == "https://result.example/main?sig=TEST%2Fkeep"
        shutil.copyfile(media_store.root / "TEST_reference.mp4", destination)

    monkeypatch.setattr(worker_module, "download", candidate)
    with setup["sessions"]() as session, session.begin():
        session.get(GenerationBatch, setup["batch"]).mode = "live"
    worker = Worker(
        setup["sessions"],
        media_store,
        lambda secret: RunningHubClient(secret, transport=httpx.MockTransport(handler)),
    )
    tick(worker, setup, 2)
    # The official task is complete; a download error must not regenerate it.
    monkeypatch.setattr(
        worker_module, "download", Mock(side_effect=MediaError("TEST_disk_full"))
    )
    tick(worker, setup)
    with setup["sessions"]() as session, session.begin():
        job = session.scalar(
            select(GenerationJob).where(
                GenerationJob.batch_id == setup["batch"],
                GenerationJob.status == "DOWNLOAD_FAILED",
            )
        )
        assert job
        job.status = (
            "DOWNLOADING"  # same transition as the controlled recovery endpoint
        )
        job_id, attempt_id = job.id, job.current_attempt_id
    monkeypatch.setattr(worker_module, "download", candidate)
    tick(worker, setup)
    with setup["sessions"]() as session:
        assert session.get(GenerationJob, job_id).status == "FINALIZING"
    fetch_artifact = media_store.fetch_artifact
    monkeypatch.setattr(
        media_store, "fetch_artifact", Mock(side_effect=MediaError("TEST_storage"))
    )
    tick(worker, setup)
    with setup["sessions"]() as session, session.begin():
        job = session.get(GenerationJob, job_id)
        assert job.status == "FINALIZE_FAILED" and job.current_attempt_id == attempt_id
        job.status = "FINALIZING"
    monkeypatch.setattr(media_store, "fetch_artifact", fetch_artifact)
    monkeypatch.delenv("RUNNINGHUB_TEST_API_KEY")
    tick(worker, setup)
    with setup["sessions"]() as session:
        assert session.get(GenerationJob, job_id).status == "SUCCEEDED"
        final = session.scalar(
            select(GenerationArtifact).where(
                GenerationArtifact.attempt_id == attempt_id,
                GenerationArtifact.kind == "final",
            )
        )
        assert final.spec == {}
        assert final.sha256 == sha256(media_store.root / "TEST_reference.mp4")
        assert (
            media_store.root / final.object_key
        ).read_bytes() == b"TEST_original_video"
        assert (
            session.get(GenerationAttempt, attempt_id).task_id
            == "90071992547409931234567"
        )
    assert counts == {"create": 1, "upload": 2}


def test_download_does_not_leak_key_or_signed_url(tmp_path, monkeypatch, caplog):
    import tts_erp_v2.runninghub.client as module

    real_client = httpx.Client
    observed = []

    def handler(request):
        observed.append(request)
        assert "authorization" not in request.headers
        assert request.url.query == b"sig=TEST%2Fkeep"
        return httpx.Response(200, content=b"TEST_result_bytes")

    monkeypatch.setattr(module, "public_download_url", lambda url: None)
    monkeypatch.setattr(
        module.httpx,
        "Client",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    caplog.set_level(logging.INFO, logger="httpx")
    module.download(
        "https://result.example/main.mp4?sig=TEST%2Fkeep", tmp_path / "TEST.mp4"
    )
    assert len(observed) == 1
    assert "TEST%2Fkeep" not in caplog.text


def test_node_errors_keep_returned_task_id_and_unknown_status_holds_quota(
    setup, media_store, monkeypatch
):
    monkeypatch.setenv("RUNNINGHUB_TEST_API_KEY", "TEST_key")
    fake = Mock()
    fake.key = "TEST_key"
    fake.upload.return_value = "openapi/TEST_file"
    task_id = "TEST_tips_" + new_id()
    fake.create.return_value = {
        "code": 0,
        "data": {
            "taskId": task_id,
            "promptTips": '{"result":false,"node_errors":{"150":"TEST_invalid"}}',
        },
    }
    fake.query.return_value = {"status": "TEST_UNKNOWN_STATE"}
    with setup["sessions"]() as session, session.begin():
        session.get(GenerationBatch, setup["batch"]).mode = "live"
    worker = Worker(setup["sessions"], media_store, lambda key: fake)
    tick(worker, setup, 2)
    with setup["sessions"]() as session:
        attempt = session.scalar(
            select(GenerationAttempt).where(GenerationAttempt.task_id == task_id)
        )
        assert attempt.reserved and attempt.cloud_status == "TEST_UNKNOWN_STATE"
        assert attempt.receipt["data"]["promptTips"]["node_errors"] == {
            "150": "TEST_invalid"
        }
        assert session.get(GenerationBatch, setup["batch"]).status == "PAUSED"
        assert fake.create.call_count == 1


def test_resolve_known_id_recover_and_new_attempt_only_after_terminal_failure(
    readwrite_key, setup, monkeypatch
):
    from tts_erp_v2.middleware.auth import AuthMiddleware

    app = FastAPI()
    app.include_router(api.router)
    app.add_middleware(AuthMiddleware)
    with setup["sessions"]() as session, session.begin():
        quota_id = "TEST_resolution_" + new_id()
        attempt_id = reserve(session, setup["jobs"][0], quota_id, 5)
        attempt = session.get(GenerationAttempt, attempt_id)
        attempt.lease_until = None
        session.get(GenerationJob, attempt.job_id).status = "SUBMISSION_UNKNOWN"
        session.get(GenerationBatch, setup["batch"]).status = "PAUSED"
    client = TestClient(app, headers={"Authorization": f"Bearer {readwrite_key}"})
    path = "/v2/runninghub/jobs/" + setup["jobs"][0]
    assert client.post(path + "/retry").status_code == 409
    task_id = "TEST_resolved_" + new_id()
    resolved = client.post(
        path + "/resolve", json={"taskId": task_id, "note": "TEST_checked_platform"}
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["attempts"][0]["taskId"] == task_id
    with setup["sessions"]() as session, session.begin():
        job = session.get(GenerationJob, setup["jobs"][0])
        job.status = "TRACKING_INTERRUPTED"
    assert client.post(path + "/recover").json()["status"] == "QUEUED"
    with setup["sessions"]() as session, session.begin():
        job = session.get(GenerationJob, setup["jobs"][0])
        job.status = "FAILED"
        attempt = session.get(GenerationAttempt, job.current_attempt_id)
        attempt.cloud_status, attempt.reserved = "FAILED", False
        attempt.usage = {"consumeCoins": "1.23"}
    assert client.post(path + "/retry").status_code == 200
    with setup["sessions"]() as session, session.begin():
        session.get(GenerationBatch, setup["batch"]).status = "ACTIVE"
        new_attempt_id = reserve(session, setup["jobs"][0], quota_id, 5)
        assert new_attempt_id != attempt_id
    detail = client.get(path).json()
    assert len(detail["attempts"]) == 2
    assert detail["attempts"][0]["usage"]["consumeCoins"] == "1.23"
    assert detail["attempts"][0]["taskId"] == task_id


def test_readonly_and_readwrite_http_gates(
    setup, monkeypatch, readonly_key, readwrite_key
):
    from tts_erp_v2.middleware.auth import AuthMiddleware

    app = FastAPI()
    app.include_router(api.router)
    app.add_middleware(AuthMiddleware)
    client = TestClient(app)
    assert client.get("/v2/runninghub/config").status_code == 401
    assert (
        client.get(
            "/v2/runninghub/config", headers={"Authorization": "Bearer " + readonly_key}
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/v2/runninghub/batches",
            headers={"Authorization": "Bearer " + readonly_key},
            json={},
        ).status_code
        == 403
    )
    # The write tier now reaches the handler's business validation. Use an
    # invalid reference so this auth check cannot change the shared profile.
    for key, status in ((readonly_key, 403), (readwrite_key, 422)):
        response = client.put(
            "/v2/runninghub/config",
            headers={"Authorization": "Bearer " + key},
            json={"credentialRef": "TEST_not_a_credential_reference"},
        )
        assert response.status_code == status
        assert response.json()["detail"] == (
            "requires readwrite" if status == 403 else "INVALID_CREDENTIAL_REFERENCE"
        )
    resume = client.post(
        "/v2/runninghub/dispatch/resume",
        headers={"Authorization": "Bearer " + readwrite_key},
        json={"confirmPaid": False},
    )
    assert resume.status_code == 409
    assert resume.json()["detail"] == "EXPLICIT_PAID_CONFIRMATION_REQUIRED"
    assert (
        client.post(
            f"/v2/runninghub/batches/{setup['batch']}/terminate",
            headers={"Authorization": "Bearer " + readonly_key},
            json={"confirmTerminate": True},
        ).status_code
        == 403
    )
