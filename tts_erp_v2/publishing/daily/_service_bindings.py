"""店铺↔店机绑定（device_bindings）读写与设备控制会话包装。"""


from __future__ import annotations

import re
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.commerce import ChannelAccount
from tts_erp_v2.db.models.device_agents import DeviceAgent, DeviceAgentObservation
from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyDeviceBinding,
    DailyExecutorGrant,
    DailyResourceLease,
    DailyShopRun,
)
from tts_erp_v2.device_agents.readiness import binding_status, control_status
from tts_erp_v2.publishing.daily.device_presence import report as presence_report
from tts_erp_v2.publishing.daily.domain import (
    DailyError,
    iso,
    require_text,
)
from tts_erp_v2.publishing.daily.repository import (
    add_event,
    advisory_lock,
    database_now,
    idempotent,
)

_DEVICE_SERIAL_RE = re.compile(r"[A-Za-z0-9]{4,64}")


def _shop_aliases(session: Session, shop_pks: set[int]) -> dict[int, str | None]:
    """Read every binding's shop alias in one query; an absent shop is absent here."""
    if not shop_pks:
        return {}
    rows = session.execute(
        select(ChannelAccount.id, ChannelAccount.shop_alias).where(ChannelAccount.id.in_(shop_pks))
    ).all()
    return {shop_pk: alias for shop_pk, alias in rows}


def _binding_wire(row: DailyDeviceBinding, shop_alias: str | None = None) -> dict:
    return {
        "deviceSerial": row.device_serial, "shopPk": row.shop_pk,
        "shopAlias": shop_alias,
        "machineLabel": row.machine_label, "machineIndex": row.machine_index,
        "enabled": row.enabled, "rowVersion": row.version,
        "updatedAt": iso(row.updated_at),
    }


def _unbound_serials(session: Session, now: datetime) -> list[str]:
    """Only fresh observations, never placeholders in the publishing ledger."""
    phone = DeviceAgentObservation
    node = DeviceAgent
    cutoff = now - timedelta(seconds=90)
    return list(session.scalars(
        select(phone.device_serial).distinct()
        .join(node, node.id == phone.agent_id)
        .where(
            node.status == "active", node.epoch > 0, node.scan_state == "ok",
            node.last_heartbeat_at > cutoff, node.last_heartbeat_at <= now,
            phone.epoch == node.epoch, phone.seq == node.last_seq,
            phone.present.is_(True), phone.observed_at > cutoff, phone.observed_at <= now,
            ~select(DailyDeviceBinding.device_serial).where(
                DailyDeviceBinding.device_serial == phone.device_serial,
                DailyDeviceBinding.deleted_at.is_(None),
            ).exists(),
        )
        .order_by(phone.device_serial)
    ))


def list_device_bindings(session: Session, actor: str, params: dict) -> dict:
    query = select(DailyDeviceBinding).where(
        DailyDeviceBinding.deleted_at.is_(None),
    ).order_by(DailyDeviceBinding.shop_pk, DailyDeviceBinding.machine_index)
    shop = params.get("shopPk")
    if shop is not None:
        if type(shop) is not int or shop <= 0:
            raise DailyError("INVALID_SHOP", 422)
        query = query.where(DailyDeviceBinding.shop_pk == shop)
    rows = list(session.scalars(query))
    aliases = _shop_aliases(session, {row.shop_pk for row in rows})
    now = database_now(session)
    allowed = params.get("mayControl") is True
    standalone = _unbound_serials(session, now) if shop is None and allowed else []
    serials = [r.device_serial for r in rows] + standalone
    statuses = (control_status(session, serials, now, allowed) if standalone
                else binding_status(session, rows, now, allowed))
    from tts_erp_v2.db.models.publishing_daily import DailyDeviceControlLease

    from .device_control import _config

    try:
        _config()
        bridge = True
    except DailyError:
        bridge = False
    controlled = set(session.scalars(select(DailyDeviceControlLease.device_serial).where(
        DailyDeviceControlLease.device_serial.in_(serials), DailyDeviceControlLease.expires_at > now)))
    leases = {r.resource_key: (r.state, operation, mode) for r, operation, mode in session.execute(
        select(DailyResourceLease, DailyAction.operation, DailyAction.input["executionMode"].astext).outerjoin(DailyAction, DailyAction.id == DailyResourceLease.action_id)
        .where(DailyResourceLease.resource_key.in_(["device:" + x for x in serials])))}
    grants = list(session.scalars(select(DailyExecutorGrant).where(DailyExecutorGrant.enabled.is_(True))))
    items = []
    for row in rows:
        item = _binding_wire(row, aliases.get(row.shop_pk))
        item.update(statuses[row.device_serial])
        resource = "device:" + row.device_serial
        state, operation, mode = leases.get(resource, ("idle", None, None))
        granted = any(row.shop_pk in g.shop_pks and {"precheck_device", "publish_one"}.issubset(g.operations)
                      and {resource, f"daily-shop:{row.shop_pk}"}.intersection(g.resources) for g in grants)
        if mode == "inventory_v2" and state != "idle":
            item.update(canControl=False, canForce=False, controlReason="INVENTORY_BUSY")
        elif (item["transport"] == "legacy" and (item["canControl"] or item["canForce"])
              and (not bridge or not item["online"])):
            item.update(canControl=False, canForce=False,
                        controlReason="OFFLINE" if bridge else "DEVICE_BRIDGE_NOT_CONFIGURED")
        item.update(connectionHost=item.get("agentName"),
                    canPublish=False, publishAuthorized=bool(granted), currentOperation=operation,
                    resourceState="remote" if row.device_serial in controlled else state,
                    publishReason="UNAUTHORIZED" if not granted else "PRECHECK_REQUIRED")
        items.append(item)
    unbound = []
    for serial in standalone:
        item = statuses[serial].copy()
        state, operation, mode = leases.get("device:" + serial, ("idle", None, None))
        if item["transport"] != "agent-stream-v1":
            continue
        if mode == "inventory_v2" and state != "idle":
            item.update(canControl=False, canForce=False, controlReason="INVENTORY_BUSY")
        item.update(
            deviceSerial=serial, shopPk=None, shopAlias=None, machineLabel=None,
            machineIndex=None, enabled=False, rowVersion=0, updatedAt=None,
            connectionHost=item.get("agentName"), currentOperation=operation,
            resourceState="remote" if serial in controlled else state,
            canPublish=False, publishAuthorized=False, publishReason="DEVICE_NOT_BOUND",
        )
        unbound.append(item)
    return {"items": items, "unboundDevices": unbound, "serverTime": iso(now)}


