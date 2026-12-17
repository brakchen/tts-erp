"""领取候选筛选、不可领原因判定与 claim 执行。"""


from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyDeviceBinding,
    DailyExecutionSession,
    DailyResourceLease,
)
from tts_erp_v2.publishing.daily._service_common import (
    WORKFLOW_KEY,
    _action_wire,
    _time,
)
from tts_erp_v2.publishing.daily._service_lifecycle import (
    _open_publish_window,
    _store_precondition_passed,
    advance_batch,
)
from tts_erp_v2.publishing.daily.domain import (
    LEASE_SECONDS,
    MAX_RECOVERY_ROUNDS,
    canonical_hash,
)
from tts_erp_v2.publishing.daily.repository import (
    advisory_lock,
    database_now,
    enqueue,
    execution_session,
    holds_for_action,
    idempotent,
    maintenance,
    manual_device_busy,
    queue_event,
    require_legacy,
    try_lock_device_slot,
)


def _ineligible_reason(session: Session, action: DailyAction, batch: DailyBatch, passes: dict | None = None) -> str | None:
    """Why this queued action cannot be handed to an executor, or ``None``.

    The code is returned to the claiming client so a phone that sees nothing to
    do can tell "no work" apart from "this store is blocked", without parsing
    batches or reading the database.
    """
    if "executionMode" in batch.policy:
        return "EXECUTION_MODE_CONFLICT"
    holds = holds_for_action(session, action)
    if holds:
        return "HOLD:" + ",".join(sorted({hold.kind for hold in holds}))
    if action.operation == "publish_one":
        if not _open_publish_window(session, batch):
            return "PUBLISH_WINDOW_CLOSED"
        if not _store_precondition_passed(session, batch, action.shop_pk, passes,
                                           serial=action.device_serial):
            return "STORE_PRECONDITION_NOT_PASSED"
    return None


def _resource_states(session: Session, keys: list[str]) -> dict[str, str]:
    rows = session.execute(select(DailyResourceLease.resource_key, DailyResourceLease.state).where(
        DailyResourceLease.resource_key.in_(keys))).all()
    return {key: state for key, state in rows}


def _claim_candidate(session: Session, owner: DailyExecutionSession, action: DailyAction,
                     batch: DailyBatch, now) -> bool:
    """Lease one action and its resources optimistically.

    A lost race leaves no trace: the savepoint rolls back both the action and
    any resource rows already taken, and PostgreSQL releases advisory locks
    acquired after it. Callers move on to the next candidate.
    """
    if any(key.startswith("device:") and (not try_lock_device_slot(session, key.removeprefix("device:"))
           or maintenance(session, key.removeprefix("device:")))
           for key in action.resources):
        return False
    input_value, input_hash = action.input, action.input_hash
    if action.operation == "verify_human_resolution":
        # The incident's prior executor released with positive no-in-flight
        # evidence (or an operator reconciled it). Observation only; the hold
        # is not cleared by claiming it.
        input_value = {**action.input, "noInFlight": True}
        input_hash = canonical_hash(input_value)
    savepoint = session.begin_nested()
    try:
        # A phone or account that was never leased has no resource row yet; the
        # conditional update below would then match nothing and look like a lost
        # race forever. Create the idle row first, exactly like lock_resources.
        for key in sorted(set(action.resources)):
            session.execute(pg_insert(DailyResourceLease).values(
                resource_key=key, state="idle",
            ).on_conflict_do_nothing())
        taken = session.execute(
            update(DailyAction)
            .where(DailyAction.id == action.id, DailyAction.status == "queued")
            .values(status="leased", execution_session_id=owner.id,
                    owner_generation=DailyAction.owner_generation + 1,
                    control_version=batch.control_version,
                    lease_expires_at=now + timedelta(seconds=LEASE_SECONDS),
                    started_at=now, input=input_value, input_hash=input_hash)
        ).rowcount
        if taken != 1:
            savepoint.rollback()
            return False
        for key in sorted(set(action.resources)):
            changed = session.execute(
                update(DailyResourceLease)
                .where(DailyResourceLease.resource_key == key, DailyResourceLease.state == "idle")
                .values(state="leased", action_id=action.id, execution_session_id=owner.id,
                        lease_expires_at=now + timedelta(seconds=LEASE_SECONDS))
            ).rowcount
            if changed != 1:
                savepoint.rollback()
                return False
    except IntegrityError:
        # uq_daily_session_active_slot: this session already holds an action.
        savepoint.rollback()
        return False
    savepoint.commit()
    session.refresh(action)
    return True


