from __future__ import annotations

import json
import zipfile
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tts_erp_v2.api.v2.outfit_video import downloads

from tests.outfit_video.fixtures import make_final_artifact
from tts_erp_v2.api.deps import get_session
from tts_erp_v2.db.models.outfit_video import DriveDelivery
from tts_erp_v2.outfit_video.qc_bridge import enqueue_generated_artifact


class FakeContent:
    def iter_content(self, chunk_size: int):
        yield b"TEST_video"


class FakeDrive:
    def __init__(self, artifact_sha256: str) -> None:
        self.artifact_sha256 = artifact_sha256
        self.uploads = []

    def metadata(self, file_id: str) -> dict:
        return {
            "id": file_id,
            "size": "10",
            "sha256Checksum": self.artifact_sha256,
            "trashed": False,
            "capabilities": {"canDownload": True},
            "webViewLink": f"https://drive.google.com/file/d/{file_id}/view",
        }

    def open_content(self, file_id: str) -> FakeContent:
        return FakeContent()

    def generate_id(self) -> str:
        return "TEST_export_" + uuid4().hex[:12]

    def upload_resumable(self, path, *, file_id: str, name: str, content_type: str) -> dict:
        data = path.read_bytes()
        self.uploads.append((file_id, name, data))
        return {
            "id": file_id,
            "size": str(len(data)),
            "sha256Checksum": self.artifact_sha256,
            "trashed": False,
            "capabilities": {"canDownload": True},
            "webViewLink": f"https://drive.google.com/file/d/{file_id}/view",
        }


def make_ready_delivery(db_session) -> DriveDelivery:
    artifact = make_final_artifact(db_session)
    qc_job = enqueue_generated_artifact(db_session, artifact.id)
    row = DriveDelivery(
        id="TEST_delivery_download",
        qc_job_id=qc_job.id,
        generation_artifact_id=artifact.id,
        kind="original",
        source_bucket=artifact.bucket,
        source_object_key=artifact.object_key,
        source_sha256=artifact.sha256,
        content_type="video/mp4",
        size_bytes=10,
        drive_file_id="TEST_drive_file",
        upload_state="ready",
        web_view_link="https://drive.google.com/file/d/TEST_drive_file/view",
    )
    db_session.add(row)
    db_session.flush()
    return row


@pytest.fixture()
def harness(db_session):
    row = make_ready_delivery(db_session)
    drive = FakeDrive(row.source_sha256)
    app = FastAPI()
    app.include_router(downloads.router)

    def override_session():
        yield db_session

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[downloads.get_drive_client] = lambda: drive
    return {"client": TestClient(app), "row": row, "drive": drive}


def test_only_verified_drive_delivery_is_downloadable(harness) -> None:
    listed = harness["client"].get("/v2/video-generation/downloads")
    assert listed.status_code == 200
    assert listed.json()["items"][0]["downloadEligible"] is True

    response = harness["client"].get(
        f"/v2/video-generation/downloads/{harness['row'].id}/content"
    )
    assert response.status_code == 200
    assert response.content == b"TEST_video"


def test_zip_export_contains_manifest_and_is_idempotent(harness) -> None:
    body = {"requestId": "TEST_export_1", "deliveryIds": [harness["row"].id]}
    response = harness["client"].post(
        "/v2/video-generation/downloads/export", json=body
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["zip"]["fileId"] and payload["manifest"]["fileId"]
    assert payload["zip"]["sha256"]

    _archive_name, archive_bytes = next(
        (name, data)
        for file_id, name, data in harness["drive"].uploads
        if name.endswith(".zip")
    )
    with zipfile.ZipFile(BytesIO(archive_bytes)) as archive:
        assert any(name.endswith("final.mp4") for name in archive.namelist())
    _manifest_name, manifest_bytes = next(
        (name, data)
        for file_id, name, data in harness["drive"].uploads
        if name.endswith(".json")
    )
    manifest = json.loads(manifest_bytes)
    assert manifest["items"][0]["qcJobId"]

    repeated = harness["client"].post(
        "/v2/video-generation/downloads/export", json=body
    )
    assert repeated.status_code == 200
    assert repeated.json()["zip"]["fileId"] == payload["zip"]["fileId"]
