"""Per-device advisory lock shared by the daily publishing chain.

The lock lives outside the retired single-video publishing modules because the
daily chain still serialises device-scoped writers on it. Behaviour is
unchanged: same namespace, same CRC key, same transaction scope.
"""

from __future__ import annotations

import struct
import zlib

from sqlalchemy import func, select
from sqlalchemy.orm import Session


# First key of the per-device publish/cleanup advisory lock. It keeps the historic
# single-slot namespace so this lock can never collide with another lock in the
# database; the second key is the device serial's CRC.
DEVICE_SLOT_LOCK_NAMESPACE = 738041


def _device_slot_key(device_serial: str) -> int:
    """Stable signed 32-bit advisory-lock key for one device serial.

    PostgreSQL only exposes the two-key form as ``pg_advisory_xact_lock(int4,
    int4)``, and ``zlib.crc32`` is unsigned, so the value must be wrapped back
    into the signed 32-bit range before it is bound.
    """
    return struct.unpack(
        "i", struct.pack("I", zlib.crc32(device_serial.encode("utf-8")))
    )[0]


def _lock_device_slot(session: Session, device_serial: str) -> None:
    """Serialize device-scoped writers for exactly one device (02 §6.1).

    The namespace keeps the historic global slot key so it cannot collide with
    another lock in this database; the second key is a stable CRC of the serial,
    so two devices never block each other.
    """
    session.execute(
        select(
            func.pg_advisory_xact_lock(
                DEVICE_SLOT_LOCK_NAMESPACE, _device_slot_key(device_serial)
            )
        )
    )


def try_lock_device_slot(session: Session, device_serial: str) -> bool:
    """Non-blocking device slot for optimistic claimers.

    Holding the slot only for the transaction is unchanged; claim treats a
    busy slot as "this phone is being driven by someone else" and moves on
    instead of queueing behind the manual publishing path.
    """
    return bool(
        session.scalar(
            select(
                func.pg_try_advisory_xact_lock(
                    DEVICE_SLOT_LOCK_NAMESPACE, _device_slot_key(device_serial)
                )
            )
        )
    )