def _eligible(session: Session, action: DailyAction, batch: DailyBatch) -> bool:
    return _ineligible_reason(session, action, batch) is None


_REASON_PRIORITY = (
    "RESOURCE_QUARANTINED", "STORE_PRECONDITION_NOT_PASSED", "MANUAL_DEVICE_BUSY",
    "PUBLISH_WINDOW_CLOSED", "RESOURCE_BUSY",
)


# Bounded optimistic scan: losers of a race move on instead of retrying the
# same row, so one poll never walks a whole day's queue.
CLAIM_CANDIDATE_LIMIT = 32


def _top_reason(entries: list[dict]) -> str:
    codes = [entry["code"] for entry in entries]
    hold = next((code for code in codes if code.startswith("HOLD:")), None)
    if hold is not None:
        return hold
    return next((code for code in _REASON_PRIORITY if code in codes), codes[0])


def _ensure_device_work(session: Session, owner: DailyExecutionSession, now) -> None:
    """Create this phone's day work on demand: precheck, then one publish run.

    The server does not know what materials exist. It only decides whether this
    bound phone may run today, and how many times a failed run may be retried.
    """
    day = now.astimezone(ZoneInfo("Asia/Shanghai")).date()
    for resource in owner.resources:
        if not resource.startswith("device:"):
            continue
        serial = resource.removeprefix("device:")
        binding = session.get(DailyDeviceBinding, serial)
        if (binding is None or binding.deleted_at is not None or not binding.enabled
                or binding.shop_pk not in owner.shop_pks):
            continue
        batch = session.scalar(select(DailyBatch).where(
            DailyBatch.workflow_key == WORKFLOW_KEY, DailyBatch.business_date == day,
            DailyBatch.deleted_at.is_(None),
        ))
        # The runner announces the day itself; an absent or legacy batch is not
        # turned into self-reported work from here.
        if batch is None or "executionMode" in batch.policy or batch.policy.get("selfReported") is not True:
            continue
        if batch.phase == "complete" or batch.deleted_at is not None:
            continue
        if not _open_publish_window(session, batch):
            continue
        actions = list(session.scalars(select(DailyAction).where(
            DailyAction.batch_id == batch.id, DailyAction.device_serial == serial,
        )))
        prechecks = [a for a in actions if a.operation == "precheck_device"]
        if not prechecks:
            enqueue(session, batch=batch, operation="precheck_device",
                    logical_key=f"precheck:{batch.id}:{serial}", shop_pk=binding.shop_pk,
                    device_serial=serial, resources=[f"device:{serial}"],
                    inputs={"deviceSerial": serial})
            continue
        if not any(a.status == "settled" and a.result
                   and a.result.get("outcome") == "precheck_passed" for a in prechecks):
            continue
        runs = [a for a in actions if a.operation == "publish_device"]
        if any(a.status in {"queued", "leased", "blocked", "orphaned"} for a in runs):
            continue
        settled = [a for a in runs if a.status == "settled"]
        unresolved = any(
            (a.result or {}).get("outcome") == "unknown"
            or int((a.result or {}).get("facts", {}).get(key) or 0)
            for a in settled for key in ("failed", "unknown")
        )
        if settled and not unresolved:
            continue
        if len(runs) >= MAX_RECOVERY_ROUNDS + 1:
            continue
        enqueue(session, batch=batch, operation="publish_device",
                logical_key=f"publish_device:{batch.id}:{serial}:{len(runs) + 1}",
                shop_pk=binding.shop_pk, device_serial=serial, resources=[f"device:{serial}"],
                inputs={"deviceSerial": serial, "shopPk": binding.shop_pk,
                        "businessDate": batch.business_date.isoformat()})
    session.flush()


