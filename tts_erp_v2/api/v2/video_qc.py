"""Pull-only GPU scheduling. The API never starts a local model or accepts arbitrary paths."""

from __future__ import annotations

from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import and_, case, func, select
from sqlalchemy.dialects.postgresql import insert

from tts_erp_v2.api.deps import SessionDep
from tts_erp_v2.api.v2.media._helpers import _actor, _csrf, _required_store
from tts_erp_v2.db.models.video_qc import QCJob, QCNode
from tts_erp_v2.media.domain import MAX_VIDEO_BYTES
from tts_erp_v2.media.object_store import ObjectNotFound
from tts_erp_v2.outfit_video.delivery import register_delivery
from tts_erp_v2.outfit_video.qc_bridge import (
    generated_source_urls,
    verify_generated_hash,
)
from tts_erp_v2.video_qc import contracts as c
from tts_erp_v2.video_qc import queue as q

router = APIRouter(prefix="/v2/video-qc", tags=["video-qc"])


@router.post("/heartbeat")
def heartbeat(body: c.Heartbeat, request: Request, s: SessionDep) -> dict:
    owner = q.owner(request)
    info = body.model_dump(exclude={"lease", "jobId", "nodeId", "name"})
    s.execute(
        insert(QCNode)
        .values(id=body.nodeId, owner=owner, name=body.name, info=info, seen=q.now())
        .on_conflict_do_nothing()
    )
    n = s.get(QCNode, body.nodeId, with_for_update=True)
    if not n or n.owner != owner:
        raise HTTPException(403, "节点凭据不匹配")
    n.seen = q.now()
    n.info = info
    n.name = body.name
    valid = False
    if n.enabled and body.jobId and body.lease:
        j = s.get(QCJob, body.jobId, with_for_update=True)
        if (
            j
            and j.state == "running"
            and j.node == n.id
            and j.lease == body.lease
            and j.expires
            and j.expires > q.now()
        ):
            j.expires = q.now() + q.LEASE
            valid = True
    s.commit()
    return {"enabled": n.enabled, "renewed": valid}


@router.post("/nodes/{node_id}")
def toggle(node_id: str, body: c.Toggle, request: Request, s: SessionDep) -> dict:
    _csrf(request)
    n = s.get(QCNode, node_id, with_for_update=True)
    if not n:
        raise HTTPException(404, "节点不存在")
    n.enabled = body.enabled
    s.commit()
    return {"enabled": n.enabled}


def can_use_media(request: Request) -> bool:
    pages = request.scope.get("user_pages")
    return pages is None or "page:media-assets" in pages


@router.post("/jobs")
def submit(body: c.Submit, request: Request, s: SessionDep) -> dict:
    _csrf(request)
    if not can_use_media(request):
        raise HTTPException(403, "需要资产管理权限")
    a = q.asset(s, body.videoId, "video")
    if body.referenceId:
        q.asset(s, body.referenceId, "image")
    elif body.settings.requireReference:
        raise HTTPException(422, "请选择商品图")
    if body.target and not s.get(QCNode, body.target):
        raise HTTPException(422, "节点不存在")
    s.execute(
        insert(QCJob)
        .values(
            id=body.jobId,
            name=a.filename,
            source=a.id,
            reference=body.referenceId,
            target=body.target,
            actor=_actor(request),
            settings=body.settings.model_dump(),
            state="queued",
        )
        .on_conflict_do_nothing()
    )
    j = q.get_job(s, body.jobId)
    if (j.actor, j.source, j.reference, j.target, j.settings) != (
        _actor(request),
        body.videoId,
        body.referenceId,
        body.target,
        body.settings.model_dump(),
    ):
        raise HTTPException(409, "任务 ID 冲突")
    s.commit()
    return q.summary(j)


@router.post("/claim")
def claim(body: c.Bind, request: Request, s: SessionDep) -> dict:
    n = q.access_node(s, request, body.nodeId)
    j = q.claim(s, n.id)
    data = None
    if j and j.source:
        data = q.ticket(j) | {
            "videoUrl": q.source_url(s, j.source, "video"),
            "referenceUrl": q.source_url(s, j.reference, "image")
            if j.reference
            else None,
        }
    elif j and j.generation_artifact_id:
        data = q.ticket(j) | generated_source_urls(s, j)
    s.commit()
    return {"job": data}


@router.post("/local")
def local(body: c.Local, request: Request, s: SessionDep) -> dict:
    n = q.access_node(s, request, body.nodeId)
    s.execute(
        insert(QCJob)
        .values(
            id=body.jobId,
            actor=n.id,
            target=n.id,
            name=body.name,
            settings=body.settings.model_dump(),
            state="queued",
        )
        .on_conflict_do_nothing()
    )
    j = q.get_job(s, body.jobId, lock=True)
    if (
        j.source
        or j.target != n.id
        or j.settings != body.settings.model_dump()
        or j.name != body.name
    ):
        raise HTTPException(409, "任务 ID 冲突")
    if j.state == "queued" or (
        j.state == "running" and j.expires and j.expires <= q.now()
    ):
        q.grant(j, n.id)
    s.commit()
    return q.ticket(j)


def verify(j: QCJob, result: c.QCResult) -> None:
    settings = c.Settings.model_validate(j.settings)
    if settings.requireReference and not result.hasReference:
        raise HTTPException(422, "缺少指定商品图")
    if result.final == "通过" and result.retained + 0.001 < settings.minimum:
        raise HTTPException(422, "成片不足最短时长")
    if result.initial == "可修复" and settings.autoRepair != result.rechecked:
        raise HTTPException(422, "复检状态不符合任务配置")


