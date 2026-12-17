"""RunningHub 测试共享夹具：pytestmark、数据库 setup、内存存储与超时重试助手 — 由 test_runninghub.py 无损拆分而来。"""


from __future__ import annotations

import shutil
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import sessionmaker

from tests.support.runninghub_workflow import graph
from tts_erp_v2.api.v2 import runninghub as api
from tts_erp_v2.api.v2.runninghub import (
    _account_routes,
    _batch_routes,
    _output_routes,
    _runtime,
)
from tts_erp_v2.db.models.media import (
    DigitalHuman,
    DigitalHumanAsset,
    MediaAsset,
    MediaPack,
)
from tts_erp_v2.db.models.runninghub import (
    GenerationArtifact,
    GenerationAttempt,
    GenerationBatch,
    GenerationJob,
    GenerationProfile,
    VideoTemplate,
    WorkflowVersion,
    new_id,
)
from tts_erp_v2.runninghub.media import (
    sha256,
)
from tts_erp_v2.runninghub.planner import (
    build_plan,
    config_snapshot,
    create_batch,
)
from tts_erp_v2.runninghub.workflow import (
    digest,
)

pytestmark = [pytest.mark.domain_api]


def _patch_get_store(monkeypatch, store) -> None:
    """把 get_store 打到实际读取它的子模块（门面重导出不保 monkeypatch）。"""

    def fake_store():
        return store

    for module in (_runtime, _account_routes, _batch_routes, _output_routes):
        monkeypatch.setattr(module, "get_store", fake_store)


@pytest.fixture()
def setup(db_engine):
    sessions = sessionmaker(bind=db_engine, expire_on_commit=False)
    marker = "TEST_" + new_id()
    with sessions() as session, session.begin():
        version = WorkflowVersion(
            workflow_id="2111762608670990337",
            content_hash=digest({"test": marker}),
            graph=graph(),
            validation={"valid": True},
        )
        human = DigitalHuman(name=marker, status="active")
        session.add_all([version, human])
        session.flush()
        clips = []
        for index in range(6):
            asset = MediaAsset(
                kind="video",
                filename=f"{marker}_{index}.mp4",
                content_type="video/mp4",
                size_bytes=16,
                bucket="TEST_media",
                object_key=f"{marker}/{index}",
                status="ready",
            )
            session.add(asset)
            session.flush()
            session.add(DigitalHumanAsset(digital_human_id=human.id, asset_id=asset.id))
            clips.append(
                {
                    "assetId": str(asset.id),
                    "filename": asset.filename,
                    "contentType": "video/mp4",
                    "sizeBytes": 16,
                    "bucket": "TEST_media",
                    "objectKey": asset.object_key,
                    "etag": "TEST_etag",
                }
            )
        template = VideoTemplate(human_id=human.id, name="A", clips=clips)
        image = MediaAsset(
            kind="image",
            filename=marker + ".png",
            content_type="image/png",
            size_bytes=16,
            bucket="TEST_media",
            object_key=marker + "/image",
            status="ready",
        )
        session.add_all([template, image])
        session.flush()
        asset_ids = [int(clip["assetId"]) for clip in clips] + [image.id]
        profile = session.get(GenerationProfile, "default")
        created_profile = profile is None
        if profile is None:
            # A schema-only refresh can stamp a revision without its seed rows.
            profile = GenerationProfile(
                id="default", credential_ref="env:RUNNINGHUB_TEST_API_KEY"
            )
            session.add(profile)
        previous_version_id = profile.workflow_version_id
        profile.workflow_version_id = version.id
        session.flush()
        frozen = config_snapshot(profile, {})
        frozen["credentialRef"] = "env:RUNNINGHUB_TEST_API_KEY"
        batch_input = {"assetId": str(image.id), "skuId": marker, "style": marker}
        plan = build_plan(session, [batch_input], [template.id])
        for row in plan:
            row["inputs"]["image"]["etag"] = "TEST_etag"
        batch = create_batch(
            session, marker, "dry-run", frozen, plan, digest(marker), "TEST_operator"
        )
        batch.status = "ACTIVE"
        session.flush()
        job_ids = list(
            session.scalars(
                select(GenerationJob.id).where(GenerationJob.batch_id == marker)
            )
        )
        data = {
            "sessions": sessions,
            "batch": marker,
            "jobs": job_ids,
            "template": template.id,
            "human": str(human.id),
            "image": batch_input,
            "config": frozen,
            "extraBatches": [],
            "extraTemplates": [],
            "extraPacks": [],
        }
    yield data
    with sessions() as session, session.begin():
        batch_ids = [marker, *data["extraBatches"]]
        owned_jobs = select(GenerationJob.id).where(
            GenerationJob.batch_id.in_(batch_ids)
        )
        owned_attempts = select(GenerationAttempt.id).where(
            GenerationAttempt.job_id.in_(owned_jobs)
        )
        session.execute(
            delete(GenerationArtifact).where(
                GenerationArtifact.attempt_id.in_(owned_attempts)
            )
        )
        session.execute(
            delete(GenerationAttempt).where(GenerationAttempt.job_id.in_(owned_jobs))
        )
        session.execute(
            delete(GenerationJob).where(GenerationJob.batch_id.in_(batch_ids))
        )
        session.execute(
            delete(GenerationBatch).where(GenerationBatch.id.in_(batch_ids))
        )
        # These rows were committed independently of db_session's rollback.
        # Release only this fixture's exact identities before the browser suite
        # checks that it cannot expose another case's media through real APIs.
        profile = session.get(GenerationProfile, "default")
        if created_profile:
            session.delete(profile)
        else:
            profile.workflow_version_id = previous_version_id
        session.flush()
        session.execute(
            delete(VideoTemplate).where(
                VideoTemplate.id.in_([template.id, *data["extraTemplates"]])
            )
        )
        session.execute(
            delete(DigitalHumanAsset).where(
                DigitalHumanAsset.digital_human_id == human.id,
                DigitalHumanAsset.asset_id.in_(asset_ids),
            )
        )
        session.execute(delete(MediaPack).where(MediaPack.id.in_(data["extraPacks"])))
        session.execute(
            delete(DigitalHuman).where(
                DigitalHuman.id == human.id, DigitalHuman.name == marker
            )
        )
        session.execute(delete(MediaAsset).where(MediaAsset.id.in_(asset_ids)))
        session.execute(delete(WorkflowVersion).where(WorkflowVersion.id == version.id))


