from __future__ import annotations

import hashlib
from types import SimpleNamespace

from tests.outfit_video.fixtures import make_final_artifact
from tts_erp_v2.outfit_video.delivery import register_delivery
from tts_erp_v2.outfit_video.qc_bridge import enqueue_generated_artifact


class FakeResponse:
    def __init__(self, content: bytes) -> None:
        self.content = content
        self.closed = False

    def stream(self, chunk_size: int):
        yield self.content

    def close(self) -> None:
        self.closed = True

    def release_conn(self) -> None:
        pass


class FakeSdk:
    def __init__(self, content: bytes) -> None:
        self.content = content
        self.response = FakeResponse(content)
        self.requests = []

    def get_object(self, bucket: str, key: str) -> FakeResponse:
        self.requests.append((bucket, key))
        return self.response


def test_repaired_delivery_reads_the_qc_media_bucket(db_session) -> None:
    artifact = make_final_artifact(db_session)
    job = enqueue_generated_artifact(db_session, artifact.id)
    job.result = {"final": "通过", "rechecked": True}
    sdk = FakeSdk(b"TEST_repaired_video")
    store = SimpleNamespace(
        client=SimpleNamespace(_sdk=sdk),
        bucket=lambda: "TEST_media",
    )

    row = register_delivery(db_session, job, repair_store=store)

    assert row is not None
    assert row.kind == "repaired"
    assert row.source_bucket == "TEST_media"
    assert row.source_sha256 == hashlib.sha256(b"TEST_repaired_video").hexdigest()
    assert sdk.requests == [("TEST_media", f"qc/{job.id}/{job.lease}/video.mp4")]
    assert sdk.response.closed is True


def test_original_delivery_keeps_the_generation_artifact(db_session) -> None:
    artifact = make_final_artifact(db_session)
    job = enqueue_generated_artifact(db_session, artifact.id)
    job.result = {"final": "通过", "rechecked": False}

    row = register_delivery(db_session, job)

    assert row is not None
    assert row.kind == "original"
    assert row.source_bucket == artifact.bucket
    assert row.source_object_key == artifact.object_key
    assert row.source_sha256 == artifact.sha256
