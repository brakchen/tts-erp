"""Device presence reported by host-side bridges.

Each device keeps one row with the last ADB observation. Presence is a snapshot,
not history: "online" means the bridge reported `device` within the freshness
window. Rows older than that simply read as offline; no write is needed to age
a device out, and no presence change touches the daily publishing state machine.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.publishing_daily import DailyDevicePresence
from tts_erp_v2.publishing.daily.domain import DailyError
from tts_erp_v2.publishing.daily.repository import database_now

PRESENCE_TTL = timedelta(seconds=90)
_MAX_DEVICES = 200
_STATES = frozenset({"device", "offline", "unauthorized", "unknown"})
_SERIAL = re.compile(r"[A-Za-z0-9]{4,64}")


def report(session: Session, actor: str, params: dict) -> dict:
    """Upsert the bridge's current ADB device list."""
    devices = params.get("devices")
    if not isinstance(devices, list) or not devices or len(devices) > _MAX_DEVICES:
        raise DailyError("INVALID_DEVICE_PRESENCE", 422)

    states: dict[str, str] = {}
    for item in devices:
        if not isinstance(item, dict):
            raise DailyError("INVALID_DEVICE_PRESENCE", 422)
        serial = item.get("deviceSerial")
        state = item.get("adbState")
        if (
            not isinstance(serial, str)
            or not _SERIAL.fullmatch(serial)
            or not isinstance(state, str)
            or state not in _STATES
        ):
            raise DailyError("INVALID_DEVICE_PRESENCE", 422)
        states[serial] = state

    now = database_now(session)
    statement = insert(DailyDevicePresence).values([
        {
            "device_serial": serial,
            "adb_state": state,
            "reported_at": now,
            "updated_at": now,
        }
        for serial, state in states.items()
    ])
    statement = statement.on_conflict_do_update(
        index_elements=[DailyDevicePresence.device_serial],
        set_={
            "adb_state": statement.excluded.adb_state,
            "reported_at": statement.excluded.reported_at,
            "updated_at": statement.excluded.updated_at,
        },
    )
    session.execute(statement)
    return {"reported": len(states), "reportedAt": now.isoformat()}


def presence_for(session: Session, serials: list[str]) -> dict[str, DailyDevicePresence]:
    if not serials:
        return {}
    rows = session.scalars(
        select(DailyDevicePresence).where(DailyDevicePresence.device_serial.in_(serials))
    )
    return {row.device_serial: row for row in rows}


def presence_wire(row: DailyDevicePresence | None, *, now: datetime) -> dict:
    """Fields attached to a device binding in the list response."""
    if row is None:
        return {"online": False, "adbState": None, "lastSeenAt": None}
    return {
        "online": row.adb_state == "device" and row.reported_at > now - PRESENCE_TTL,
        "adbState": row.adb_state,
        "lastSeenAt": row.reported_at.isoformat(),
    }
