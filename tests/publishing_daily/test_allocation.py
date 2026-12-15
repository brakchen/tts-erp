from __future__ import annotations

import json
from pathlib import Path

import pytest

from tts_erp_v2.publishing.daily.allocation import Device, allocate

DATA = json.loads(Path(__file__).with_name("allocation.json").read_text(encoding="utf8"))


def groups(sizes):
    return [[(i, j) for j in range(1, size + 1)] for i, size in enumerate(sizes, 1)]


@pytest.mark.parametrize("case", DATA["cases"], ids=lambda c: c["id"])
def test_examples(case):
    devices = [Device(i, **DATA["devices"][str(i)]) for i in case["eligible"]]
    result = allocate(groups(case["sizes"]), devices)
    expected = case["expected"]
    assert result.state == expected["state"]
    owners = {}
    for number, queue in expected["queues"].items():
        serial = DATA["devices"][number]["serial"]
        sequence = [(entry[0], (int(entry[1:]), j)) for entry in queue.split()
                    for j in range(1, case["sizes"][int(entry[1:]) - 1] + 1)]
        assert [(a.username, a.item) for a in result.queues[serial]] == sequence
        for account, (i, _) in sequence:
            owners[i] = account
    assert "".join(owners[k] for k in sorted(owners)) == expected["owners"]


@pytest.mark.parametrize("n", range(1, 7))
def test_rotation(n):
    devices = [Device(i, f"TEST{i}", [f"@A{i}", f"B{i}", f"C{i}"]) for i in reversed(range(n))]
    for count in range(61):
        source = groups([i % 5 + 1 for i in range(count)])
        result = allocate(source, devices)
        for i in range(n):
            queue = result.queues[f"TEST{i}"]
            local = source[i::n]
            assert [(a.slot, a.item) for a in queue] == [
                (slot + 1, item) for slot in range(3) for group in local[slot::3] for item in group]
            assert [a.device_order for a in queue] == list(range(1, len(queue) + 1))


@pytest.mark.parametrize("accounts", [["a", " @A ", "c"], ["@", "b", "c"], ["a", "b"]])
def test_identity(accounts):
    with pytest.raises(ValueError):
        allocate([[1]], [Device(1, "TEST1", accounts)])