def report_device_presence(session: Session, actor: str, params: dict) -> dict:
    return presence_report(session, actor, params)


def _binding_runs(session: Session) -> list[DailyShopRun]:
    return list(session.scalars(select(DailyShopRun).join(DailyBatch, DailyBatch.id == DailyShopRun.batch_id)
                .where(DailyBatch.phase != "complete", DailyShopRun.closed_at.is_(None))
                .order_by(DailyShopRun.batch_id, DailyShopRun.shop_pk)
                .with_for_update(of=DailyShopRun).execution_options(populate_existing=True)))


def _block_device(runs: list[DailyShopRun], binding: DailyDeviceBinding, reason: str, now) -> None:
    serial = binding.device_serial
    for run in runs:
        if (run.shop_pk == binding.shop_pk and serial not in run.device_blocks
                and any(d["deviceSerial"] == serial for d in (run.plan_snapshot or {}).get("devices", []))):
            run.device_blocks = {**run.device_blocks, serial: {
                "code": reason, "at": iso(now), "bindingVersion": binding.version, "operation": reason}}
            run.row_version += 1


def upsert_device_binding(session: Session, actor: str, params: dict) -> dict:
    serial = require_text(params, "deviceSerial", max_length=64)
    if not _DEVICE_SERIAL_RE.fullmatch(serial):
        raise DailyError("DEVICE_SERIAL_INVALID", 422)
    shop = params.get("shopPk")
    if type(shop) is not int or shop <= 0:
        raise DailyError("INVALID_SHOP", 422)
    label = require_text(params, "machineLabel", max_length=100)
    index = params.get("machineIndex")
    if type(index) is not int or index < 1:
        raise DailyError("INVALID_MACHINE_INDEX", 422)
    enabled = params.get("enabled", True)
    if type(enabled) is not bool:
        raise DailyError("INVALID_ENABLED", 422)
    expected = params.get("expectedVersion")
    if type(expected) is not int or expected < 0:
        raise DailyError("EXPECTED_VERSION_REQUIRED", 422)

    def execute() -> dict:
        runs = _binding_runs(session)
        advisory_lock(session, f"device-binding:{serial}")
        if session.get(ChannelAccount, shop) is None:
            raise DailyError("SHOP_NOT_FOUND", 422)
        row = session.get(DailyDeviceBinding, serial)
        # A soft-deleted serial is free to register again: the deleted row keeps
        # its audit data and version, but the client restarts as a new binding.
        live_version = row.version if row is not None and row.deleted_at is None else 0
        if expected != live_version:
            raise DailyError("VERSION_CONFLICT")
        taken = session.scalar(select(DailyDeviceBinding.device_serial).where(
            DailyDeviceBinding.shop_pk == shop, DailyDeviceBinding.machine_index == index,
            DailyDeviceBinding.device_serial != serial,
            DailyDeviceBinding.deleted_at.is_(None),
        ))
        if taken is not None:
            raise DailyError("MACHINE_INDEX_TAKEN")
        revived = row is not None and row.deleted_at is not None
        prior_shop = row.shop_pk if row is not None else None
        aliases = _shop_aliases(session, {value for value in (shop, prior_shop) if value is not None})
        previous = None if row is None or revived else _binding_wire(row, aliases.get(prior_shop))
        if row is None:
            row = DailyDeviceBinding(
                device_serial=serial, shop_pk=shop, machine_label=label,
                machine_index=index, enabled=enabled, version=0,
                created_by=actor, updated_by=actor,
            )
            session.add(row)
        else:
            if row.shop_pk != shop or not enabled:
                _block_device(runs, row, "REBOUND" if row.shop_pk != shop else "DISABLED", database_now(session))
            row.deleted_at = None
            row.shop_pk, row.machine_label, row.machine_index = shop, label, index
            row.enabled, row.updated_by = enabled, actor
        row.version += 1
        session.flush()
        current = _binding_wire(row, aliases.get(shop))
        event = {
            "deviceSerial": serial, "version": row.version,
            "previous": previous, "current": current,
        }
        if revived:
            event["revived"] = True
        add_event(session, actor=actor, kind="device.binding_changed", payload=event)
        return current

    return idempotent(session, actor, "upsert_device_binding", params, execute)


