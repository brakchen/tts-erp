"""Read-only UI projections; workflow permissions and totals stay server-owned."""
from __future__ import annotations

import hashlib
from pathlib import PurePosixPath

from sqlalchemy import Text, cast, func, or_, select

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyEvent,
    DailyExecutionSession,
    DailyHold,
    DailyNotification,
    DailyResourceLease,
    DailyStorePlan,
    DailyVideoTask,
)
from tts_erp_v2.publishing.daily import service
from tts_erp_v2.publishing.daily.domain import DailyError, identifier, iso

LABELS = {
    "planned": "待发布", "publishing": "发布中", "linking": "挂链中", "complete": "已完成",
    "paused": "已暂停", "awaiting_human": "等待人工处理", "acknowledged": "人工已知晓",
    "recheck_requested": "等待模型复查", "rechecking": "正在复查", "resolved": "已解除",
    "resolution_check_requested": "等待模型复查",
    "partial": "部分完成（有缺口）", "user_pause": "人工暂停",
    "submitted_unconfirmed": "已提交，待确认", "published_verified": "已核实发布",
    "failed_unsubmitted": "未提交失败", "unknown": "结果待核对", "blocked": "已阻塞",
    "not_started": "未开始", "pending": "等待处理", "linked_verified": "已核实挂链",
    "passed": "音乐检查通过", "original_retained": "保留原声", "failed": "失败",
    "idle": "空闲", "leased": "执行中", "quarantined": "隔离待核对",
    "unconfigured": "尚未配置通知", "delivered": "已送达", "sending": "发送中",
    "suppressed": "已停止发送", "retrying": "待重试", "captcha": "手机出现验证码",
    "voided": "已作废", "ACCOUNT_LOGGED_OUT": "账号已退出登录，需重新登录",
}


def label(value):
    return LABELS.get(value, value)


def now(session):
    return iso(session.scalar(select(func.clock_timestamp())))


def page(session, items, cursor=None):
    return {"items": items, "nextCursor": cursor, "serverTime": now(session)}


def rows_page(session, query, model, cursor, limit):
    if cursor:
        query = query.where(model.id > identifier(cursor, "cursor"))
    rows = list(session.scalars(query.order_by(model.id).limit(limit + 1)))
    return rows[:limit], str(rows[limit - 1].id) if len(rows) > limit else None


def batch(session, actor, batch_id):
    result = service.get_batch(session, actor, {"batchId": batch_id})
    row = session.get(DailyBatch, identifier(batch_id))
    videos = list(session.scalars(select(DailyVideoTask).where(DailyVideoTask.batch_id == row.id)))
    plans = list(session.scalars(select(DailyStorePlan).where(DailyStorePlan.batch_id == row.id)))
    closeouts = list(session.scalars(select(DailyAction).where(
        DailyAction.batch_id == row.id, DailyAction.operation == "closeout_device")))
    # Only evidence-backed completion of every physical device is closeout success.
    devices = {v.device_serial for v in videos}
    closed = {a.device_serial for a in closeouts if a.status == "settled" and
              a.result and a.result.get("outcome") == "closed_out"}
    closeout = "complete" if devices and devices <= closed else "pending"
    counts = dict(result["counts"])
    counts.update(submitted=sum(v.submitted_at is not None for v in videos),
                  musicExceptions=sum(v.music_status == "failed" for v in videos),
                  musicUnknown=sum(v.music_status == "unknown" for v in videos))
    paused = row.phase not in {"complete", "partial"} and any(h["kind"] == "user_pause" for h in result.get("holds", []))
    status = "voided" if row.deleted_at is not None else "paused" if paused else row.phase
    shops = {p.shop_pk for p in plans} | {v.shop_pk for v in videos}
    return {**result, "status": status, "statusLabel": label(status), "stageLabel": label(row.phase),
            "storeLabels": [f"店铺 {shop}" for shop in sorted(shops)],
            "timezone": row.timezone, "counts": counts,
            "closeout": {"status": closeout, "label": "收尾已核实" if closeout == "complete" else "收尾待核实"},
            "updatedAt": now(session), "nextActionAt": None}