@router.post("/jobs/{jid}/upload")
def upload(jid: str, body: c.Finish, request: Request, s: SessionDep) -> dict:
    j = q.bound(s, request, jid, body)
    verify(j, body.result)
    verify_generated_hash(s, j, body.result.sha256)
    store = _required_store()
    urls = {"proof": store.presign_put(q.key(j, "proof.jpg"), "image/jpeg")}
    if body.result.final == "通过" and (not j.source or body.result.rechecked):
        urls["video"] = store.presign_put(q.key(j, "video.mp4"), "video/mp4")
    return urls


@router.post("/jobs/{jid}/finish")
def finish(jid: str, body: c.Finish, request: Request, s: SessionDep) -> dict:
    j = q.bound(s, request, jid, body, replay=True)
    result = body.result.model_dump()
    if j.state == "done" and j.result == result:
        return {"state": "done"}
    if j.state != "running":
        raise HTTPException(409, "任务已结束")
    verify(j, body.result)
    verify_generated_hash(s, j, body.result.sha256)
    files = [("proof.jpg", "image/jpeg", 8 * 1024 * 1024)]
    if body.result.final == "通过" and (not j.source or body.result.rechecked):
        files.append(("video.mp4", "video/mp4", MAX_VIDEO_BYTES))
    store = _required_store()
    for path, ctype, limit in files:
        try:
            m = store.stat(q.key(j, path))
        except ObjectNotFound as exc:
            raise HTTPException(409, "尚未收到文件") from exc
        if m.get("content_type") != ctype or not 0 < m["size"] <= limit:
            raise HTTPException(422, "回传文件类型或大小不合规")
    j.state = "done"
    j.result = result
    j.expires = None
    register_delivery(s, j)
    s.commit()
    return {"state": "done"}


@router.post("/jobs/{jid}/failure")
def failure(jid: str, body: c.Failure, request: Request, s: SessionDep) -> dict:
    j = q.bound(s, request, jid, body, replay=True)
    if j.state == "done":
        raise HTTPException(409, "结果已经提交")
    if j.state == "running":
        j.state = "error"
        j.result = {"error": body.message}
        j.expires = None
        s.commit()
    return {"state": j.state}


@router.post("/jobs/{jid}/review")
def review(jid: str, body: c.Review, request: Request, s: SessionDep) -> dict:
    _csrf(request)
    j = q.get_job(s, jid, lock=True)
    revision = (j.review or {}).get("revision", 0)
    if j.state != "done" or revision != body.revision:
        raise HTTPException(409, "记录已变化，请刷新后复核")
    j.review = {
        "verdict": body.verdict,
        "note": body.note,
        "actor": _actor(request),
        "time": q.now().isoformat(),
        "revision": revision + 1,
    }
    s.commit()
    return q.summary(j)


@router.get("/jobs/{jid}/preview")
def preview(jid: str, request: Request, s: SessionDep) -> dict:
    j = q.get_job(s, jid)
    store = _required_store()
    urls = {}
    if j.source and can_use_media(request):
        try:
            urls["source"] = q.source_url(s, j.source, "video")
        except HTTPException as exc:
            if exc.status_code != 422:
                raise
    if j.generation_artifact_id:
        urls["source"] = generated_source_urls(s, j)["videoUrl"]
    if j.state == "done" and j.result:
        urls["proof"] = store.presign_get(q.key(j, "proof.jpg"))[0]
        if j.result["final"] == "通过" and (not j.source or j.result["rechecked"]):
            urls["video"] = store.presign_get(q.key(j, "video.mp4"))[0]
    return urls


@router.get("/dashboard")
def dashboard(
    request: Request,
    s: SessionDep,
    state: Literal["queued", "running", "error", "done", "expired"] | None = None,
    verdict: c.Verdict | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(40, ge=1, le=100),
) -> dict:
    nodes = [
        {
            "nodeId": n.id,
            "name": n.name,
            "enabled": n.enabled,
            "online": n.seen > q.now() - timedelta(seconds=90),
            "seen": n.seen,
            "info": n.info,
        }
        for n in s.scalars(select(QCNode).order_by(QCNode.seen.desc()))
    ]
    status = case(
        (and_(QCJob.state == "running", QCJob.expires <= q.now()), "expired"),
        else_=QCJob.state,
    )
    query = select(QCJob)
    if state:
        query = query.where(status == state)
    if verdict:
        query = query.where(QCJob.result["final"].astext == verdict)
    total = s.scalar(select(func.count()).select_from(query.subquery()))
    records = s.scalars(
        query.order_by(QCJob.created_at.desc(), QCJob.id).offset(offset).limit(limit)
    )
    final = QCJob.result["final"].astext
    counts = {
        v: n
        for v, n in s.execute(
            select(final, func.count()).where(QCJob.state == "done").group_by(final)
        )
    }
    stats = {k: v for k, v in s.execute(select(status, func.count()).group_by(status))}
    truth = QCJob.review["verdict"].astext
    initial = QCJob.result["initial"].astext
    count, correct, problems, missed = s.execute(
        select(
            func.count(),
            func.count().filter(truth == initial),
            func.count().filter(truth != "通过"),
            func.count().filter(truth != "通过", initial == "通过"),
        ).where(QCJob.state == "done", QCJob.review.is_not(None))
    ).one()
    quality = {
        "count": count,
        "correct": correct,
        "problems": problems,
        "missed": missed,
        "accuracy": round(100 * correct / count, 2) if count else None,
        "missRate": round(100 * missed / problems, 2) if problems else None,
    }
    role = request.scope.get("api_key_role")
    return {
        "nodes": nodes,
        "jobs": [q.summary(j) for j in records],
        "total": total,
        "counts": counts,
        "states": stats,
        "quality": quality,
        "admin": role == "admin",
        "canReview": role in ("admin", "readwrite"),
        "canSubmit": role in ("admin", "readwrite") and can_use_media(request),
    }
