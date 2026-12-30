"""RunningHub 测试：剪辑批次模板冻结与续跑、终止围栏、余额拒绝、主节点歧义与下载用量 — 由 test_runninghub.py 无损拆分而来。"""


from __future__ import annotations

import shutil
import zipfile
from io import BytesIO
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from tests.api._runninghub_harness import _patch_get_store, tick
from tts_erp_v2.api.v2 import runninghub as api
from tts_erp_v2.db.models.media import (
    DigitalHumanAsset,
)
from tts_erp_v2.db.models.runninghub import (
    CloudQuota,
    GenerationArtifact,
    GenerationAttempt,
    GenerationBatch,
    GenerationJob,
    VideoTemplate,
    new_id,
)
from tts_erp_v2.media.packs import create_pack
from tts_erp_v2.runninghub.client import RemoteError
from tts_erp_v2.runninghub.media import archive_path
from tts_erp_v2.runninghub.planner import (
    batch_summary,
)
from tts_erp_v2.runninghub.repository import reserve
from tts_erp_v2.runninghub.worker import Worker


@pytest.mark.parametrize("clip_count", [1, 3])
def test_first_clip_batch_uses_frozen_template_through_resume_and_zip(
    setup,
    runninghub_api,
    media_store,
    monkeypatch,
    clip_count,
):
    _patch_get_store(monkeypatch, media_store)
    prefix = "/v2/runninghub"
    client = runninghub_api
    sessions = setup["sessions"]
    with sessions() as session:
        session.get(GenerationBatch, setup["batch"]).status = "PAUSED"
        original = session.get(VideoTemplate, setup["template"])
        ids = [clip["assetId"] for clip in original.clips[:clip_count]][::-1]
        asset_ids = list(map(int, ids))
        human_id = int(setup["human"])
        session.execute(
            delete(DigitalHumanAsset).where(
                DigitalHumanAsset.digital_human_id == human_id,
                DigitalHumanAsset.asset_id.in_(asset_ids),
            )
        )
        pack = create_pack(
            session, setup["batch"] + "_pack", uuid4(), asset_ids, human_id
        )
        setup["extraPacks"].append(pack.id)

    def save_template(asset_ids):
        response = client.post(
            prefix + "/templates",
            json={"humanId": setup["human"], "name": "A", "assetIds": asset_ids},
        )
        assert response.status_code == 201, response.text
        template = response.json()
        setup["extraTemplates"].append(template["id"])
        return template

    template = save_template(ids)
    assert template["version"] == 2
    assert [clip["assetId"] for clip in template["clips"]] == ids
    duplicate = client.post(
        prefix + "/templates",
        json={"humanId": setup["human"], "name": "A", "assetIds": [ids[0], ids[0]]},
    )
    assert duplicate.status_code == 422
    request = {
        "images": [setup["image"]],
        "templateIds": [template["id"]],
        "single": True,
    }
    preview = client.post(prefix + "/plan", json=request).json()
    assert (preview["total"], preview["fullTotal"], preview["groups"]) == (
        1,
        clip_count,
        1,
    )
    full = client.post(
        prefix + "/plan",
        json={
            **request,
            "single": False,
            "templateIds": [template["id"], setup["template"]],
        },
    ).json()
    assert (full["total"], full["groups"]) == (clip_count + 6, 2)

    batch_id = "TEST_trial_" + new_id()
    setup["extraBatches"].append(batch_id)
    path = prefix + "/batches/" + batch_id
    created = client.post(prefix + "/batches", json={**request, "requestId": batch_id})
    assert created.status_code == 201, created.text
    assert created.json()["templates"][0]["version"] == 2
    original_config = created.json()["config"]
    jobs = client.get(path + "/jobs").json()["items"]
    assert [row["identity"]["clip"] for row in jobs] == list(range(1, clip_count + 1))
    assert [row["status"] for row in jobs] == ["PLANNED"] + ["DEFERRED"] * (
        clip_count - 1
    )
    assert (
        client.post(path + "/continue", json={"confirmPaid": True}).status_code == 409
    )
    assert client.post(path + "/start", json={}).status_code == 200

    worker = Worker(
        sessions,
        media_store,
        Mock(side_effect=AssertionError("must not call RunningHub")),
    )
    assert all(worker.run_once() for _ in range(4))
    assert not worker.run_once()
    first = client.get(path).json()
    assert first["previewJobId"] == jobs[0]["id"]
    original_job = client.get(prefix + "/jobs/" + jobs[0]["id"]).json()
    assert original_job["status"] == "SUCCEEDED"
    if clip_count == 3:
        assert first["status"] == "FIRST_CLIP_READY"
        assert client.get(path + "/export").status_code == 409
        assert (
            client.post(path + "/resume", json={"confirmPaid": True}).status_code == 409
        )
        updated = save_template(ids[::-1])
        assert updated["version"] == 3
        with sessions() as session, session.begin():
            session.get(GenerationBatch, batch_id).mode = "live"
        assert client.post(path + "/continue", json={}).status_code == 409
        continued = client.post(path + "/continue", json={"confirmPaid": True})
        assert continued.status_code == 200, continued.text
        assert continued.json()["counts"] == {"SUCCEEDED": 1, "PLANNED": 2}
        assert continued.json()["config"] == original_config
        assert (
            client.post(path + "/continue", json={"confirmPaid": True}).status_code
            == 409
        )
        with sessions() as session, session.begin():
            session.get(GenerationBatch, batch_id).mode = "dry-run"
        assert all(worker.run_once() for _ in range(8))
        assert client.get(prefix + "/jobs/" + jobs[0]["id"]).json() == original_job
    else:
        assert first["status"] == "SUCCEEDED"
        assert (
            client.post(path + "/continue", json={"confirmPaid": True}).status_code
            == 409
        )

    assert client.get(path).json()["status"] == "SUCCEEDED"
    completed = client.get(path + "/jobs").json()["items"]
    assert [row["id"] for row in completed] == [row["id"] for row in jobs]
    archive = client.get(path + "/export")
    assert archive.status_code == 200, archive.text
    assert archive.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(BytesIO(archive.content)) as exported:
        assert exported.namelist() == [row["identity"]["archivePath"] for row in jobs]
        assert exported.testzip() is None


