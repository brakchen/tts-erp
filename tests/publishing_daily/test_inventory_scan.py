from __future__ import annotations

from datetime import date
from uuid import NAMESPACE_URL, uuid5

import pytest

from tts_erp_v2.publishing.daily.inventory_scan import scan
from tts_erp_v2.publishing.daily.manifest import CAPTION_FILES

DAY = date(2026, 12, 15)


def config(root):
    return {"allowedRoot": str(root), "shopFolders": {"7": "TEST_shop"}, "sourceId": "TEST_source",
            "directoryTemplate": "{date}/{shop}/{spu}", "datePattern": "%Y%m%d"}


def test_scan(tmp_path):
    sources = [config(tmp_path)]
    root = tmp_path / "20261215/TEST_shop"
    with pytest.raises(ValueError):
        scan(DAY, 7, sources)
    root.mkdir(parents=True)
    assert scan(DAY, 7, sources)["items"] == []
    for sku, caption in [("01", "hello #tag"), ("2", "1.\nB\n2.\nC"),
                         ("10", "1.\n视频: b.MP4\nD\n2.\n视频: a.mp4\nE")]:
        folder = root / sku
        folder.mkdir()
        (folder / CAPTION_FILES[0]).write_text(caption, encoding="utf-8-sig")
        (folder / "a.mp4").write_bytes(sku.encode())
        if sku != "01":
            (folder / "b.MP4").write_bytes((sku + "b").encode())
    result = scan(DAY, 7, sources)
    assert result == scan(DAY, 7, sources)
    rows = result["items"]
    assert [r["sourceCaption"] for r in rows] == ["hello #tag", "B", "C", "E", "D"]
    key = uuid5(NAMESPACE_URL, "daily-video/2026-12-15/7/TEST_source/01/a.mp4")
    assert rows[0]["publicationKey"] == str(key)
    assert rows[0]["caption"] == "hello #tag #tkd" + key.hex
    (root / "10/b.MP4").write_bytes(b"2")
    assert [bool(r["issueCode"]) for r in scan(DAY, 7, sources)["items"]] == [False, True, True, True, True]
    (root / "01/a.mp4").write_bytes(b"")
    assert scan(DAY, 7, sources)["items"][0]["issueCode"]
    (root / "bad.mp4").touch()
    with pytest.raises(ValueError):
        scan(DAY, 7, sources)


@pytest.mark.parametrize("folder", ["../escape", "C:/escape", "/absolute", r"..\escape"])
def test_escape(tmp_path, folder):
    with pytest.raises(ValueError):
        scan(DAY, 7, [{**config(tmp_path), "shopFolders": {"7": folder}}])