def batches(session, actor, *, status=None, cursor=None, limit=50):
    query = select(DailyBatch).where(DailyBatch.deleted_at.is_(None))
    if status == "active":
        query = query.where(DailyBatch.phase.not_in(["complete", "partial"]))
    elif status == "paused":
        paused_ids = select(DailyVideoTask.batch_id).join(DailyHold, or_(
            DailyHold.scope_type == "global",
            (DailyHold.scope_type == "batch") & (DailyHold.scope_key == cast(DailyVideoTask.batch_id, Text)),
            (DailyHold.scope_type == "shop") & (DailyHold.scope_key == cast(DailyVideoTask.shop_pk, Text)),
            (DailyHold.scope_type == "device") & (DailyHold.scope_key == DailyVideoTask.device_serial),
        )).where(DailyHold.kind == "user_pause", DailyHold.status != "resolved")
        query = query.where(DailyBatch.id.in_(paused_ids))
    elif status in {"planned", "publishing", "linking", "complete", "partial"}:
        query = query.where(DailyBatch.phase == status)
    elif status:
        raise DailyError("INVALID_BATCH_FILTER", 422)
    rows, next_cursor = rows_page(session, query, DailyBatch, cursor, limit)
    return page(session, _batch_items(session, rows), next_cursor)


def _batch_items(session, rows):
    """List projection in a fixed number of queries.

    The per-batch detail projection loads videos, plans, closeouts and holds one
    batch at a time; on a slow control-plane link that is minutes for a full
    list. Every dependency is bulk-loaded here instead.
    """
    if not rows:
        return []
    ids = [row.id for row in rows]
    videos: dict = {}
    for batch_id, shop_pk, serial, publish, link, submitted, music in session.execute(select(
            DailyVideoTask.batch_id, DailyVideoTask.shop_pk, DailyVideoTask.device_serial,
            DailyVideoTask.publish_status, DailyVideoTask.link_status, DailyVideoTask.submitted_at,
            DailyVideoTask.music_status).where(DailyVideoTask.batch_id.in_(ids))):
        videos.setdefault(batch_id, []).append((shop_pk, serial, publish, link, submitted, music))
    plans: dict = {}
    for batch_id, plan_id, shop_pk, digest, count, revision, snapshot in session.execute(select(
            DailyStorePlan.batch_id, DailyStorePlan.id, DailyStorePlan.shop_pk,
            DailyStorePlan.manifest_hash, DailyStorePlan.original_count,
            DailyStorePlan.revision, DailyStorePlan.snapshot).where(DailyStorePlan.batch_id.in_(ids))):
        plans.setdefault(batch_id, []).append((plan_id, shop_pk, digest, count, revision, snapshot))
    closeouts: dict = {}
    for batch_id, serial, status, result in session.execute(select(
            DailyAction.batch_id, DailyAction.device_serial, DailyAction.status,
            DailyAction.result).where(
            DailyAction.batch_id.in_(ids), DailyAction.operation == "closeout_device")):
        closeouts.setdefault(batch_id, []).append((serial, status, result))
    holds = list(session.scalars(select(DailyHold).where(DailyHold.status != "resolved")))
    stamp = now(session)
    items = []
    for row in rows:
        batch_videos = videos.get(row.id, [])
        serials = {item[1] for item in batch_videos}
        shops = {str(item[0]) for item in batch_videos}
        terminal = row.phase in {"complete", "partial"}
        relevant = [h for h in holds if h.scope_type == "global" or h.batch_id == row.id
                    or (h.scope_type == "device" and h.scope_key in serials)
                    or (h.scope_type == "shop" and h.scope_key in shops)]
        if terminal:
            relevant = [h for h in relevant if h.batch_id == row.id]
        counts = {
            "planned": len(batch_videos),
            "submittedUnconfirmed": sum(1 for item in batch_videos if item[2] == "submitted_unconfirmed"),
            "publishedVerified": sum(1 for item in batch_videos if item[2] == "published_verified"),
            "linkedVerified": sum(1 for item in batch_videos if item[3] == "linked_verified"),
            "failedUnsubmitted": sum(1 for item in batch_videos if item[2] == "failed_unsubmitted"),
            "blocked": sum(1 for item in batch_videos if item[2] == "blocked" or (
                not terminal and any(h.scope_type in {"batch", "global"} or h.scope_key == item[1]
                                     or h.scope_key == str(item[0]) for h in relevant))),
            "unknown": sum(1 for item in batch_videos if item[2] == "unknown" or item[3] == "unknown"),
        }
        counts.update(submitted=sum(1 for item in batch_videos if item[4] is not None),
                      musicExceptions=sum(1 for item in batch_videos if item[5] == "failed"),
                      musicUnknown=sum(1 for item in batch_videos if item[5] == "unknown"))
        batch_plans = plans.get(row.id, [])
        closed = {serial for serial, status, result in closeouts.get(row.id, [])
                  if status == "settled" and result and result.get("outcome") == "closed_out"}
        closeout = "complete" if serials and serials <= closed else "pending"
        paused = not terminal and any(h.kind == "user_pause" for h in relevant)
        status = "voided" if row.deleted_at is not None else "paused" if paused else row.phase
        allowed = ["report"] if terminal or row.deleted_at is not None else ["report", "reconcile"] + (
            ["resume"] if any(h.kind == "user_pause" and h.batch_id == row.id for h in relevant) else [])
        items.append({
            "batchId": str(row.id), "workflowKey": row.workflow_key,
            "businessDate": row.business_date.isoformat(), "timezone": row.timezone,
            "phase": row.phase, "policyVersion": row.policy_version, "planRevision": row.revision,
            "rowVersion": row.row_version, "controlVersion": row.control_version, "counts": counts,
            "deletedAt": iso(row.deleted_at), "holds": [service._hold_wire(h) for h in relevant],
            "allowedActions": allowed,
            "storePlans": [{"planId": str(plan_id), "shopPk": shop_pk, "manifestHash": digest,
                            "originalCount": count, "revision": revision}
                           for plan_id, shop_pk, digest, count, revision, _ in batch_plans],
            "status": status, "statusLabel": label(status), "stageLabel": label(row.phase),
            "storeLabels": [str(snapshot.get("shopName") or snapshot.get("shopLabel") or f"店铺 {shop_pk}")
                            for _, shop_pk, _, _, _, snapshot in batch_plans],
            "closeout": {"status": closeout, "label": "收尾已核实" if closeout == "complete" else "收尾待核实"},
            "updatedAt": stamp, "nextActionAt": None, "serverTime": stamp,
        })
    return items