def test_termination_fences_preparation_and_waits_for_unknown_submission(
    setup,
    runninghub_api,
):
    termination_api = runninghub_api
    sessions = setup["sessions"]
    batch_path = f"/v2/runninghub/batches/{setup['batch']}"
    preparing_id, unknown_id, succeeded_id, *_ = setup["jobs"]
    with sessions() as session, session.begin():
        preparing = reserve(session, preparing_id, "TEST_stop_" + setup["batch"], 5)
        reserve(session, unknown_id, "TEST_stop_" + setup["batch"], 5)
        session.get(GenerationJob, unknown_id).status = "SUBMISSION_UNKNOWN"
        session.get(GenerationJob, succeeded_id).status = "SUCCEEDED"
        session.get(GenerationJob, setup["jobs"][3]).status = "DEFERRED"

    assert termination_api.post(batch_path + "/terminate", json={}).status_code == 422
    body = {"confirmTerminate": True}
    response = termination_api.post(batch_path + "/terminate", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "TERMINATING"
    assert response.json()["counts"] == {
        "PREPARING": 1,
        "SUCCEEDED": 1,
        "SUBMISSION_UNKNOWN": 1,
        "TERMINATED": 3,
    }
    assert termination_api.post(batch_path + "/resume", json={}).status_code == 409
    assert (
        termination_api.post(f"/v2/runninghub/jobs/{unknown_id}/retry").status_code
        == 409
    )
    worker = Worker(sessions, Mock())
    worker.process(preparing)
    with sessions() as session:
        assert not session.get(GenerationAttempt, preparing).reserved
        assert session.get(GenerationBatch, setup["batch"]).status == "TERMINATING"
    resolution = termination_api.post(
        f"/v2/runninghub/jobs/{unknown_id}/resolve",
        json={"confirmedNotCreated": True, "note": "TEST_checked_platform"},
    )
    assert resolution.status_code == 200, resolution.text
    assert resolution.json()["status"] == "TERMINATED"
    assert not resolution.json()["attempts"][0]["reserved"]
    assert termination_api.post(batch_path + "/terminate", json=body).json()[
        "counts"
    ] == {"SUCCEEDED": 1, "TERMINATED": 5}
    assert termination_api.get(batch_path).json()["status"] == "TERMINATED"


@pytest.mark.parametrize("cloud_finishes", [False, True])
def test_termination_during_create_tracks_original_id_and_preserves_usage(
    setup,
    runninghub_api,
    monkeypatch,
    cloud_finishes,
):
    termination_api = runninghub_api
    key = "TEST_key_" + new_id()
    monkeypatch.setenv("RUNNINGHUB_TEST_API_KEY", key)
    monkeypatch.setattr(Worker, "_uploaded", lambda *_args: "openapi/TEST_uploaded")
    batch_path = f"/v2/runninghub/batches/{setup['batch']}"
    task_id = "9007199254740993" + str(int(cloud_finishes))
    with setup["sessions"]() as session, session.begin():
        session.get(GenerationBatch, setup["batch"]).mode = "live"

    def create(_body):
        response = termination_api.post(
            batch_path + "/terminate", json={"confirmTerminate": True}
        )
        assert response.status_code == 200, response.text
        assert response.json()["counts"] == {"SUBMITTING": 1, "TERMINATED": 5}
        return {"code": 0, "data": {"taskId": task_id, "taskStatus": "QUEUED"}}

    fake = Mock(key=key)
    fake.create.side_effect = create
    fake.query.return_value = {"status": "RUNNING", "usage": {"consumeCoins": "1.23"}}
    fake.cancel.side_effect = RemoteError(
        "UPSTREAM_CANCEL_REJECTED", receipt={"code": 807}
    )
    worker = Worker(setup["sessions"], Mock(), lambda _key: fake)
    tick(worker, setup, 2)
    assert termination_api.get(batch_path).json()["status"] == "TERMINATING"
    with setup["sessions"]() as session:
        attempt = session.scalar(
            select(GenerationAttempt).where(GenerationAttempt.task_id == task_id)
        )
        assert attempt.reserved and attempt.receipt["cancel"]["code"] == 807
        assert attempt.next_poll_at is not None

    fake.cancel.side_effect = None
    fake.cancel.return_value = {"code": 0, "data": None}
    fake.query.return_value = {"status": "SUCCESS" if cloud_finishes else "RUNNING"}
    tick(worker, setup)
    fake.create.assert_called_once()
    assert fake.cancel.call_count == (1 if cloud_finishes else 2)
    assert all(call.args == (task_id,) for call in fake.cancel.call_args_list)
    result = termination_api.get(batch_path).json()
    assert result["costs"] == {"consumeCoins": "1.23"}
    assert result["status"] == ("TERMINATING" if cloud_finishes else "TERMINATED")
    with setup["sessions"]() as session:
        attempt = session.get(GenerationAttempt, attempt.id)
        assert not attempt.reserved
        assert session.get(GenerationJob, attempt.job_id).status == (
            "DOWNLOADING" if cloud_finishes else "TERMINATED"
        )


@pytest.mark.parametrize("code", [804, 813])
def test_running_or_queued_code_without_task_id_is_not_retryable(
    setup, media_store, monkeypatch, code
):
    monkeypatch.setenv("RUNNINGHUB_TEST_API_KEY", "TEST_queued_" + new_id())
    fake = Mock()
    fake.key = "TEST_queued_key"
    fake.upload.return_value = "openapi/TEST_file"
    fake.create.return_value = {"code": code, "data": None}
    with setup["sessions"]() as session, session.begin():
        session.get(GenerationBatch, setup["batch"]).mode = "live"
    worker = Worker(setup["sessions"], media_store, lambda key: fake)
    tick(worker, setup, 2)
    with setup["sessions"]() as session:
        job = session.scalar(
            select(GenerationJob).where(
                GenerationJob.batch_id == setup["batch"],
                GenerationJob.status == "SUBMISSION_UNKNOWN",
            )
        )
        assert job and session.get(GenerationAttempt, job.current_attempt_id).reserved
    assert fake.create.call_count == 1


def test_balance_rejection_pauses_credential_until_admin_resume(
    readwrite_key, setup, media_store, monkeypatch
):
    from tts_erp_v2.middleware.auth import AuthMiddleware

    key = "TEST_balance_" + new_id()
    monkeypatch.setenv("RUNNINGHUB_TEST_API_KEY", key)
    monkeypatch.setenv("RUNNINGHUB_API_KEY", key)
    fake = Mock()
    fake.key = key
    fake.upload.return_value = "openapi/TEST_file"
    fake.create.return_value = {"code": 416, "msg": "TEST_insufficient_balance"}
    with setup["sessions"]() as session, session.begin():
        session.get(GenerationBatch, setup["batch"]).mode = "live"
    worker = Worker(setup["sessions"], media_store, lambda secret: fake)
    tick(worker, setup)
    with setup["sessions"]() as session, session.begin():
        attempt = session.scalar(
            select(GenerationAttempt)
            .join(GenerationJob, GenerationJob.id == GenerationAttempt.job_id)
            .where(GenerationJob.batch_id == setup["batch"])
        )
        assert not attempt.reserved
        assert session.get(CloudQuota, attempt.quota_id).paused_reason
        session.get(GenerationBatch, setup["batch"]).status = "ACTIVE"
        untouched = session.scalar(
            select(GenerationJob.id).where(
                GenerationJob.batch_id == setup["batch"],
                GenerationJob.status == "PLANNED",
            )
        )
        assert reserve(session, untouched, attempt.quota_id, 5) is None
        quota_id = attempt.quota_id
    app = FastAPI()
    app.include_router(api.router)
    app.add_middleware(AuthMiddleware)
    client = TestClient(app, headers={"Authorization": f"Bearer {readwrite_key}"})
    assert client.get("/v2/runninghub/config").json()["dispatchPausedReason"]
    assert client.post("/v2/runninghub/dispatch/resume", json={}).status_code == 409
    assert (
        client.post(
            "/v2/runninghub/dispatch/resume", json={"confirmPaid": True}
        ).status_code
        == 200
    )
    with setup["sessions"]() as session, session.begin():
        assert reserve(session, untouched, quota_id, 5)


@pytest.mark.parametrize("node_id", [None, "150"])
def test_ambiguous_main_candidates_fail_without_final_artifact(
    setup, media_store, monkeypatch, node_id
):
    import tts_erp_v2.runninghub.worker as worker_module

    monkeypatch.setenv("RUNNINGHUB_TEST_API_KEY", "TEST_ambiguous_" + new_id())
    fake = Mock()
    fake.key = "TEST_key"
    fake.upload.return_value = "openapi/TEST_file"
    fake.create.return_value = {
        "code": 0,
        "data": {"taskId": "TEST_ambiguous_" + new_id()},
    }
    fake.query.return_value = {
        "status": "SUCCESS",
        "results": [
            {
                "url": "https://result.example/TEST_1",
                "outputType": "mp4",
                "nodeId": node_id,
            },
            {
                "url": "https://result.example/TEST_2",
                "outputType": "mp4",
                "nodeId": node_id,
            },
        ],
    }
    monkeypatch.setattr(
        worker_module,
        "download",
        Mock(side_effect=AssertionError("ambiguous outputs must not be downloaded")),
    )
    with setup["sessions"]() as session, session.begin():
        session.get(GenerationBatch, setup["batch"]).mode = "live"
    worker = Worker(setup["sessions"], media_store, lambda key: fake)
    tick(worker, setup, 3)
    with setup["sessions"]() as session:
        job = session.scalar(
            select(GenerationJob).where(
                GenerationJob.batch_id == setup["batch"],
                GenerationJob.status == "DOWNLOAD_FAILED",
            )
        )
        assert job.error == "MAIN_VIDEO_AMBIGUOUS"
        assert not list(
            session.scalars(
                select(GenerationArtifact).where(
                    GenerationArtifact.attempt_id == job.current_attempt_id
                )
            )
        )
    assert fake.create.call_count == 1


def test_download_query_keeps_additional_usage_without_double_counting(
    setup, media_store, monkeypatch
):
    import tts_erp_v2.runninghub.worker as worker_module

    monkeypatch.setenv("RUNNINGHUB_TEST_API_KEY", "TEST_usage_refresh_" + new_id())
    fake = Mock()
    fake.key = "TEST_key"
    fake.upload.return_value = "openapi/TEST_file"
    fake.create.return_value = {
        "code": 0,
        "data": {"taskId": "TEST_usage_refresh_" + new_id()},
    }
    fake.query.side_effect = [
        {"status": "SUCCESS", "usage": {"consumeCoins": "0.10"}},
        {
            "status": "SUCCESS",
            "usage": {"consumeMoney": "0.20", "currency": "CNY"},
            "taskUsageList": [{"consumeCoins": "0.10"}],
            "results": [
                {"url": "https://result.example/TEST_main", "outputType": "mp4"}
            ],
        },
    ]
    monkeypatch.setattr(
        worker_module,
        "download",
        lambda url, target: shutil.copyfile(
            media_store.root / "TEST_reference.mp4", target
        ),
    )
    with setup["sessions"]() as session, session.begin():
        session.get(GenerationBatch, setup["batch"]).mode = "live"
    worker = Worker(setup["sessions"], media_store, lambda key: fake)
    tick(worker, setup, 3)
    with setup["sessions"]() as session:
        attempt = session.scalar(
            select(GenerationAttempt)
            .join(GenerationJob, GenerationJob.id == GenerationAttempt.job_id)
            .where(GenerationJob.batch_id == setup["batch"])
        )
        assert attempt.usage == {
            "consumeCoins": "0.10",
            "consumeMoney": "0.20",
            "currency": "CNY",
        }
        assert attempt.receipt["taskUsageList"] == [{"consumeCoins": "0.10"}]
        summary = batch_summary(session, session.get(GenerationBatch, setup["batch"]))
        assert summary["costs"] == {"consumeCoins": "0.10", "consumeMoney:CNY": "0.20"}
    assert fake.create.call_count == 1


def test_template_accepts_custom_name_and_rejects_blank_or_long_names(
    setup, runninghub_api, media_store, monkeypatch
):
    _patch_get_store(monkeypatch, media_store)
    with setup["sessions"]() as session:
        template = session.get(VideoTemplate, setup["template"])
        asset_ids = [clip["assetId"] for clip in template.clips[:2]]
    response = runninghub_api.post(
        "/v2/runninghub/templates",
        json={"humanId": setup["human"], "name": "短袖首版", "assetIds": asset_ids},
    )
    assert response.status_code == 201, response.text
    created = response.json()
    setup["extraTemplates"].append(created["id"])
    assert created["name"] == "短袖首版"
    exported = archive_path({
        "style": "STYLE",
        "skuLabel": "SKU",
        "humanName": "人物",
        "archiveTemplateName": "短袖模板 / 模板1-v1",
        "clip": 1,
    })
    assert exported == "成果/STYLE/模板短袖模板 _ 模板1-v1/人物/SKU/STYLE_SKU_人物_短袖模板 _ 模板1-v101.mp4"
    assert ".." not in exported
    for invalid in (" ", "x" * 81, ".", "..."):
        rejected = runninghub_api.post(
            "/v2/runninghub/templates",
            json={"humanId": setup["human"], "name": invalid, "assetIds": asset_ids},
        )
        assert rejected.status_code == 422, rejected.text
    with setup["sessions"]() as session:
        session.get(VideoTemplate, created["id"]).name = "."
        session.commit()
    invalid_plan = runninghub_api.post(
        "/v2/runninghub/plan",
        json={"images": [setup["image"]], "templateIds": [created["id"]]},
    )
    assert invalid_plan.status_code == 422, invalid_plan.text
    assert invalid_plan.json()["detail"] == "INVALID_EXPORT_NAME"
