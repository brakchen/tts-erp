from __future__ import annotations

from types import SimpleNamespace

from tts_erp_v2.outfit_video.delivery import delivery_is_ready, upload_delivery

TEST_SHA256 = "0515db9085a2c90c76f797cb11eeb6b671c4cc0e63d6a447b74d993440ae0699"


def make_delivery() -> SimpleNamespace:
    return SimpleNamespace(
        id="TEST_delivery_1",
        source_bucket="TEST_generated",
        source_object_key="final.mp4",
        source_sha256=TEST_SHA256,
        content_type="video/mp4",
        size_bytes=None,
        drive_file_id=None,
        upload_state="pending",
        web_view_link=None,
        error=None,
    )


class FakeStore:
    def fetch_artifact(self, source: dict, destination) -> None:
        destination.write_bytes(b"TEST_video")


class FakeDrive:
    def __init__(self) -> None:
        self.generated_ids = []
        self.uploads = []
        self.metadata_payload = None

    def generate_id(self) -> str:
        self.generated_ids.append("TEST_drive_file")
        return "TEST_drive_file"

    def upload_resumable(self, path, *, file_id: str, name: str, content_type: str, on_chunk=None) -> dict:
        self.uploads.append({"path": path, "file_id": file_id, "name": name, "content_type": content_type})
        self.metadata_payload = {
            "id": file_id,
            "size": "10",
            "sha256Checksum": TEST_SHA256,
            "trashed": False,
            "capabilities": {"canDownload": True},
            "webViewLink": f"https://drive.google.com/file/d/{file_id}/view",
        }
        if on_chunk:
            on_chunk()
        return self.metadata_payload

    def metadata(self, file_id: str) -> dict:
        if self.metadata_payload is None:
            raise RuntimeError("DRIVE_OBJECT_UNAVAILABLE")
        return self.metadata_payload


def test_upload_uses_preassigned_id_and_marks_delivery_ready() -> None:
    delivery = make_delivery()
    drive = FakeDrive()

    result = upload_delivery(delivery, store=FakeStore(), drive=drive)

    assert drive.generated_ids == ["TEST_drive_file"]
    assert drive.uploads[0]["file_id"] == "TEST_drive_file"
    assert result.upload_state == "ready"
    assert result.web_view_link.endswith("/view")
    assert result.size_bytes == 10


def test_delivery_is_not_ready_when_drive_hash_differs() -> None:
    delivery = make_delivery()
    drive = FakeDrive()

    result = upload_delivery(delivery, store=FakeStore(), drive=drive)
    result.upload_state = "pending"
    metadata = {**drive.metadata_payload, "sha256Checksum": "0" * 64}

    assert delivery_is_ready(result, metadata) is False


def test_delivery_requires_download_capability_and_live_object() -> None:
    delivery = make_delivery()
    delivery.upload_state = "ready"
    delivery.drive_file_id = "TEST_drive_file"
    delivery.size_bytes = 10
    metadata = {
        "id": "TEST_drive_file",
        "size": "10",
        "sha256Checksum": TEST_SHA256,
        "trashed": True,
        "capabilities": {"canDownload": False},
    }

    assert delivery_is_ready(delivery, metadata) is False


def test_completed_remote_upload_is_recovered_without_uploading_twice() -> None:
    delivery = make_delivery()
    delivery.drive_file_id = "TEST_drive_file"
    drive = FakeDrive()
    drive.metadata_payload = {
        "id": "TEST_drive_file",
        "size": "10",
        "sha256Checksum": TEST_SHA256,
        "trashed": False,
        "capabilities": {"canDownload": True},
        "webViewLink": "https://drive.google.com/file/d/TEST_drive_file/view",
    }

    result = upload_delivery(delivery, store=FakeStore(), drive=drive)

    assert result.upload_state == "ready"
    assert result.size_bytes == 10
    assert drive.generated_ids == []
    assert drive.uploads == []


def test_upload_renews_the_delivery_lease_after_remote_progress() -> None:
    delivery = make_delivery()
    drive = FakeDrive()
    renewals = []

    result = upload_delivery(
        delivery, store=FakeStore(), drive=drive, renew=lambda: renewals.append("renewed")
    )

    assert result.upload_state == "ready"
    assert renewals == ["renewed"]
