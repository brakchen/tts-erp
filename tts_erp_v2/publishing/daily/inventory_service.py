"""Server-owned daily scope and coordinator commands."""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyExecutorGrant,
    DailyInventoryItem,
    DailyShopRun,
    DailyVideoTask,
)

from . import service
from .domain import DailyError, canonical_hash, require_text
from .inventory_scan import validate_items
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
        if row.deleted_at is not None and "executionMode" not in row.policy:
            task = db.scalar(select(DailyVideoTask.id).where(DailyVideoTask.batch_id == row.id).limit(1))
            action = db.scalar(select(DailyAction.id).where(DailyAction.batch_id == row.id,
                               (DailyAction.started_at.is_not(None) | DailyAction.execution_session_id.is_not(None)
                                | DailyAction.status.not_in(["queued", "cancelled"]))).limit(1))
            if not task and not action:
                continue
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
        workers = []
        if row:
            workers = [d["deviceSerial"] for d in ((row.plan_snapshot or {}).get("devices", [])
                       if row.assigned_at else row.probe_snapshot.get("candidates", [])) if d.get("videos", 1)]
        result.append({"workers": workers, "probing": bool(row and row.probe_snapshot.get("candidates")),
                       "nextRetryAt": (row.scan_error or {}).get("nextRetryAt") if row else None, "shopPk": pk, "scanState": state, "attempt": row.scan_attempt if row else 0,
                       "rowVersion": row.row_version if row else None, "manifestHash": row.manifest_hash if row else None,
                       "assignedAt": row.assigned_at.isoformat() if row and row.assigned_at else None,
                       "probeRound": row.probe_round if row else 0, "nextAction": action})
    return {"completed": bool(batch and batch.phase == "complete"),
            "batchId": str(batch.id) if batch else None, "mode": "inventory_v2", "shops": result,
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


def locked_run(db: Session, actor: str, params: dict) -> tuple[DailyBatch, DailyShopRun, datetime]:
    shops, now, _, _ = _scope(db, actor)
    batch = _current(db, now, shops)
    pk = params.get("shopPk")
    if (not batch or str(batch.id) != params.get("batchId") or type(pk) is not int
            or pk not in batch.policy["scopeShopPks"]):
        raise DailyError("SHOP_SCOPE_FORBIDDEN", 403)
    row = db.get(DailyShopRun, (batch.id, pk), populate_existing=True, with_for_update=True)
    now = database_now(db)
    if (not row or row.closed_at or not datetime.fromisoformat(batch.policy["startAt"]) <= now
            < datetime.fromisoformat(batch.policy["stopAt"])):
        raise DailyError("OUTSIDE_DAILY_WINDOW")
    return batch, row, now


def _stats(db: Session, row: DailyShopRun) -> dict:
    counts = (None, None, None)
    if row.scan_state == "ready":
        counts = db.execute(select(func.count(), func.count(func.distinct(DailyInventoryItem.product_id)),
                                   func.count(DailyInventoryItem.issue_code)).where(
            DailyInventoryItem.batch_id == row.batch_id, DailyInventoryItem.shop_pk == row.shop_pk)).one()
    return {"scanState": row.scan_state, "state": row.scan_state, "attempt": row.scan_attempt,
            "manifestHash": row.manifest_hash, "rowVersion": row.row_version, "expected": counts[0],
            "spuCount": counts[1], "blockedVideos": counts[2],
            "nextRetryAt": (row.scan_error or {}).get("nextRetryAt")}


def _freeze(db: Session, batch: DailyBatch, row: DailyShopRun, params: dict, now: datetime) -> None:
    items = params.get("items")
    if type(params.get("schemaVersion")) is not int or params["schemaVersion"] != 1:
        raise DailyError("INVALID_MANIFEST_VERSION", 422)
    payload = {"schemaVersion": 1, "businessDate": batch.business_date.isoformat(),
               "shopPk": row.shop_pk, "items": items}
    try:
        validate_items(batch.business_date, row.shop_pk, items)
        digest = canonical_hash(payload)
    except (ValueError, TypeError, OverflowError) as exc:
        raise DailyError("INVALID_INVENTORY", 422) from exc
    if digest != params.get("manifestHash"):
        raise DailyError("INVALID_MANIFEST_HASH", 422)
    if row.scan_state == "ready":
        if digest != row.manifest_hash:
            raise DailyError("MANIFEST_FROZEN")
        return
    order = {}
    for item in items:
        product = item["productId"]
        material = {k: item[k] for k in ("caption", "sourceCaption", "captionSource", "captionSha256", "publicationMarker")}
        db.add(DailyInventoryItem(id=UUID(item["publicationKey"]), batch_id=batch.id, shop_pk=row.shop_pk,
                                  source_id=item["sourceId"], relative_path=item["relativePath"],
                                  product_id=product, product_order=order.setdefault(product, len(order) + 1),
                                  video_index=item["videoIndex"], sha256=item["sha256"], size_bytes=item["sizeBytes"],
                                  material=material, issue_code=item["issueCode"]))
    row.scan_state, row.scanned_at, row.manifest_hash, row.scan_error = "ready", now, digest, None


def _scan_command(db: Session, actor: str, params: dict, operation: str) -> dict:
    batch, row, now = locked_run(db, actor, params)
    if operation == "inventory":
        limit = int(os.getenv("DAILY_INVENTORY_MAX_BYTES", "1048576"))
        if len(json.dumps(params, ensure_ascii=False).encode()) > limit:
            raise DailyError("INVENTORY_TOO_LARGE", 413)

    def execute() -> dict:
        if row.scan_state == "ready":
            if operation == "inventory":
                _freeze(db, batch, row, params, now)
            return _stats(db, row)
        if operation == "scan_start":
            if type(params.get("expectedVersion")) is not int or params["expectedVersion"] != row.row_version:
                raise DailyError("VERSION_CONFLICT")
            batch.phase = "publishing"
            row.scan_attempt += 1
            row.scan_state, row.scan_started_at, row.scan_error = "scanning", now, None
        else:
            if (row.scan_state != "scanning" or type(params.get("attempt")) is not int
                    or row.scan_attempt != params["attempt"]):
                raise DailyError("STALE_SCAN_ATTEMPT")
            if operation == "inventory":
                _freeze(db, batch, row, params, now)
            else:
                code = require_text(params, "code", max_length=64)
                if not re.fullmatch("[A-Z][A-Z0-9_]*", code):
                    raise DailyError("INVALID_SCAN_CODE", 422)
                delay = (30, 120, 300)[min(row.scan_attempt - 1, 2)]
                retry = now + timedelta(seconds=delay)
                row.scan_state = "failed"
                row.scan_error = {"code": code, "message": "清点失败，请检查素材目录和读取权限",
                                  "nextRetryAt": retry.isoformat() if retry < datetime.fromisoformat(batch.policy["stopAt"]) else None}
        row.row_version += 1
        db.flush()
        queue_event(db, actor=actor, kind="inventory." + row.scan_state, batch_id=batch.id,
                    payload={"shopPk": row.shop_pk, "attempt": row.scan_attempt, "rowVersion": row.row_version})
        return _stats(db, row)

    return idempotent(db, actor, operation, params, execute)


def scan_start(db: Session, actor: str, params: dict) -> dict:
    return _scan_command(db, actor, params, "scan_start")


def scan_failed(db: Session, actor: str, params: dict) -> dict:
    return _scan_command(db, actor, params, "scan_failed")


def inventory(db: Session, actor: str, params: dict) -> dict:
    return _scan_command(db, actor, params, "inventory")


def open_probe(db: Session, actor: str, params: dict) -> dict:
    from .inventory_probes import open_round

    batch, row, now = locked_run(db, actor, params)
    if row.manifest_hash != params.get("manifestHash"):
        raise DailyError("MANIFEST_CHANGED")
    return idempotent(db, actor, "open_probe", params, lambda: open_round(db, batch, row, now))


def commit_plan(db: Session, actor: str, params: dict) -> dict:
    from itertools import groupby

    from tts_erp_v2.db.models.publishing_daily import DailyDeviceBinding

    from .allocation import allocate, username_key
    from .inventory_probes import eligible
    from .repository import enqueue, lock_resources

    batch, row, now = locked_run(db, actor, params)
    if row.scan_state != "ready" or row.manifest_hash != params.get("manifestHash"):
        raise DailyError("MANIFEST_CHANGED")

    def assigned() -> dict:
        return {"state": "assigned", "assignedAt": row.assigned_at.isoformat(), "planHash": row.plan_hash,
                "devices": row.plan_snapshot["devices"], "nextCheckAt": None}

    def execute() -> dict:
        if row.assigned_at:
            return assigned()
        if type(params.get("probeRound")) is not int or row.probe_round != params["probeRound"]:
            raise DailyError("STALE_PROBE")
        items = list(db.scalars(select(DailyInventoryItem).where(
            DailyInventoryItem.batch_id == batch.id, DailyInventoryItem.shop_pk == row.shop_pk
        ).order_by(DailyInventoryItem.product_order, DailyInventoryItem.video_index).with_for_update()))
        groups = [list(g) for _, g in groupby(items, key=lambda item: item.product_id)]
        groups = [g for g in groups if not any(item.issue_code for item in g)]
        if not groups:
            return {"state": "material_blocked" if items else "empty"}
        devices = eligible(db, row, now)
        if not devices:
            if devices == [] and row.probe_snapshot.get("candidates"):
                row.probe_snapshot = {**row.probe_snapshot, "candidates": []}
                row.row_version += 1
            return {"state": "probing" if devices is None else "waiting_devices",
                    "nextCheckAt": (now + timedelta(seconds=30)).isoformat()}
        lock_resources(db, ["device:" + d.serial for d in devices])
        fresh = database_now(db)
        if fresh >= datetime.fromisoformat(batch.policy["stopAt"]):
            raise DailyError("OUTSIDE_DAILY_WINDOW")
        devices = eligible(db, row, fresh)
        if not devices:
            return {"state": "waiting_devices"}
        plan = allocate(groups, devices)
        snapshots = []
        pending = []
        for device in sorted(devices, key=lambda d: (d.machine_index, d.serial)):
            binding = db.get(DailyDeviceBinding, device.serial)
            base = {"deviceSerial": device.serial, "machineIndex": device.machine_index,
                    "machineLabel": binding.machine_label, "bindingVersion": binding.version}
            queue = plan.queues[device.serial]
            accounts = []
            for slot, name in enumerate(device.accounts, 1):
                owned = [a.item for a in queue if a.slot == slot]
                accounts.append({"slot": slot, "username": name, "identity": username_key(name),
                                 "spuCount": len({v.product_id for v in owned}), "videos": len(owned)})
            snapshots.append({**base, "accounts": accounts, "videos": len(queue),
                              "spuCount": len({a.item.product_id for a in queue})})
            for a in queue:
                v = a.item
                data = {**v.material, **base, "executionMode": "inventory_v2", "businessDate": batch.business_date.isoformat(),
                        "shopPk": row.shop_pk, "publicationKey": str(v.id), "sourceId": v.source_id,
                        "relativePath": v.relative_path, "productId": v.product_id, "sha256": v.sha256,
                        "sizeBytes": v.size_bytes, "accountSlot": a.slot, "expectedAccount": a.username,
                        "deviceOrder": a.device_order}
                pending.append((v, data))
        snapshot = {"strategyVersion": batch.policy["strategyVersion"], "manifestHash": row.manifest_hash,
                    "devices": snapshots, "assignments": [[str(v.id), d["deviceSerial"], d["accountSlot"], d["deviceOrder"]]
                                                        for v, d in pending]}
        digest = canonical_hash(snapshot)
        tasks = []
        for v, data in pending:
            task = DailyVideoTask(batch_id=batch.id, shop_pk=row.shop_pk, device_serial=data["deviceSerial"],
                                  product_id=v.product_id, video_hash=v.sha256, snapshot={**data, "planHash": digest},
                                  publish_status="queued")
            db.add(task)
            tasks.append(task)
        db.flush()
        for (item, data), task in zip(pending, tasks, strict=True):
            item.task_id, item.device_order = task.id, data["deviceOrder"]
            if item.device_order == 1:
                enqueue(db, batch=batch, shop_pk=row.shop_pk, operation="publish_one", logical_key=f"publish:{task.id}:0",
                        resources=["device:" + task.device_serial], device_serial=task.device_serial,
                        video_task_id=task.id, inputs=task.snapshot)
        row.assigned_at, row.plan_hash, row.plan_snapshot = fresh, digest, snapshot
        row.row_version += 1
        batch.phase = "publishing"
        db.flush()
        queue_event(db, actor=actor, kind="plan.committed", batch_id=batch.id,
                    payload={"shopPk": row.shop_pk, "planHash": digest})
        return assigned()

    return idempotent(db, actor, "commit_plan", params, execute)