def videos(session, actor, batch_id, *, cursor=None, limit=50):
    service.get_batch(session, actor, {"batchId": batch_id})
    rows, next_cursor = rows_page(session, select(DailyVideoTask).where(
        DailyVideoTask.batch_id == identifier(batch_id)), DailyVideoTask, cursor, limit)
    return page(session, [{"videoId": str(v.id), "productId": v.product_id,
        "filename": PurePosixPath(v.snapshot.get("relativePath", "").replace("\\", "/")).name,
        "videoHash": v.video_hash, "videoPath": v.video_path, "deviceSerial": v.device_serial,
        "publicationMarker": v.publication_marker, "submittedAt": iso(v.submitted_at),
        "deviceLabel": mask(v.device_serial), "stageLabel": label(v.publish_status),
        "submissionStatusLabel": "已提交" if v.submitted_at else "尚未确认提交",
        "platformStatusLabel": label(v.publish_status), "linkStatusLabel": label(v.link_status),
        "musicStatusLabel": label(v.music_status), "reasonLabel": v.last_error,
        "lastEvidenceAt": iso(v.verified_at)} for v in rows], next_cursor)


def mask(serial):
    return "设备 …" + serial[-4:] if serial else "批次"


def hold(session, actor, incident_id):
    row = session.get(DailyHold, identifier(incident_id, "incidentId"))
    if row is None:
        raise DailyError("INCIDENT_NOT_FOUND", 404)
    notices = list(session.scalars(select(DailyNotification).where(
        DailyNotification.incident_id == row.id).order_by(DailyNotification.created_at.desc())))
    priority = {"failed": 0, "retrying": 1, "sending": 2, "pending": 3, "delivered": 4, "suppressed": 5}
    notice = min(notices, key=lambda n: priority.get(n.status, 0)) if notices else None
    status = notice.status if notice else "unconfigured"
    events = list(session.scalars(select(DailyEvent).where(DailyEvent.incident_id == row.id).order_by(DailyEvent.id)))
    def event_time(kind):
        return next((iso(e.created_at) for e in reversed(events) if e.kind == kind), None)
    allowed = []
    if row.kind == "captcha" and row.status != "resolved":
        if not row.acknowledged_by:
            allowed.append("ack")
        if row.status in {"awaiting_human", "acknowledged"}:
            allowed.append("request_recheck")
    action = session.get(DailyAction, row.source_action_id) if row.source_action_id else None
    executor = session.get(DailyExecutionSession, action.execution_session_id) if action and action.execution_session_id else None
    serial = row.scope_key.removeprefix("device:") if row.scope_type == "device" else ""
    return {"incidentId": str(row.id), "batchId": str(row.batch_id) if row.batch_id else "global",
            "rowVersion": row.version, "deviceLabel": mask(serial), "deviceSerialMasked": mask(serial),
            "reasonLabel": label(row.facts.get("reasonCode") or row.kind), "status": row.status, "statusLabel": label(row.status),
            "detectedAt": iso(row.created_at), "acknowledgedAt": event_time("human.acknowledged"),
            "recheckRequestedAt": event_time("human.recheck_requested"),
            "lastExecutorSeenAt": iso(executor.last_seen_at) if executor else None,
            "notification": {"status": status, "statusLabel": label(status),
                "lastAttemptAt": iso(notice.last_attempt_at) if notice else None,
                "nextAttemptAt": iso(notice.next_attempt_at) if notice else None,
                "lastSuccessAt": next((iso(n.delivered_at) for n in notices if n.delivered_at), None)},
            "allowedActions": allowed}