class MemoryStore:
    def __init__(self, root: Path):
        self.root = root

    def fetch(self, source, destination):
        if source["contentType"].startswith("video"):
            shutil.copyfile(self.root / "TEST_reference.mp4", destination)
        else:
            shutil.copyfile(self.root / "TEST_image.png", destination)
        return sha256(destination)

    def put(self, path, key):
        destination = self.root / key
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, destination)
        return {"bucket": "TEST_outputs", "objectKey": key, "sha256": sha256(path)}

    def fetch_artifact(self, artifact, destination):
        shutil.copyfile(self.root / artifact.object_key, destination)

    def freeze(self, source, key):
        return {**source, "etag": "TEST_etag_" + source["assetId"], "objectKey": key}

    def url(self, bucket, key):
        return "https://example.com/TEST.mp4"

    def presign_put(self, bucket, key):
        return f"https://example.com/{bucket}/{key}?upload=TEST"

    def stat(self, bucket, key):
        path = self.root / key
        return {"size": path.stat().st_size, "content_type": "text/vtt", "etag": "TEST"}

    def get_bytes(self, bucket, key):
        return (self.root / key).read_bytes()

    @property
    def default_expiry(self):
        return timedelta(minutes=15)


@pytest.fixture()
def memory_store(tmp_path: Path) -> MemoryStore:
    return MemoryStore(tmp_path)


@pytest.fixture()
def media_store(memory_store: MemoryStore) -> MemoryStore:
    """Opaque bytes exercise storage and orchestration without media processing."""
    (memory_store.root / "TEST_reference.mp4").write_bytes(b"TEST_original_video")
    (memory_store.root / "TEST_image.png").write_bytes(b"TEST_original_image")
    return memory_store


def tick(worker, setup, count=1):
    for _ in range(count):
        with setup["sessions"]() as session, session.begin():
            for attempt in session.scalars(
                select(GenerationAttempt)
                .join(GenerationJob, GenerationJob.id == GenerationAttempt.job_id)
                .where(GenerationJob.batch_id == setup["batch"])
            ):
                attempt.next_poll_at = None
        worker.run_once()


@pytest.fixture()
def runninghub_api(readwrite_key, monkeypatch):
    from tts_erp_v2.middleware.auth import AuthMiddleware

    app = FastAPI()
    app.include_router(api.router)
    app.add_middleware(AuthMiddleware)
    return TestClient(app, headers={"Authorization": f"Bearer {readwrite_key}"})
