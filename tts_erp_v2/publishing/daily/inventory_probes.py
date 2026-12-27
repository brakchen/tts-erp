"""Round-local eligibility. Presence never replaces a resource lease."""
from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyDeviceBinding,
    DailyDeviceControlLease,
    DailyExecutorGrant,
    DailyInventoryItem,
    DailyResourceLease,
    DailyShopRun,
)

from .allocation import Device, username_key
from .domain import DailyError
from .repository import enqueue, holds_for_action, manual_task_busy


def inventory_presence(db: Session, bindings: list[DailyDeviceBinding], now: datetime) -> dict[str, bool]:
    """Only consume scoped connectivity, never expose agent identity or inherit remote permissions."""
    from tts_erp_v2.db.models.device_agents import DeviceAgentShop
    from tts_erp_v2.db.models.device_routes import DeviceRoute
    from tts_erp_v2.device_agents.readiness import binding_status

    states = binding_status(db, bindings, now, True)
    # A remote connection does not grant an executor access to another shop.
    scoped = set(db.scalars(
        select(DeviceRoute.device_serial)
        .join(DailyDeviceBinding, DailyDeviceBinding.device_serial == DeviceRoute.device_serial)
        .join(DeviceAgentShop, (DeviceAgentShop.agent_id == DeviceRoute.agent_id)
              & (DeviceAgentShop.shop_pk == DailyDeviceBinding.shop_pk))
        .where(DeviceRoute.device_serial.in_(list(states)), DailyDeviceBinding.enabled.is_(True),
               DailyDeviceBinding.deleted_at.is_(None))
    )) if states else set()
    return {serial: bool((item["transport"] == "legacy" or serial in scoped)
                         and item["online"] and item.get("lastSeenAt")
                         and datetime.fromisoformat(item["lastSeenAt"]) <= now
                         and item.get("routeState") in {"legacy", "active"}
                         and item.get("controlReason") not in {"ROUTE_PENDING", "ROUTE_CONFLICT"})
            for serial, item in states.items()}


def candidates(db: Session, row: DailyShopRun, now: datetime) -> tuple[dict, dict]:
    bindings = list(db.scalars(select(DailyDeviceBinding).where(DailyDeviceBinding.shop_pk == row.shop_pk,
                          DailyDeviceBinding.deleted_at.is_(None)).order_by(DailyDeviceBinding.device_serial)
                          .with_for_update().execution_options(populate_existing=True)))
    online = inventory_presence(db, bindings, now)
    grants = list(db.scalars(select(DailyExecutorGrant).where(DailyExecutorGrant.enabled.is_(True))))
    taken = {d["deviceSerial"] for plan in db.scalars(select(DailyShopRun.plan_snapshot).where(
        DailyShopRun.batch_id == row.batch_id, DailyShopRun.shop_pk != row.shop_pk,
        DailyShopRun.assigned_at.is_not(None))) for d in plan["devices"]}
    accepted, excluded = {}, {}
    for binding in bindings:
        serial = binding.device_serial
        resource = "device:" + serial
        control = db.get(DailyDeviceControlLease, serial, populate_existing=True)
        lease = db.get(DailyResourceLease, resource, populate_existing=True)
        probe = DailyAction(batch_id=row.batch_id, shop_pk=row.shop_pk, device_serial=serial, operation="precheck_device")
        if not binding.enabled:
            reason = "DISABLED"
        elif serial in taken or serial in row.device_blocks:
            reason = "BINDING_BLOCKED"
        elif not online[serial]:
            reason = "OFFLINE"
        elif not any(row.shop_pk in g.shop_pks and "precheck_device" in g.operations
                     and "publish_one" in g.operations and {resource, f"daily-shop:{row.shop_pk}"}.intersection(g.resources)
                     for g in grants):
            reason = "UNAUTHORIZED"
        elif control and control.expires_at > now:
            reason = "REMOTE_CONTROL"
        elif lease and lease.state != "idle":
            reason = "RESOURCE_" + lease.state.upper()
        elif manual_task_busy(db, serial) or holds_for_action(db, probe):
            reason = "RESOURCE_BUSY"
        else:
            accepted[serial] = binding
            continue
        excluded[serial] = reason
    return accepted, excluded


