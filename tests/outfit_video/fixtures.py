from __future__ import annotations

from uuid import uuid4

from sqlalchemy.orm import Session

from tts_erp_v2.db.models.runninghub import (
    CloudQuota,
    GenerationArtifact,
    GenerationAttempt,
    GenerationBatch,
    GenerationJob,
)
from tts_erp_v2.db.models.video_qc import QCNode
from tts_erp_v2.video_qc.queue import now


def make_final_artifact(session: Session) -> GenerationArtifact:
    marker = "TEST_" + uuid4().hex[:12]
    batch = GenerationBatch(
        id=marker + "_batch", request_hash=marker, mode="dry-run", config={}
    )
    job = GenerationJob(
        id=marker + "_job",
        batch_id=batch.id,
        identity=marker,
        inputs={
            "productImage": {
                "bucket": "TEST_frozen",
                "objectKey": "frozen-product.png",
                "etag": "TEST_image_etag",
            }
        },
        seed=1,
    )
    quota = CloudQuota(id=marker + "_quota", limit_count=1)
    attempt = GenerationAttempt(
        id=marker + "_attempt",
        job_id=job.id,
        number=1,
        quota_id=quota.id,
        provider_key="aigate",
        reserved=False,
    )
    artifact = GenerationArtifact(
        id=marker + "_artifact",
        attempt_id=attempt.id,
        kind="final",
        bucket="TEST_generated",
        object_key="final.mp4",
        sha256="a" * 64,
        spec={},
    )
    session.add(batch)
    session.flush()
    session.add_all([job, quota])
    session.flush()
    session.add(attempt)
    session.flush()
    session.add(artifact)
    session.flush()
    job.current_attempt_id = attempt.id
    job.status = "SUCCEEDED"
    session.flush()
    return artifact


def make_enabled_node(session: Session) -> QCNode:
    node = QCNode(
        id=uuid4().hex,
        owner="TEST_qc_owner",
        name="TEST_edge",
        enabled=True,
        info={},
        seen=now(),
    )
    session.add(node)
    session.flush()
    return node
