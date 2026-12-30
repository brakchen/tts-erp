from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi import HTTPException, Request
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from tts_erp_v2.api.v2.media._helpers import _required_store
from tts_erp_v2.db.models.media import MediaAsset
from tts_erp_v2.db.models.runninghub import GenerationArtifact
from tts_erp_v2.db.models.video_qc import QCJob, QCNode
from tts_erp_v2.video_qc.contracts import Token

LEASE = timedelta(seconds=180)


def now() -> datetime:
    return datetime.now(UTC)


def owner(request: Request) -> str:
    key = request.scope.get("api_key_hash")
    if request.scope.get("auth_method") != "bearer" or not key:
        raise HTTPException(403, "需要节点 API 凭据")
    return key


def access_node(s: Session, request: Request, node_id: str) -> QCNode:
    key = owner(request)
    n = s.get(QCNode, node_id, with_for_update=True)
    if not n or n.owner != key or not n.enabled:
        raise HTTPException(403, "节点尚未授权或已停用")
    return n


def get_job(s: Session, jid: str, *, lock: bool = False) -> QCJob:
    j = s.get(QCJob, jid, with_for_update=lock)
    if not j:
        raise HTTPException(404, "找不到任务")
    return j


def bound(
    s: Session, request: Request, jid: str, token: Token, *, replay: bool = False
) -> QCJob:
    access_node(s, request, token.nodeId)
    j = get_job(s, jid, lock=True)
    if j.node == token.nodeId and j.lease == token.lease:
        if j.state == "running" and j.expires and j.expires > now():
            return j
        if replay and j.state in ("done", "error"):
            return j
    raise HTTPException(409, "任务租约已失效")


def asset(s: Session, pk: int, kind: str) -> MediaAsset:
    a = s.get(MediaAsset, pk)
    if not a or a.deleted_at is not None or a.status != "ready" or a.kind != kind:
        raise HTTPException(422, "媒体不存在或尚未就绪")
    return a


def source_url(s: Session, pk: int, kind: str) -> str:
    a = asset(s, pk, kind)
    store = _required_store()
    if store.bucket() != a.bucket:
        raise HTTPException(409, "媒体存储桶已变更")
    return store.presign_get(a.object_key)[0]


def grant(j: QCJob, nid: str) -> None:
    j.attempts = (j.attempts or 0) + 1
    j.state = "running"
    j.node = nid
    j.lease = uuid4().hex
    j.expires = now() + LEASE


def claim(s: Session, nid: str) -> QCJob | None:
    # A lost claim reply can be recovered by the same node without taking a second job.
    j = s.scalar(
        select(QCJob)
        .where(
            or_(QCJob.source.is_not(None), QCJob.generation_artifact_id.is_not(None)),
            QCJob.node == nid,
            QCJob.state == "running",
            QCJob.expires > now(),
        )
        .with_for_update()
    )
    if j:
        return j
    while True:
        j = s.scalar(
            select(QCJob)
            .where(
                or_(QCJob.source.is_not(None), QCJob.generation_artifact_id.is_not(None)),
                or_(QCJob.target.is_(None), QCJob.target == nid),
                or_(
                    QCJob.state == "queued",
                    (QCJob.state == "running") & (QCJob.expires <= now()),
                ),
            )
            .order_by(QCJob.created_at, QCJob.id)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if j is None:
            return None
        if j.attempts >= 3:
            j.state = "error"
            j.result = {"error": "租约连续过期，请核对节点后重试"}
            s.flush()
            continue
        try:
            if j.source is not None:
                asset(s, j.source, "video")
            if j.reference:
                asset(s, j.reference, "image")
            if j.generation_artifact_id:
                artifact = s.get(GenerationArtifact, j.generation_artifact_id)
                if artifact is None or artifact.kind != "final":
                    raise HTTPException(422, "生成成片已不可用")
        except HTTPException:
            j.state = "error"
            j.result = {"error": "素材已不可用"}
            s.flush()
            continue
        grant(j, nid)
        return j


def ticket(j: QCJob) -> dict:
    return {"jobId": j.id, "lease": j.lease, "state": j.state, "settings": j.settings}


def key(j: QCJob, kind: str) -> str:
    return f"qc/{j.id}/{j.lease}/{kind}"


def summary(j: QCJob) -> dict:
    return {
        "jobId": j.id,
        "name": j.name,
        "videoId": j.source,
        "referenceId": j.reference,
        "target": j.target,
        "nodeId": j.node,
        "state": j.state,
        "attempts": j.attempts,
        "expired": bool(j.state == "running" and j.expires and j.expires <= now()),
        "settings": j.settings,
        "result": j.result,
        "review": j.review,
        "created": j.created_at,
        "updated": j.updated_at,
    }