def actions(db: Session, row: DailyShopRun) -> list[DailyAction]:
    ids = [UUID(entry["actionId"]) for entry in row.probe_snapshot.get("candidates", [])]
    return list(db.scalars(select(DailyAction).where(DailyAction.id.in_(ids), DailyAction.batch_id == row.batch_id,
        DailyAction.shop_pk == row.shop_pk).order_by(DailyAction.device_serial).with_for_update()
        .execution_options(populate_existing=True)))


def eligible(db: Session, row: DailyShopRun, now: datetime) -> list[Device] | None:
    current = actions(db, row)
    if row.probe_deadline and now < row.probe_deadline and any(a.status in ("queued", "leased") for a in current):
        return None
    available, _ = candidates(db, row, now)
    devices = []
    for action in current:
        if action.status == "queued":
            action.status = "cancelled"
        serial = action.device_serial
        binding = available.get(serial)
        facts = (action.result or {}).get("facts", {})
        if ((action.result or {}).get("outcome") != "precheck_passed" or not binding or action.status != "settled" or not action.finished_at
                or action.finished_at > row.probe_deadline or now - action.finished_at > timedelta(seconds=120)
                or action.input["probeRound"] != row.probe_round or action.input["bindingVersion"] != binding.version
                or facts.get("observedSerial") != serial or facts.get("deviceReady") is not True
                or facts.get("noInFlight") is not True or facts.get("screenRestored") is not True):
            continue
        names = facts.get("accounts")
        try:
            if (isinstance(names, list) and len(names) == 3 and len({username_key(n) for n in names}) == 3
                    and username_key(facts.get("currentAccount")) in {username_key(n) for n in names}):
                devices.append(Device(binding.machine_index, serial, names))
        except ValueError:
            continue
    return devices


def open_round(db: Session, batch: DailyBatch, row: DailyShopRun, now: datetime) -> dict:
    def view(state: str) -> dict:
        return {"state": state, "probeRound": row.probe_round, **row.probe_snapshot,
                "deadline": row.probe_deadline.isoformat() if row.probe_deadline else None,
                "nextCheckAt": (now + timedelta(seconds=30)).isoformat()}

    if row.assigned_at:
        return view("assigned")
    if row.scan_state != "ready":
        raise DailyError("MANIFEST_REQUIRED")
    if row.probe_round:
        previous = eligible(db, row, now)
        if previous is None or previous:
            return view("probing")
    base = select(DailyInventoryItem.id).where(DailyInventoryItem.batch_id == row.batch_id,
                                                DailyInventoryItem.shop_pk == row.shop_pk)
    if not db.scalar(base.limit(1)):
        return view("empty")
    if not db.scalar(base.where(DailyInventoryItem.issue_code.is_(None)).limit(1)):
        return view("material_blocked")
    available, excluded = candidates(db, row, now)
    entries = []
    if available:
        row.probe_round += 1
        row.probe_deadline = now + timedelta(seconds=120)
        for serial, binding in available.items():
            data = {"executionMode": "inventory_v2", "deviceSerial": serial, "bindingVersion": binding.version,
                    "probeRound": row.probe_round, "shopPk": row.shop_pk}
            action = enqueue(db, batch=batch, operation="precheck_device", shop_pk=row.shop_pk,
                             logical_key=f"probe:{row.batch_id}:{row.shop_pk}:{row.probe_round}:{serial}",
                             resources=["device:" + serial], inputs=data, device_serial=serial)
            entries.append({**data, "actionId": str(action.id)})
    snapshot = {"candidates": entries, "excluded": excluded}
    if snapshot != row.probe_snapshot:
        row.probe_snapshot = snapshot
        row.row_version += 1
        db.flush()
    return view("probing" if entries else "waiting_devices")
