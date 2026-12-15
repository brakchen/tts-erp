"""Management of durable sync requests, separate from business job health."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import SessionDep, require_cookie_csrf, require_role_at_least
from tts_erp_v2.db.models.integration import SyncJob
from tts_erp_v2.sync_worker.registry import JOBS, JobSpec


def _operator(request: Request, job_name: str) -> JobSpec:
    require_role_at_least(request, "readwrite")
    spec = JOBS.get(job_name)
    if not spec or not spec.queued:
        raise HTTPException(404, "Unknown queued job")
    return spec


router = APIRouter(
    prefix="/sync-jobs/{job_name}/runs", dependencies=[Depends(_operator)]
)


RunId = Annotated[int, Path(gt=0, le=9223372036854775807)]


class Run(BaseModel):
    run_id: int
    source: str
    status: str
    queued_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    target_count: int
    successes: int
    failures: int
    actions: list[Literal["cancel"]]


class RunPage(BaseModel):
    items: list[Run]
    next_cursor: int | None


class Attempt(BaseModel):
    attempt: int
    status: str
    started_at: datetime
    finished_at: datetime | None
    rows_total: int
    rows_failed: int
    reason: str | None


class Target(BaseModel):
    target: str
    attempts: list[Attempt] = Field(default_factory=list)


class Detail(Run):
    targets: list[Target]


class Cancel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reason: str = Field(min_length=1, max_length=300)


def _summary(row) -> Run:
    return Run(
        run_id=row.id,
        source=row.source,
        status=row.status,
        queued_at=row.queued_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
        target_count=row.target_count,
        successes=row.successes,
        failures=row.failures,
        actions=["cancel"] if row.status == "queued" else [],
    )


def _row(session: Session, name: str, rid: int):
    row = session.execute(
        text("""SELECT id,source,status,queued_at,started_at,finished_at,
        successes,failures,targets,cardinality(targets) AS target_count
        FROM integration.sync_runs WHERE job_name=:name AND id=:id"""),
        {"name": name, "id": rid},
    ).one_or_none()
    if row is None:
        raise HTTPException(404, "Run not found")
    return row


@router.get("")
def list_runs(
    job_name: str,
    session: SessionDep,
    limit: int = Query(20, ge=1, le=100),
    cursor: int | None = Query(None, gt=0, le=9223372036854775807),
) -> RunPage:
    """按批次号倒序读取，下一页不重复游标所在行。"""
    rows = session.execute(
        text("""SELECT id,source,status,queued_at,started_at,finished_at,
        successes,failures,cardinality(targets) AS target_count
        FROM integration.sync_runs WHERE job_name=:name
        AND (CAST(:cursor AS bigint) IS NULL OR id<:cursor)
        ORDER BY id DESC LIMIT :size"""),
        {"name": job_name, "cursor": cursor, "size": limit + 1},
    ).all()
    return RunPage(
        items=[_summary(r) for r in rows[:limit]],
        next_cursor=rows[limit - 1].id if len(rows) > limit else None,
    )


def _reason(job: SyncJob) -> str | None:
    if job.status == "failed":
        return "执行失败，请核查业务审计"
    extra = job.extra or {}
    if job.job_name == "fx.sync":
        if extra.get("status") == "upstream_unchanged":
            return "上游汇率未变化"
        if job.status == "skipped":
            reason = str(extra.get("reason", ""))
            if "cooldown" in reason:
                return "上游冷却中"
            if "cache still fresh" in reason:
                return "缓存仍有效"
    if job.job_name == "analytics.shop_fee_rate" and extra.get("shops_upserted") == 0:
        return "本批未写入费率"
    return None


@router.get("/{run_id}")
def run_detail(job_name: str, run_id: RunId, session: SessionDep) -> Detail:
    """按快照目标列出业务尝试，只返回安全摘要。"""
    row = _row(session, job_name, run_id)
    targets = {key: Target(target=key) for key in row.targets}
    shop = JOBS[job_name].is_tiktok
    link, number = ("run_id", "attempt") if shop else ("queue_run_id", "queue_attempt")
    jobs = session.scalars(
        select(SyncJob)
        .where(
            SyncJob.job_name == job_name,
            SyncJob.started_at >= row.queued_at,
            SyncJob.extra[link].as_string() == str(run_id),
        )
        .order_by(SyncJob.id)
    )
    for job in jobs:
        extra = job.extra or {}
        target = extra.get("shop_id") if shop else "system"
        attempt = extra.get(number)
        if (
            not isinstance(target, str)
            or target not in targets
            or type(attempt) is not int
            or attempt < 1
        ):
            continue
        targets[target].attempts.append(
            Attempt(
                attempt=attempt,
                status=job.status,
                started_at=job.started_at,
                finished_at=job.finished_at,
                rows_total=job.rows_total,
                rows_failed=job.rows_failed,
                reason=_reason(job),
            )
        )
    for item in targets.values():
        item.attempts.sort(key=lambda a: a.attempt)
    return Detail(**_summary(row).model_dump(), targets=list(targets.values()))


@router.post("/{run_id}/cancel")
def cancel_run(
    request: Request, job_name: str, run_id: RunId, body: Cancel, session: SessionDep
) -> Run:
    """只取消尚未领取的批次。重复取消保留首次操作记录。"""
    require_cookie_csrf(request)
    username = request.scope.get("username")
    key = request.scope.get("api_key_hash")
    if not username and not key:
        raise HTTPException(403, "Missing operator identity")
    actor = f"user:{username}" if username else f"key:{str(key)[:16]}"
    with session.begin():
        changed = session.scalar(
            text("""UPDATE integration.sync_runs
            SET status='cancelled',finished_at=now()
            WHERE job_name=:name AND id=:id AND status='queued' RETURNING id"""),
            {"name": job_name, "id": run_id},
        )
        if changed is not None:
            session.execute(
                text("""INSERT INTO integration.sync_run_cancellations(run_id,actor,reason)
                VALUES (:id,:actor,:reason)"""),
                {"id": run_id, "actor": actor, "reason": body.reason},
            )
        row = _row(session, job_name, run_id)
        if row.status != "cancelled":
            raise HTTPException(409, "Only queued runs can be cancelled")
        return _summary(row)
