"""Deterministic spu_phone_first_v1 assignment of ordered, eligible groups."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any


def username_key(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("INVALID_USERNAME")  # noqa: TRY004 - single invalid roster error
    key = value.strip().removeprefix("@").casefold()
    if not key or "@" in key or any(c.isspace() for c in key):
        raise ValueError("INVALID_USERNAME")
    return key


@dataclass(frozen=True)
class Device:
    machine_index: int
    serial: str
    accounts: Sequence[str]


@dataclass(frozen=True)
class Assignment:
    item: Any
    slot: int
    username: str
    device_order: int


@dataclass(frozen=True)
class Plan:
    state: str
    queues: dict[str, list[Assignment]]


def allocate(groups: Sequence[Sequence], devices: Sequence[Device]) -> Plan:
    queues: dict[str, list[Assignment]] = {}
    for i, device in enumerate(sorted(devices, key=lambda d: (d.machine_index, d.serial))):
        if not device.serial or device.serial in queues:
            raise ValueError("INVALID_DEVICE")
        if len(device.accounts) != 3 or len({username_key(a) for a in device.accounts}) != 3:
            raise ValueError("INVALID_ACCOUNTS")
        queue: list[Assignment] = []
        queues[device.serial] = queue
        local = groups[i::len(devices)]
        for slot, account in enumerate(device.accounts):
            for group in local[slot::3]:
                if not group:
                    raise ValueError("EMPTY_GROUP")
                for item in group:
                    queue.append(Assignment(item, slot + 1, account, len(queue) + 1))
    if not groups:
        return Plan("empty", queues)
    return Plan("assigned" if devices else "waiting_devices", queues)
