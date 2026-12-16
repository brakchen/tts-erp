"""Shared admission check for legacy manual publishing and daily task workers."""
from sqlalchemy import or_, select

from tts_erp_v2.db.models.publishing_daily import (
    DailyDeviceControlLease,
    DailyHold,
    DailyResourceLease,
)
from tts_erp_v2.publishing.daily.repository import database_now, maintenance


def device_blocked(session, serial: str, *, owner=None) -> bool:
    """Caller holds publishing.device_lock._lock_device_slot before checking.

    Expired leases remain occupied until reconciled. A human hold survives both
    process restarts and the worker relinquishing its lease.
    """
    if maintenance(session, serial, owner):
        return True
    resource = session.get(DailyResourceLease, "device:" + serial)
    if resource and resource.state != "idle":
        return True
    now = database_now(session)
    if session.scalar(select(DailyDeviceControlLease.device_serial).where(
        DailyDeviceControlLease.device_serial == serial,
        DailyDeviceControlLease.expires_at > now,
    )) is not None:
        return True
    return session.scalar(select(DailyHold.id).where(
        DailyHold.status != "resolved",
        or_(DailyHold.scope_type == "global",
            (DailyHold.scope_type == "device") & DailyHold.scope_key.in_([serial, "device:" + serial])),
    ).limit(1)) is not None
