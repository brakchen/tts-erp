"""Shop-scoped projections. Only the inventory outer join contributes video counts."""
from __future__ import annotations

import os
from collections import defaultdict
from datetime import date
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyDeviceBinding,
    DailyDevicePresence,
    DailyExecutorGrant,
    DailyHold,
    DailyInventoryItem,
    DailyShopRun,
    DailyVideoTask,
)

from .device_presence import presence_wire
from .domain import DailyError, identifier
from .repository import database_now
from .service import WORKFLOW_KEY, _hold_wire, _shop_aliases


def visible(db: Session, actor: str) -> set[int]:
    grant = db.get(DailyExecutorGrant, actor)
    if not grant or not grant.enabled:
        return set()
    return set(grant.shop_pks)


def bucket(task: DailyVideoTask | None) -> str:
    if task:
        if task.publish_status == "published_verified" and task.verified_at and task.platform_video_id:
            return "confirmed"
        if task.publish_status in {"published_verified", "unknown", "submitted_unconfirmed"}:
            return "pendingVerification"
    return "unsent"


def _counts(rows: list, known: bool = True) -> dict:
    if not known:
        return dict.fromkeys(("expected", "spuCount", "confirmed", "pendingVerification", "unsent", "progress"))
    counts = {"confirmed": 0, "pendingVerification": 0, "unsent": 0}
    for _, task in rows:
        counts[bucket(task)] += 1
    n = len(rows)
    return {**counts, "expected": n, "spuCount": len({i.product_id for i, _ in rows}),
            "progress": {"numerator": counts["confirmed"], "denominator": n,
                         "percent": 100 * counts["confirmed"] // n} if n else None}


def _rows(batch_id, shops):
    return select(DailyInventoryItem, DailyVideoTask).outerjoin(
        DailyVideoTask, DailyVideoTask.id == DailyInventoryItem.task_id).where(
        DailyInventoryItem.batch_id == batch_id, DailyInventoryItem.shop_pk.in_(shops)).order_by(
        DailyInventoryItem.product_order, DailyInventoryItem.video_index, DailyInventoryItem.id)


def overview(db: Session, actor: str, business_date: str | None = None, shop: int | None = None,
             exceptions: bool = False, incomplete: bool = False) -> dict:
    now = database_now(db)
    try:
        day = date.fromisoformat(business_date) if business_date else now.astimezone(
            ZoneInfo(os.getenv("DAILY_INVENTORY_TZ", "Asia/Shanghai"))).date()
    except (ValueError, KeyError) as exc:
        raise DailyError("INVALID_BUSINESS_DATE", 422) from exc
    scope = visible(db, actor)
    batch = db.scalar(select(DailyBatch).where(DailyBatch.workflow_key == WORKFLOW_KEY,
                      DailyBatch.business_date == day, DailyBatch.deleted_at.is_(None)))
    legacy = batch and batch.policy.get("executionMode") != "inventory_v2"
    if batch and not legacy:
        scope.intersection_update(batch.policy["scopeShopPks"])
    elif legacy:
        scope.intersection_update(db.scalars(select(DailyVideoTask.shop_pk).where(DailyVideoTask.batch_id == batch.id)))
    else:
        scope.intersection_update(int(k) for k in os.getenv("DAILY_INVENTORY_SHOPS", "").split(",") if k.strip().isdigit())
    if shop is not None:
        if shop not in scope:
            raise DailyError("SHOP_SCOPE_FORBIDDEN", 403)
        scope = {shop}
    batch_id = batch.id if batch else None
    aliases = _shop_aliases(db, scope)
    runs = {r.shop_pk: r for r in db.scalars(select(DailyShopRun).where(
        DailyShopRun.batch_id == batch_id, DailyShopRun.shop_pk.in_(scope)))}
    material = defaultdict(list)
    for item, task in db.execute(_rows(batch_id, scope)):
        material[item.shop_pk].append((item, task))
    live = defaultdict(dict)
    for binding, presence in db.execute(select(DailyDeviceBinding, DailyDevicePresence).outerjoin(
            DailyDevicePresence, DailyDevicePresence.device_serial == DailyDeviceBinding.device_serial).where(
            DailyDeviceBinding.shop_pk.in_(scope), DailyDeviceBinding.deleted_at.is_(None))):
        live[binding.shop_pk][binding.device_serial] = {"enabled": binding.enabled,
            "machineLabel": binding.machine_label, **presence_wire(presence, now=now)}
    holds = defaultdict(list)
    for hold, pk in db.execute(select(DailyHold, DailyAction.shop_pk).join(
            DailyAction, DailyAction.id == DailyHold.source_action_id).where(DailyHold.batch_id == batch_id,
            DailyAction.shop_pk.in_(scope), DailyHold.status != "resolved")):
        holds[pk].append(_hold_wire(hold))
    closes = defaultdict(list)
    for action in db.scalars(select(DailyAction).where(DailyAction.batch_id == batch_id,
            DailyAction.shop_pk.in_(scope), DailyAction.operation == "closeout_device")):
        closes[action.shop_pk].append(action)
    shops = []
    for pk in sorted(scope):
        row = runs.get(pk)
        scan = row.scan_state if row else ("legacy" if legacy else "not_started")
        counts = _counts(material[pk], scan == "ready")
        devices = ((row.plan_snapshot or {}).get("devices", []) if row else [])
        current = live[pk]
        working = {t.device_serial for _, t in material[pk] if t and t.publish_status in {"queued", "sending"}}
        offline = {s for s in working if not current.get(s, {}).get("online")}
        blocked = next((i.issue_code for i, _ in material[pk] if i.issue_code), None)
        reason = ("HUMAN_REQUIRED" if holds[pk] else "BINDING_CHANGED" if row and row.device_blocks
                  else "ORIGINAL_DEVICE_OFFLINE" if offline else row.block_code if row and row.block_code
                  else "SCAN_FAILED" if scan == "failed" else blocked or
                  ("PENDING_VERIFICATION" if counts["pendingVerification"] else None))
        if scan != "ready":
            state = scan
        elif not counts["expected"]:
            state = "empty"
        elif row.closed_at:
            state = "finished"
        elif not row.assigned_at:
            state = "material_blocked" if all(i.issue_code for i, _ in material[pk]) else "waiting_devices"
        elif working - offline - set(row.device_blocks):
            state = "publishing"
        else:
            state = "waiting_original_device" if working else "verifying" if counts["pendingVerification"] else "finished"
        if (exceptions and not reason) or (incomplete and counts["expected"] is not None and counts["expected"] == counts["confirmed"]):
            continue
        finished = [a for a in closes[pk] if a.finished_at]
        done = sum(all((a.result or {}).get("facts", {}).get(k) is True for k in
                       ("appClosed", "homeVisible", "screenRestored", "screenOff")) for a in finished)
        result = {"shopPk": pk, "shopName": row.shop_name if row else aliases.get(pk) or str(pk),
                  "waitingSerials": sorted(offline), "eventVersion": row.row_version if row else 0,
                  "scanState": scan, "scannedAt": row.scanned_at.isoformat() if row and row.scanned_at else None,
                  "workState": state, **counts, "hasException": bool(reason),
                  "primaryReason": {"code": reason, "label": reason} if reason else None,
                  "closeout": {"done": done, "total": len(closes[pk]), "failed": len(finished) - done},
                  "devices": {"bound": len(current), "enabled": sum(d["enabled"] for d in current.values()),
                              "online": sum(d["online"] for d in current.values()), "participating": len(devices),
                              "withWork": sum(bool(d["videos"]) for d in devices)}}
        if shop:
            from .service import list_device_bindings

            today = now.astimezone(ZoneInfo(os.getenv("DAILY_INVENTORY_TZ", "Asia/Shanghai"))).date()
            result["currentDevices"] = (list_device_bindings(db, actor, {"shopPk": pk})["items"]
                                        if day == today else [])
            result["holds"] = holds[pk]
            result["unassigned"] = sum(t is None for _, t in material[pk])
            result["deviceRuns"] = []
            for device in devices:
                serial = device["deviceSerial"]
                local = [(i, t) for i, t in material[pk] if t and t.device_serial == serial]
                accounts = [{**a, **_counts([(i, t) for i, t in local if t.snapshot["accountSlot"] == a["slot"]])}
                            for a in device["accounts"]]
                result["deviceRuns"].append({**device, "current": current.get(serial), **_counts(local), "accounts": accounts})
        shops.append(result)
    return {"businessDate": day.isoformat(), "mode": "legacy" if legacy else "inventory_v2",
            "batchId": str(batch.id) if batch and scope else None, "startState": "started" if batch and scope else "not_started",
            "startedAt": batch.policy.get("startedAt") if batch and scope else None, "updatedAt": now.isoformat(),
            "shops": shops, "knownExpected": sum(s["expected"] or 0 for s in shops),
            "unscanned": sum(s["expected"] is None for s in shops)}


def check_shop(db, actor, batch_id, shop):
    batch = db.get(DailyBatch, identifier(batch_id))
    if (not batch or shop not in visible(db, actor) or shop not in batch.policy.get("scopeShopPks", [])
            or batch.deleted_at or batch.policy.get("executionMode") != "inventory_v2"):
        raise DailyError("SHOP_SCOPE_FORBIDDEN", 403)
    return batch


def items(db, actor, batch_id, shop, *, serial=None, slot=None, product=None, category=None, cursor=None, limit=50):
    batch = check_shop(db, actor, batch_id, shop)
    if not 1 <= limit <= 200:
        raise DailyError("INVALID_LIMIT", 422)
    rows = []
    page_tasks = {}
    found = cursor is None
    for i, t in db.execute(_rows(batch.id, [shop])):
        snap = t.snapshot if t else {}
        if ((serial and (not t or t.device_serial != serial)) or (slot and snap.get("accountSlot") != slot)
                or (product and product != i.product_id) or (category and category != bucket(t))):
            continue
        if not found:
            found = str(i.id) == cursor
            continue
        rows.append({"publicationKey": str(i.id), "productId": i.product_id, "relativePath": i.relative_path,
                     "videoIndex": i.video_index, "deviceSerial": t.device_serial if t else None,
                     "expectedAccount": snap.get("expectedAccount"), "accountSlot": snap.get("accountSlot"),
                     "deviceOrder": i.device_order, "bucket": bucket(t), "issueCode": i.issue_code or (t.last_error if t else None),
                     "publishStatus": t.publish_status if t else None, "musicStatus": t.music_status if t else None,
                     "verifiedAt": t.verified_at.isoformat() if t and t.verified_at else None,
                     "evidenceRefs": [], "platformVideoId": t.platform_video_id if t else None})
        if t and t.verified_at:
            page_tasks[t.id] = rows[-1]
        if len(rows) > limit:
            break
    if not found:
        raise DailyError("INVALID_CURSOR", 422)
    if page_tasks:
        for task_id, refs in db.execute(select(DailyAction.video_task_id, DailyAction.result["verifiedRefs"]).where(
                DailyAction.batch_id == batch.id, DailyAction.shop_pk == shop,
                DailyAction.video_task_id.in_(page_tasks))):
            if refs:
                page_tasks[task_id]["evidenceRefs"] = refs
    return {"items": rows[:limit], "nextCursor": rows[limit - 1]["publicationKey"] if len(rows) > limit else None,
            "asOf": database_now(db).isoformat()}