_MAX_BATCH_DELETE = 200


def _delete_items(params: dict) -> list[tuple[str, int]]:
    items = params.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= _MAX_BATCH_DELETE:
        raise DailyError("INVALID_ITEMS", 422)
    parsed: list[tuple[str, int]] = []
    for item in items:
        if not isinstance(item, dict):
            raise DailyError("INVALID_ITEMS", 422)
        serial = item.get("deviceSerial")
        if not isinstance(serial, str) or not _DEVICE_SERIAL_RE.fullmatch(serial):
            raise DailyError("DEVICE_SERIAL_INVALID", 422)
        expected = item.get("expectedVersion")
        if type(expected) is not int or expected < 1:
            raise DailyError("EXPECTED_VERSION_REQUIRED", 422)
        parsed.append((serial, expected))
    if len({serial for serial, _ in parsed}) != len(parsed):
        raise DailyError("INVALID_ITEMS", 422)
    # Sorted lock order matches upsert's single lock and prevents deadlocks.
    return sorted(parsed)


def delete_device_bindings(session: Session, actor: str, params: dict) -> dict:
    """Soft-delete bindings: rows stay for audit, admission and the machine slot are freed.

    All-or-nothing: every item must still be live and match its expected
    version, otherwise nothing is written. Deleted rows leave the management
    list, executor admission and remote control, and stop occupying
    (shop_pk, machine_index) so another device can take the slot.
    """
    items = _delete_items(params)

    def execute() -> dict:
        runs = _binding_runs(session)
        for serial, _ in items:
            advisory_lock(session, f"device-binding:{serial}")
        rows = []
        for serial, expected in items:
            row = session.get(DailyDeviceBinding, serial)
            if row is None or row.deleted_at is not None:
                raise DailyError("DEVICE_BINDING_NOT_FOUND", 404)
            if expected != row.version:
                raise DailyError("VERSION_CONFLICT")
            rows.append(row)
        deleted_at = database_now(session)
        for row in rows:
            _block_device(runs, row, "DELETED", deleted_at)
            row.deleted_at, row.enabled, row.updated_by = deleted_at, False, actor
            row.version += 1
        session.flush()
        for row in rows:
            add_event(session, actor=actor, kind="device.binding_deleted", payload={
                "deviceSerial": row.device_serial, "shopPk": row.shop_pk,
                "machineIndex": row.machine_index, "version": row.version,
            })
        return {"deleted": len(rows), "serverTime": iso(deleted_at)}

    return idempotent(session, actor, "delete_device_bindings", params, execute)


def device_control_session(session: Session, actor: str, params: dict) -> dict:
    from tts_erp_v2.publishing.daily.device_control import issue_session

    return issue_session(session, actor, params)


def device_control_heartbeat(session: Session, actor: str, params: dict) -> dict:
    from tts_erp_v2.publishing.daily.device_control import heartbeat

    return heartbeat(session, actor, params)


def device_control_release(session: Session, actor: str, params: dict) -> dict:
    from tts_erp_v2.publishing.daily.device_control import release

    return release(session, actor, params)


def device_control_refresh_token(session: Session, actor: str, params: dict) -> dict:
    from tts_erp_v2.publishing.daily.device_control import refresh_token

    return refresh_token(session, actor, params)