def claim_work(session: Session, actor: str, params: dict) -> dict:
    from . import dispatch_v2

    if dispatch_v2.is_v2(session, params):
        return dispatch_v2.claim(session, actor, params)
    owner = execution_session(session, actor, params)

    def execute() -> dict:
        # Serializes two slots/requests for this execution session only.
        advisory_lock(session, f"session:{owner.id}")
        # A fresh, authenticated poll is activity even when no work is eligible.
        # Replaying a cached request does not manufacture a new last-seen time.
        owner.last_seen_at = database_now(session)
        own = session.scalar(select(DailyAction).where(DailyAction.execution_session_id == owner.id, DailyAction.status.in_(["leased"])))
        if own is not None and own.lease_expires_at and own.lease_expires_at > database_now(session):
            batch = session.get(DailyBatch, own.batch_id)
            assert batch is not None
            require_legacy(batch)
            return {"status": "action", "action": _action_wire(own, batch), **_time(session)}

        blocked: list[dict] = []
        seen: set[tuple] = set()
        precheck_passes: dict[tuple, bool] = {}

        def record(code: str, action: DailyAction) -> None:
            key = (code, str(action.batch_id), action.shop_pk, action.device_serial)
            if key in seen:
                return
            seen.add(key)
            blocked.append({"code": code, "operation": action.operation,
                            "batchId": str(action.batch_id), "shopPk": action.shop_pk,
                            "deviceSerial": action.device_serial})

        # One query, no batch sweep, no blanket resource lock: candidates are
        # limited to this executor's shops and resources. Contention between
        # phones surfaces only as a lost conditional update on the same row.
        now = database_now(session)
        _ensure_device_work(session, owner, now)
        candidates = list(session.scalars(select(DailyAction).join(
            DailyBatch, DailyBatch.id == DailyAction.batch_id,
        ).where(
            DailyAction.status == "queued",
            # A human recheck is a read-only observation of one hold; it must
            # stay claimable even when the hold's batch was voided afterwards.
            or_(
                and_(DailyBatch.deleted_at.is_(None),
                     DailyBatch.phase != "complete"),
                DailyAction.operation == "verify_human_resolution",
            ),
            DailyAction.shop_pk.in_(owner.shop_pks),
            DailyAction.operation.in_(owner.operations),
            DailyAction.resources.contained_by(owner.resources),
        ).order_by(DailyAction.created_at, DailyAction.id).limit(CLAIM_CANDIDATE_LIMIT)))
        candidates.sort(key=lambda a: 0 if a.operation == "verify_human_resolution" else 1)
        contended = False
        blocked_batches: list = []
        for action in candidates:
            batch = session.get(DailyBatch, action.batch_id)
            assert batch is not None
            if batch.id not in blocked_batches:
                blocked_batches.append(batch.id)
            reason = _ineligible_reason(session, action, batch, precheck_passes)
            if reason is not None:
                record(reason, action)
                continue
            states = _resource_states(session, action.resources)
            busy = next(((key, state) for key, state in states.items() if state != "idle"), None)
            if busy is not None:
                record("RESOURCE_QUARANTINED" if busy[1] == "quarantined" else "RESOURCE_BUSY", action)
                continue
            if any(manual_device_busy(session, key.removeprefix("device:")) for key in action.resources if key.startswith("device:")):
                record("MANUAL_DEVICE_BUSY", action)
                continue
            if not _claim_candidate(session, owner, action, batch, now):
                # Another phone won this row or its resources; try the next.
                contended = True
                continue
            queue_event(session, actor=actor, kind="action.claimed", batch_id=batch.id,
                        action_id=action.id, payload={"ownerGeneration": action.owner_generation})
            session.flush()
            return {"status": "action", "action": _action_wire(action, batch), **_time(session)}

        # Nothing handed out: settle expired leases so a dead executor's phone is
        # quarantined instead of sitting leased forever. Bounded to the batches
        # this session covers, and skipped when another session is advancing.
        scoped = list(session.scalars(select(DailyBatch.id).where(
            DailyBatch.phase != "complete",
            DailyBatch.deleted_at.is_(None),
        ).order_by(DailyBatch.business_date.desc(), DailyBatch.id.desc()).limit(3)))
        expired = None
        if blocked_batches or scoped:
            expired = session.scalar(select(DailyAction.batch_id).where(
                DailyAction.batch_id.in_(blocked_batches or scoped),
                DailyAction.status.in_(["leased"]),
                DailyAction.lease_expires_at <= now,
            ).limit(1))
        # Advance the batches this poll actually looked at; an arbitrary older
        # batch in the same shops must not be advanced instead of a blocked one.
        targets = [expired] if expired else blocked_batches[:2] or scoped[:1]
        for batch_id in targets:
            advance_batch(session, batch_id, wait=False)
        if contended:
            return {"status": "wait", "reason": "CLAIM_CONTENTION", "retryAfterSeconds": 1, **_time(session)}
        if blocked:
            # Status stays "wait": nothing can be handed out either way. The
            # extra fields tell an idle phone *why*, without turning a normal
            # "someone else is using this device" into a blocking incident.
            return {"status": "wait", "reason": _top_reason(blocked), "blocked": blocked[:20], "retryAfterSeconds": 60, **_time(session)}
        return {"status": "wait", "reason": "NO_ELIGIBLE_WORK", "retryAfterSeconds": 30, **_time(session)}

    return idempotent(session, actor, "claim_work", params, execute)
