from __future__ import annotations

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from tests.outfit_video.fixtures import make_enabled_node, make_final_artifact
from tts_erp_v2.db.models.video_qc import QCJob
from tts_erp_v2.outfit_video.qc_bridge import (
    enqueue_generated_artifact,
    generated_source_urls,
    verify_generated_hash,
)
from tts_erp_v2.video_qc.queue import claim


def test_final_artifact_is_enqueued_only_once(db_session) -> None:
    artifact = make_final_artifact(db_session)

    first = enqueue_generated_artifact(db_session, artifact.id)
    second = enqueue_generated_artifact(db_session, artifact.id)

    assert first.id == second.id
    assert first.generation_artifact_id == artifact.id
    count = db_session.scalar(
        select(func.count())
        .select_from(QCJob)
        .where(QCJob.generation_artifact_id == artifact.id)
    )
    assert count == 1


def test_generated_job_is_claimable_and_uses_frozen_reference(db_session) -> None:
    artifact = make_final_artifact(db_session)
    queued = enqueue_generated_artifact(db_session, artifact.id)
    node = make_enabled_node(db_session)

    claimed = claim(db_session, node.id)

    class Store:
        def url(self, bucket: str, key: str) -> str:
            return f"https://example.com/{key}?TEST=1"

    urls = generated_source_urls(db_session, queued, store=Store())

    assert claimed is not None and claimed.id == queued.id
    assert urls["videoUrl"].endswith("generated-final.mp4?TEST=1")
    assert urls["referenceUrl"].endswith("frozen-product.png?TEST=1")


def test_generated_hash_must_match_the_current_artifact(db_session) -> None:
    artifact = make_final_artifact(db_session)
    queued = enqueue_generated_artifact(db_session, artifact.id)

    verify_generated_hash(db_session, queued, "a" * 64)
    with pytest.raises(HTTPException) as error:
        verify_generated_hash(db_session, queued, "0" * 64)
    assert error.value.status_code == 409
