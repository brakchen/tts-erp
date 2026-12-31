"""Management of durable sync requests, separate from business job health."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from tts_erp_v2.access import Role
from tts_erp_v2.api.deps import SessionDep, require_cookie_csrf, require_role_at_least
from tts_erp_v2.db.models.integration import SyncJob
from tts_erp_v2.sync_worker.registry import JOBS, JobSpec
from tts_erp_v2.sync_worker.run_status import RunStatus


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
    replay_of: int | None
    claim_id: str | None
    worker_instance: str | None
    child_pid: int | None
    heartbeat_at: datetime | None
    progress_at: datetime | None
    progress: str | None
    actions: list[Literal["cancel"]]


class RunPage(BaseModel):
    items: list[Run]
    next_cursor: int | None


class Attempt(BaseModel):
    display_status: str
    attempt: int
    status: str
    started_at: datetime
    finished_at: datetime | None
    rows_inserted: int
    rows_total: int
    rows_failed: int
    reason: str | None
    forecast_run_ids: dict[str, UUID] | None = None


class Target(BaseModel):
    target: str
    attempts: list[Attempt] = Field(default_factory=list)


class ReviewSummary(BaseModel):
    action: str
    created_at: datetime


class Detail(Run):
    reviews: list[ReviewSummary]
    recovery_action: Literal["review", "resolve", "replay"] | None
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
        replay_of=row.replay_of,
        claim_id=row.claim_id,
        worker_instance=row.worker_instance,
        child_pid=row.child_pid,
        heartbeat_at=row.heartbeat_at,
        progress_at=row.progress_at,
        progress=row.progress,
        actions=["cancel"] if row.status == RunStatus.QUEUED else [],
    )


def _row(session: Session, name: str, rid: int):
    row = session.execute(
        text("""SELECT id,job_name,source,status,queued_at,started_at,finished_at,
        replay_of,claim_id,worker_instance,child_pid,heartbeat_at,progress_at,progress,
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
        text("""SELECT id,job_name,source,status,queued_at,started_at,finished_at,
        replay_of,claim_id,worker_instance,child_pid,heartbeat_at,progress_at,progress,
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


def _forecast_ids(job: SyncJob) -> dict[str, UUID] | None:
    if job.job_name != "analytics.profit_forecast":
        return None
    extra = job.extra or {}
    hourly = extra.get("intraday")
    keys = {"daily": extra.get("run_id"), "shadow": extra.get("shadow_run_id")}
    if isinstance(hourly, dict):
        keys["intraday"] = hourly.get("run_id")
    ids = {}
    for kind, value in keys.items():
        if isinstance(value, str):
            try:
                ids[kind] = UUID(value)
            except ValueError:
                continue
    return ids


def _reason(job: SyncJob) -> str | None:
    extra = job.extra or {}
    if job.job_name == "token.refresh" and extra.get("uncertain"):
        return "授权续期结果待核查"
    if job.job_name == "after_sales.reason_alert":
        if extra.get("status") == "needs_review":
            return "送达结果待核查"
        if job.status == "skipped":
            return {
                "preview": "新版预览",
                "channel_missing": "渠道缺失",
                "config_missing": "配置缺失",
                "disabled": "规则停用",
                "busy": "评估中",
                "no_delivery": "无待发送项",
                "no_hits": "未命中",
            }.get(extra.get("reason"))
    if job.job_name == "raw.cold_archive" and job.rows_inserted and job.rows_failed:
        return "部分归档失败，原始载荷保留"
    if job.job_name == "analytics.profit_forecast" and job.status == "skipped":
        return {
            "before_slot": "尚未到预测时段",
            "slot_expired": "预测时段已过",
            "already_complete": "本时段已完成",
        }.get((job.extra or {}).get("skip_reason"))
    if job.status == "failed":
        return "执行失败，请核查业务审计"
    if job.job_name == "spu.image_mirror" and job.status == "succeeded":
        if job.rows_failed:
            return "部分图片镜像失败"
        if not job.rows_inserted:
            return "本批无镜像写入"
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
def run_detail(
    request: Request, job_name: str, run_id: RunId, session: SessionDep
) -> Detail:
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
                display_status=(
                    "partial"
                    if not shop and row.status == RunStatus.PARTIAL and (
                        job.status == "succeeded" or (
                            job_name == "raw.cold_archive" and job.rows_inserted and job.rows_failed
                        )
                    )
                    else job.status
                ),
                started_at=job.started_at,
                finished_at=job.finished_at,
                rows_inserted=job.rows_inserted,
                rows_total=job.rows_total,
                rows_failed=job.rows_failed,
                reason=_reason(job),
                forecast_run_ids=_forecast_ids(job),
            )
        )
    for item in targets.values():
        item.attempts.sort(key=lambda a: a.attempt)
    grant = request.scope.get("access_grant")
    action = None
    reviews = []
    if grant and grant.allows(Role.ADMIN):
        reviews = [
            ReviewSummary(action=r.action, created_at=r.created_at)
            for r in session.execute(
                text("""
                SELECT action,created_at FROM integration.sync_run_reviews
                WHERE run_id=:id ORDER BY created_at
            """),
                {"id": run_id},
            )
        ]
        if row.status == RunStatus.RUNNING:
            action = "review"
        elif row.status == RunStatus.NEEDS_REVIEW:
            action = "resolve"
        elif (
            row.status == RunStatus.FAILED
            and row.failures == row.target_count
            and session.scalar(
                text("""
            SELECT EXISTS(SELECT 1 FROM integration.sync_run_reviews WHERE run_id=:id AND action='failed')
               AND NOT EXISTS(SELECT 1 FROM integration.sync_runs WHERE replay_of=:id)
        """),
                {"id": run_id},
            )
        ):
            action = "replay"
    return Detail(
        **_summary(row).model_dump(),
        recovery_action=action,
        reviews=reviews,
        targets=list(targets.values()),
    )


def _actor(request: Request) -> str:
    username = request.scope.get("username")
    key = request.scope.get("api_key_hash")
    if not username and not key:
        raise HTTPException(403, "Missing operator identity")
    return f"user:{username}" if username else f"key:{str(key)[:16]}"


@router.post("/{run_id}/cancel")
def cancel_run(
    request: Request, job_name: str, run_id: RunId, body: Cancel, session: SessionDep
) -> Run:
    """只取消尚未领取的批次。重复取消保留首次操作记录。"""
    require_cookie_csrf(request)
    actor = _actor(request)
    with session.begin():
        changed = session.scalar(
            text("""UPDATE integration.sync_runs
            SET status=:cancelled,finished_at=now()
            WHERE job_name=:name AND id=:id AND status=:queued RETURNING id"""),
            {
                "name": job_name,
                "id": run_id,
                "cancelled": RunStatus.CANCELLED,
                "queued": RunStatus.QUEUED,
            },
        )
        if changed is not None:
            session.execute(
                text("""INSERT INTO integration.sync_run_cancellations(run_id,actor,reason)
                VALUES (:id,:actor,:reason)"""),
                {"id": run_id, "actor": actor, "reason": body.reason},
            )
        row = _row(session, job_name, run_id)
        if row.status != RunStatus.CANCELLED:
            raise HTTPException(409, "Only queued runs can be cancelled")
        return _summary(row)


Evidence = Annotated[str, Field(min_length=1, max_length=600)]


class RecoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    claim_id: str | None


class StopProof(RecoveryRequest):
    stop_evidence: Evidence


class Resolution(StopProof):
    outcome: Literal["succeeded", "failed", "partial"]
    failures: int = Field(ge=0, strict=True)
    audit_evidence: Evidence
    business_evidence: Evidence
    external_evidence: Evidence


class Replay(RecoveryRequest):
    reason: Evidence


def _inspect(
    session: Session,
    request: Request,
    name: str,
    rid: int,
    body: RecoveryRequest,
    expected: str,
):
    import socket
    import sys
    from pathlib import Path as FilePath

    require_role_at_least(request, "admin")
    require_cookie_csrf(request)
    if not session.scalar(
        text("SELECT pg_try_advisory_xact_lock(-CAST(:id AS bigint))"), {"id": rid}
    ):
        raise HTTPException(409, "Execution still owns the run")
    row = _row(session, name, rid)
    if row.status != expected or row.claim_id != body.claim_id:
        raise HTTPException(409, "Run state or claim changed")
    if (
        row.child_pid
        and row.worker_instance
        and row.worker_instance.rsplit(":", 2)[0] == socket.gethostname()
    ):
        if not sys.platform.startswith("linux") or not FilePath("/proc/self").exists():
            raise HTTPException(409, "Cannot verify local process state")
        if FilePath(f"/proc/{row.child_pid}").exists():
            raise HTTPException(409, "Child process still present")
    return row


def _record(
    session: Session, request: Request, row, body: RecoveryRequest, action: str
) -> None:
    session.execute(
        text("""INSERT INTO integration.sync_run_reviews
        (run_id,claim_id,actor,action,evidence)
        VALUES (:id,:claim,:actor,:action,cast(:evidence as jsonb))"""),
        {
            "id": row.id,
            "claim": row.claim_id,
            "actor": _actor(request),
            "action": action,
            "evidence": body.model_dump_json(exclude={"claim_id"}),
        },
    )


def _transition(
    session: Session,
    request: Request,
    row,
    body: StopProof,
    status: str,
    failures: int = 0,
) -> Run:
    review = status == RunStatus.NEEDS_REVIEW
    changed = session.scalar(
        text("""UPDATE integration.sync_runs
        SET status=:dest,finished_at=CASE WHEN :review THEN NULL ELSE now() END,
            successes=:ok,failures=:bad
        WHERE id=:id AND job_name=:name AND status=:expected
        AND claim_id IS NOT DISTINCT FROM :claim RETURNING id"""),
        {
            "id": row.id,
            "name": row.job_name,
            "claim": row.claim_id,
            "expected": row.status,
            "dest": status,
            "review": review,
            "ok": 0 if review or status == RunStatus.PARTIAL else row.target_count - failures,
            "bad": failures,
        },
    )
    if not changed:
        raise HTTPException(409, "Run changed during review")
    # The action confirms the audit status; evidence retains the batch outcome.
    action = "review" if review else status
    if status == RunStatus.PARTIAL:
        action = "failed" if row.job_name == "raw.cold_archive" else "succeeded"
    _record(session, request, row, body, action)
    return _summary(_row(session, row.job_name, row.id))


@router.post("/{run_id}/review")
def review_run(
    request: Request, job_name: str, run_id: RunId, body: StopProof, session: SessionDep
) -> Run:
    """管理员核实旧执行已停止后转待核查，继续阻止同名提交。"""
    with session.begin():
        row = _inspect(session, request, job_name, run_id, body, RunStatus.RUNNING)
        return _transition(session, request, row, body, RunStatus.NEEDS_REVIEW)


@router.post("/{run_id}/resolve")
def resolve_run(
    request: Request,
    job_name: str,
    run_id: RunId,
    body: Resolution,
    session: SessionDep,
) -> Run:
    """按审计、业务键和外部结果确认终态，不启动新执行。"""
    with session.begin():
        row = _inspect(session, request, job_name, run_id, body, RunStatus.NEEDS_REVIEW)
        if body.failures > row.target_count or (
            body.outcome == RunStatus.FAILED
        ) != bool(body.failures):
            raise HTTPException(422, "Outcome and failure count disagree")
        if body.outcome == RunStatus.PARTIAL:
            archive = job_name == "raw.cold_archive"
            if (not archive and job_name != "spu.image_mirror") or row.targets != [
                "system"
            ]:
                raise HTTPException(422, "Unsupported partial resolution")
            job = session.scalar(
                select(SyncJob)
                .where(
                    SyncJob.job_name == job_name,
                    SyncJob.started_at >= row.queued_at,
                    SyncJob.extra["queue_run_id"].as_string() == str(run_id),
                )
                .order_by(SyncJob.id.desc())
                .limit(1)
            )
            if not (
                job
                and job.status == ("failed" if archive else "succeeded")
                and (not archive or job.rows_inserted > 0)
                and job.finished_at
                and type(job.extra.get("queue_attempt")) is int
                and job.extra["queue_attempt"] > 0
                and 0 < job.rows_failed < job.rows_total
                and 0 <= job.rows_inserted <= job.rows_total - job.rows_failed
            ):
                raise HTTPException(409, "Missing verified partial system audit")
        if job_name == "after_sales.reason_alert":
            from tts_erp_v2.jobs.after_sales_reason_alert import reconcile_delivery

            if not reconcile_delivery(session,run_id,delivered=body.outcome==RunStatus.SUCCEEDED):
                raise HTTPException(409,"Delivery ledger requires reconciliation")
        return _transition(session, request, row, body, body.outcome, body.failures)


@router.post("/{run_id}/replay")
def replay_run(
    request: Request, job_name: str, run_id: RunId, body: Replay, session: SessionDep
) -> Run:
    """仅对已人工确认全部失败的批次单独补跑一次，重新核实目标资格。"""
    from tts_erp_v2.sync_worker.shops import _enumerate_tiktok_shops

    with session.begin():
        row = _inspect(session, request, job_name, run_id, body, RunStatus.FAILED)
        if not row.targets or row.failures != row.target_count:
            raise HTTPException(409, "Cannot replay partially completed targets")
        if JOBS[job_name].is_tiktok:
            eligible = set(_enumerate_tiktok_shops(session, strict=True))
            if (
                len(set(row.targets)) != len(row.targets)
                or not set(row.targets) <= eligible
            ):
                raise HTTPException(409, "Target eligibility changed")
        elif row.targets != ["system"]:
            raise HTTPException(409, "Invalid target snapshot")
        new_id = session.scalar(
            text("""INSERT INTO integration.sync_runs(job_name,source,targets,replay_of)
            SELECT r.job_name,'replay',r.targets,r.id FROM integration.sync_runs r
            JOIN integration.sync_run_reviews a ON a.run_id=r.id AND a.action='failed'
            AND a.claim_id IS NOT DISTINCT FROM r.claim_id
            WHERE r.id=:id AND r.job_name=:name AND r.status=:failed
            AND r.claim_id IS NOT DISTINCT FROM :claim
            ON CONFLICT DO NOTHING RETURNING id"""),
            {
                "name": job_name,
                "id": run_id,
                "claim": body.claim_id,
                "failed": RunStatus.FAILED,
            },
        )
        if new_id is None:
            raise HTTPException(409, "Not reviewed, active or already replayed")
        _record(session, request, row, body, "replay")
        return _summary(_row(session, job_name, new_id))
