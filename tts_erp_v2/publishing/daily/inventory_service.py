"""Server-owned daily scope and coordinator commands."""
from __future__ import annotations

import os
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.publishing_daily import DailyBatch, DailyExecutorGrant, DailyShopRun

from . import service
from .domain import DailyError, require_text
from .repository import advisory_lock, database_now, idempotent, queue_event


def _scope(db: Session, actor: str) -> tuple[list[int], datetime, datetime, datetime]:
    if not service.inventory_flags()[0]:
        raise DailyError("INVENTORY_DISABLED", 403)
    grant = db.get(DailyExecutorGrant, actor, populate_existing=True, with_for_update={"read": True})
    if not actor.startswith("key:") or not grant or not grant.enabled or "coordinate_daily" not in grant.operations:
        raise DailyError("COORDINATOR_REQUIRED", 403)
    try:
        configured = {int(n) for n in os.environ["DAILY_INVENTORY_SHOPS"].split(",")}
        zone = ZoneInfo(os.environ["DAILY_INVENTORY_TZ"])
        now = database_now(db).astimezone(zone)
        start = datetime.combine(now.date(), time.fromisoformat(os.environ["DAILY_INVENTORY_START"]), zone)
        stop = datetime.combine(now.date() + timedelta(days=1), time.min, zone)
        if early := os.getenv("DAILY_INVENTORY_STOP"):
            stop = datetime.combine(now.date(), time.fromisoformat(early), zone)
        if start >= stop or min(configured) <= 0:
            raise ValueError
    except (KeyError, ValueError, ZoneInfoNotFoundError) as exc:
        raise DailyError("INVENTORY_CONFIGURATION_REQUIRED", 503) from exc
    shops = sorted(configured.intersection(grant.shop_pks))
    if not shops:
        raise DailyError("EMPTY_COORDINATOR_SCOPE", 403)
    return shops, now, start, stop


def _current(db: Session, now: datetime, shops: list[int]) -> DailyBatch | None:
    rows = db.scalars(select(DailyBatch).where(DailyBatch.workflow_key == service.WORKFLOW_KEY,
                                               DailyBatch.business_date == now.date()))
    batch = None
    for row in rows:
        if row.deleted_at is not None or row.policy.get("executionMode") != "inventory_v2":
            raise DailyError("EXECUTION_MODE_CONFLICT")
        if not set(row.policy["scopeShopPks"]).issubset(shops):
            raise DailyError("EXECUTOR_SCOPE_CHANGED", 403)
        batch = row
    return batch


def _view(db: Session, batch: DailyBatch | None, shops: list[int], now: datetime,
          start: datetime, stop: datetime) -> dict:
    rows = {}
    if batch:
        shops = batch.policy["scopeShopPks"]
        start = datetime.fromisoformat(batch.policy["startAt"])
        stop = datetime.fromisoformat(batch.policy["stopAt"])
        rows = {r.shop_pk: r for r in db.scalars(select(DailyShopRun).where(DailyShopRun.batch_id == batch.id))}
    result = []
    for pk in shops:
        row = rows.get(pk)
        state = row.scan_state if row else "pending"
        action = {"pending": "scan-start", "failed": "scan-start", "scanning": "inventory", "ready": "probes"}[state]
        if not batch:
            action = "begin"
        elif row and row.assigned_at:
            action = "assigned"
        if now < start or now >= stop or (row and row.closed_at):
            action = "wait"
        result.append({"shopPk": pk, "scanState": state, "attempt": row.scan_attempt if row else 0,
                       "assignedAt": row.assigned_at.isoformat() if row and row.assigned_at else None,
                       "probeRound": row.probe_round if row else 0, "nextAction": action})
    return {"batchId": str(batch.id) if batch else None, "mode": "inventory_v2", "shops": result,
            "businessDate": now.date().isoformat(), "serverNow": now.isoformat(),
            "startAt": start.isoformat(), "stopAt": stop.isoformat()}


def day_context(db: Session, actor: str, params: dict) -> dict:
    shops, now, start, stop = _scope(db, actor)
    return _view(db, _current(db, now, shops), shops, now, start, stop)


def begin_day(db: Session, actor: str, params: dict) -> dict:
    shops, now, start, stop = _scope(db, actor)
    if set(params) != {"businessDate", "hostId", "protocolVersion", "requestId"} or params.get("protocolVersion") != 2:
        raise DailyError("INVALID_DAY_REQUEST", 422)
    host = require_text(params, "hostId")
    day = now.date().isoformat()
    if params["businessDate"] != day:
        raise DailyError("BUSINESS_DATE_CHANGED")
    advisory_lock(db, f"batch:{service.WORKFLOW_KEY}:{day}")
    batch = _current(db, now, shops)
    if batch:
        start = datetime.fromisoformat(batch.policy["startAt"])
        stop = datetime.fromisoformat(batch.policy["stopAt"])
    now = database_now(db).astimezone(now.tzinfo)
    if not start <= now < stop:
        raise DailyError("OUTSIDE_DAILY_WINDOW")

    def execute() -> dict:
        if batch:
            return {**_view(db, batch, shops, now, start, stop), "created": False}
        aliases = service._shop_aliases(db, set(shops))
        if set(aliases) != set(shops):
            raise DailyError("UNKNOWN_CONFIGURED_SHOP")
        policy = {"executionMode": "inventory_v2", "strategyVersion": "spu_phone_first_v1", "scopeShopPks": shops,
                  "startAt": start.isoformat(), "stopAt": stop.isoformat(), "configVersion": 1,
                  "hostId": host, "startedAt": now.isoformat(),
                  "exceptionPolicy": {"accounts": 3, "material": "block_spu", "binding": "block_original"}}
        created = DailyBatch(workflow_key=service.WORKFLOW_KEY, business_date=now.date(), timezone=str(now.tzinfo),
                             policy_version="v1", policy=policy, created_by=actor)
        db.add(created)
        db.flush()
        db.add_all(DailyShopRun(batch_id=created.id, shop_pk=pk, shop_name=aliases[pk] or str(pk)) for pk in shops)
        db.flush()
        queue_event(db, actor=actor, kind="batch.created", batch_id=created.id, payload={"businessDate": day})
        return {**_view(db, created, shops, now, start, stop), "created": True}

    return idempotent(db, actor, "inventory_begin", params, execute)

