from __future__ import annotations

import hashlib
import json
import zipfile
from datetime import UTC, datetime, timedelta
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.outfit_video.fixtures import make_final_artifact
from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2.outfit_video import downloads
from tts_erp_v2.db.models.outfit_video import DriveDelivery, DriveExport
from tts_erp_v2.outfit_video.delivery import next_delivery_id
from tts_erp_v2.outfit_video.qc_bridge import enqueue_generated_artifact


class FakeContent:
    def __init__(self, content: bytes = b"TEST_video", status_code: int = 200) -> None:
        self.content = content
        self.status_code = status_code
        self.headers = {
            "Content-Length": str(len(content)),
            "Content-Range": f"bytes 0-{len(content) - 1}/10" if status_code == 206 else "",
        }

    def iter_content(self, chunk_size: int):
        yield self.content


class FakeStore:
    def fetch_artifact(self, source, path) -> None:
        path.write_bytes(b"TEST_video")


class FakeWriter:
    def __init__(self, drive: FakeDrive, file_id: str, name: str) -> None:
        self.drive = drive
        self.file_id = file_id
        self.name = name
        self.data = bytearray()
        self.sha256 = hashlib.sha256()
        self.metadata = None

    def tell(self) -> int:
        return len(self.data)

    def seekable(self) -> bool:
        return False

    def flush(self) -> None:
        pass

    def write(self, data: bytes) -> int:
        self.data.extend(data)
        self.sha256.update(data)
        return len(data)

    def close(self) -> None:
        raw = bytes(self.data)
        self.drive.uploads.append((self.file_id, self.name, raw))
        self.metadata = {
            "id": self.file_id,
            "size": str(len(raw)),
            "sha256Checksum": self.sha256.hexdigest(),
            "trashed": False,
            "capabilities": {"canDownload": True},
            "webViewLink": f"https://drive.google.com/file/d/{self.file_id}/view",
        }


class FakeDrive:
    def __init__(self, artifact_sha256: str) -> None:
        self.artifact_sha256 = artifact_sha256
        self.uploads = []
        self.range_requests = []

    def metadata(self, file_id: str) -> dict:
        return {
            "id": file_id,
            "size": "10",
            "sha256Checksum": self.artifact_sha256,
            "trashed": False,
            "capabilities": {"canDownload": True},
            "webViewLink": f"https://drive.google.com/file/d/{file_id}/view",
        }

    def open_content(self, file_id: str, range_header: str | None = None) -> FakeContent:
        self.range_requests.append(range_header)
        if range_header == "bytes=0-3":
            return FakeContent(b"TEST", 206)
        return FakeContent()

    def generate_id(self) -> str:
        return "TEST_export_" + uuid4().hex[:12]

    def open_upload(self, *, file_id: str, name: str, content_type: str) -> FakeWriter:
        return FakeWriter(self, file_id, name)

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
    app.dependency_overrides[downloads.get_object_store] = FakeStore
    return {"client": TestClient(app), "row": row, "drive": drive, "session": db_session}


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


def test_pending_delivery_is_visible_but_not_downloadable(harness) -> None:
    harness["row"].upload_state = "pending"
    harness["session"].flush()

    listed = harness["client"].get("/v2/video-generation/downloads")

    assert listed.status_code == 200
    assert listed.json()["items"][0]["downloadEligible"] is False
    assert listed.json()["items"][0]["reason"] == "DRIVE_UPLOAD_PENDING"
    assert harness["client"].get(
        f"/v2/video-generation/downloads/{harness['row'].id}/content"
    ).status_code == 404


def test_list_rechecks_drive_metadata_before_offering_download(harness) -> None:
    harness["drive"].artifact_sha256 = "0" * 64

    listed = harness["client"].get("/v2/video-generation/downloads")

    assert listed.status_code == 200
    assert listed.json()["items"][0]["downloadEligible"] is False
    assert harness["client"].get(
        f"/v2/video-generation/downloads/{harness['row'].id}/content"
    ).status_code == 409


def test_content_download_forwards_single_range(harness) -> None:
    response = harness["client"].get(
        f"/v2/video-generation/downloads/{harness['row'].id}/content",
        headers={"Range": "bytes=0-3"},
    )

    assert response.status_code == 206
    assert response.content == b"TEST"
    assert response.headers["Content-Range"] == "bytes 0-3/10"
    assert response.headers["Content-Length"] == "4"
    assert harness["drive"].range_requests == ["bytes=0-3"]


def test_export_returns_drive_links(harness) -> None:
    response = harness["client"].post(
        "/v2/video-generation/downloads/export",
        json={"requestId": "TEST_export_links", "deliveryIds": [harness["row"].id]},
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["zip"]["webViewLink"].endswith("/view")
    assert payload["manifest"]["webViewLink"].endswith("/view")


def test_pending_export_does_not_return_an_empty_success(harness) -> None:
    body = {"requestId": "TEST_export_pending", "deliveryIds": [harness["row"].id]}
    request_hash = hashlib.sha256(
        json.dumps(body, sort_keys=True).encode()
    ).hexdigest()
    harness["session"].add(
        DriveExport(
            id=body["requestId"],
            request_hash=request_hash,
            delivery_ids=body["deliveryIds"],
            state="pending",
        )
    )
    harness["session"].flush()

    response = harness["client"].post("/v2/video-generation/downloads/export", json=body)

    assert response.status_code == 409
    assert response.json()["detail"] == "DRIVE_EXPORT_IN_PROGRESS"


def test_only_expired_uploading_delivery_returns_to_the_queue(harness) -> None:
    row = harness["row"]
    row.upload_state = "uploading"
    row.expires = datetime.now(UTC) + timedelta(minutes=30)
    harness["session"].flush()

    assert next_delivery_id(harness["session"]) is None

    row.expires = datetime.now(UTC) - timedelta(seconds=1)
    harness["session"].flush()
    assert next_delivery_id(harness["session"]) == row.id
