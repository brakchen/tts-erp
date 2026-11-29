"""Shared admission check for legacy manual publishing and daily task workers."""
from sqlalchemy import or_, select

from tts_erp_v2.db.models.publishing_daily import DailyHold, DailyResourceLease


def device_blocked(session, serial: str) -> bool:
    """Caller holds publishing.repository._lock_device_slot before checking.

    Expired leases remain occupied until reconciled. A human hold survives both
    process restarts and the worker relinquishing its lease.
    """
    resource = session.get(DailyResourceLease, "device:" + serial)
    if resource and resource.state != "idle":
        return True
    return session.scalar(select(DailyHold.id).where(
        DailyHold.status != "resolved",
        or_(DailyHold.scope_type == "global",
            (DailyHold.scope_type == "device") & DailyHold.scope_key.in_([serial, "device:" + serial])),
    ).limit(1)) is not None