def holds(session, actor, *, status=None, cursor=None, limit=50):
    query = select(DailyHold).where(DailyHold.kind == "captcha")
    if status == "active":
        query = query.where(DailyHold.status != "resolved")
    elif status:
        query = query.where(DailyHold.status == status)
    rows, next_cursor = rows_page(session, query, DailyHold, cursor, limit)
    return page(session, [hold(session, actor, str(row.id)) for row in rows], next_cursor)


def resources(session, actor):
    rows = list(session.scalars(select(DailyResourceLease).where(
        DailyResourceLease.resource_key.like("device:%")).order_by(DailyResourceLease.resource_key)))
    if not rows:
        return page(session, [])
    # Bulk loads: one query per dependency instead of three per device. The
    # per-row shape turned a hundred phones into minutes of round trips.
    action_ids = [row.action_id for row in rows if row.action_id]
    session_ids = [row.execution_session_id for row in rows if row.execution_session_id]
    actions = {row.id: row for row in session.scalars(
        select(DailyAction).where(DailyAction.id.in_(action_ids)))} if action_ids else {}
    owners = {row.id: row for row in session.scalars(
        select(DailyExecutionSession).where(DailyExecutionSession.id.in_(session_ids)))} if session_ids else {}
    serials = [row.resource_key.removeprefix("device:") for row in rows]
    # Per-device liveness: the declared device resource on a recent execution
    # session is the only evidence a phone was seen, even while idle.
    heartbeats: dict[str, object] = {}
    for resources, seen_at in session.execute(select(
            DailyExecutionSession.resources, DailyExecutionSession.last_seen_at,
    ).where(DailyExecutionSession.last_seen_at.is_not(None)).order_by(
            DailyExecutionSession.last_seen_at.desc()).limit(500)):
        for key in resources or []:
            if isinstance(key, str) and key.startswith("device:"):
                heartbeats.setdefault(key, seen_at)
    holds = list(session.scalars(select(DailyHold).where(
        or_(DailyHold.scope_type == "global",
            DailyHold.scope_key.in_(serials + [row.resource_key for row in rows])),
        DailyHold.status != "resolved")))
    by_key = {}
    for hold in holds:
        by_key.setdefault(hold.scope_key, hold)
    global_hold = next((hold for hold in holds if hold.scope_type == "global"), None)
    items = []
    for row in rows:
        serial = row.resource_key.removeprefix("device:")
        action = actions.get(row.action_id) if row.action_id else None
        owner = owners.get(row.execution_session_id) if row.execution_session_id else None
        blocking = by_key.get(serial) or by_key.get(row.resource_key) or global_hold
        items.append({"resourceId": hashlib.sha256(row.resource_key.encode()).hexdigest()[:24],
            "label": mask(serial), "deviceSerialMasked": mask(serial), "statusLabel": label(row.state),
            "pauseReason": label(blocking.kind) if blocking else None,
            "activeTaskLabel": action.operation if action else None, "closeoutStatusLabel": "以批次收尾核验为准",
            "lastExecutorSeenAt": iso(owner.last_seen_at) if owner else None,
            "lastHeartbeatAt": iso(heartbeats.get(row.resource_key))})
    return page(session, items)


def controls(session):
    return page(session, [{"holdId": str(h.id), "scopeType": h.scope_type, "scopeKey": h.scope_key,
        "rowVersion": h.version, "status": h.status, "createdAt": iso(h.created_at),
        "allowedActions": ["resume"] if h.status != "resolved" else []}
        for h in session.scalars(select(DailyHold).where(DailyHold.kind == "user_pause",
            DailyHold.status != "resolved").order_by(DailyHold.created_at))])
