from __future__ import annotations

from pathlib import Path

import pytest

from tts_erp_v2.publishing.daily import service
from tts_erp_v2.publishing.daily.domain import DailyError
from tts_erp_v2.publishing.daily.execution_client import DurableJournal
from tts_erp_v2.publishing.daily.runner import DeviceRunner, DeviceStatus

DAY = "2026-12-06"
SERIAL = "TESTserial01"


def publication(**changes):
    video = {
        "sha256": "a" * 64,
        "publicationKey": "k" * 32,
        "publicationMarker": "#tkd" + "b" * 32,
        "sourceId": "TEST_source",
        "relativePath": "TEST_SPU/TEST_video.mp4",
        "productId": "TEST_SPU",
        "caption": "#tkdmarker xin chao",
        "deviceSerial": SERIAL,
    }
    video.update(changes)
    return {"video": video}


def test_publication_spec_keeps_declared_facts():
    spec = service._publication_spec(publication(sizeBytes=1234, captionSource="filename"))
    assert spec["sha256"] == "a" * 64
    assert spec["relativePath"] == "TEST_SPU/TEST_video.mp4"
    assert spec["sizeBytes"] == 1234
    assert spec["captionSource"] == "filename"


@pytest.mark.parametrize("changes", [
    {"sha256": "not-a-hash"},
    {"publicationMarker": "#tkdshort"},
    {"relativePath": "/absolute/TEST.mp4"},
    {"relativePath": "SPU/../TEST.mp4"},
    {"caption": ""},
])
def test_publication_spec_rejects_invalid_fields(changes):
    with pytest.raises(DailyError):
        service._publication_spec(publication(**changes))


def _material_tree(root: Path) -> Path:
    day = root / DAY
    for product, caption in (("TEST_A", "1｜look\n#tag\nMau dep\n"),
                             ("TEST_B", "1｜look\n#tag\nMau khac\n")):
        folder = day / product
        folder.mkdir(parents=True)
        (folder / "TEST_video.mp4").write_bytes(b"TEST-video-bytes")
        (folder / "越南语TikTok带货文案.txt").write_text(caption, encoding="utf-8")
    return root


def test_runner_scans_category_root_for_the_day(tmp_path: Path):
    material = _material_tree(tmp_path / "material")
    planner = {"stores": [{
        "shopPk": 4,
        "sources": [{"sourceId": "TEST_source", "directory": str(material),
                     "allowedRoot": str(material)}],
        "accounts": [{"deviceSerial": SERIAL, "enabled": True}],
    }]}
    runner = DeviceRunner(
        scope={"serial": SERIAL}, client=None,
        journal=DurableJournal(tmp_path / "journal.json"),
        adapter={"lockDirectory": str(tmp_path / "locks")},
        status=DeviceStatus(tmp_path / "status", SERIAL),
        lock_directory=tmp_path / "locks", planner=planner,
    )
    rows = runner._scan({"input": {"shopPk": 4, "businessDate": DAY}})
    assert sorted(row["productId"] for row in rows) == ["TEST_A", "TEST_B"]
    assert all(row["deviceSerial"] == SERIAL for row in rows)
    assert all(row["publicationMarker"].startswith("#tkd") for row in rows)


def test_runner_scans_nothing_when_day_folder_is_missing(tmp_path: Path):
    material = _material_tree(tmp_path / "material")
    planner = {"stores": [{
        "shopPk": 4,
        "sources": [{"sourceId": "TEST_source", "directory": str(material),
                     "allowedRoot": str(material)}],
        "accounts": [{"deviceSerial": SERIAL, "enabled": True}],
    }]}
    runner = DeviceRunner(
        scope={"serial": SERIAL}, client=None,
        journal=DurableJournal(tmp_path / "journal.json"),
        adapter={"lockDirectory": str(tmp_path / "locks")},
        status=DeviceStatus(tmp_path / "status", SERIAL),
        lock_directory=tmp_path / "locks", planner=planner,
    )
    assert runner._scan({"input": {"shopPk": 4, "businessDate": "2026-12-07"}}) == []
