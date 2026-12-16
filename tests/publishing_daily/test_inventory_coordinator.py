from __future__ import annotations

from unittest.mock import Mock

import pytest

from tts_erp_v2.publishing.daily.coordinator import Coordinator, dry_run
from tts_erp_v2.publishing.daily.execution_client import ExecutionError
from tts_erp_v2.publishing.daily.manifest import CAPTION_FILES


def test_offline(tmp_path):
    folder = tmp_path / "TEST/2026-12-15/01"
    folder.mkdir(parents=True)
    (folder / "a.mp4").write_bytes(b"TEST")
    (folder / CAPTION_FILES[0]).write_text("TEST")
    config = {"sources": [{"sourceId": "TEST", "allowedRoot": str(tmp_path), "shopFolders": {"7": "TEST"},
              "directoryTemplate": "{shop}/{date}/{spu}", "datePattern": "%Y-%m-%d"}]}
    assert dry_run(config, "2026-12-15")["shops"][0]["expected"] == 1


def test_wait_and_restart(tmp_path):
    api = Mock()
    client = Coordinator({"hostId": "TEST", "sources": []}, tmp_path, api)
    with client.lock(), pytest.raises(ExecutionError), client.lock():
        pass
    day = {"serverNow": "2026-12-15T12:00:00+08:00", "businessDate": "2026-12-15",
           "startAt": "2026-12-15T01:00:00+08:00", "stopAt": "2026-12-16T00:00:00+08:00",
           "batchId": "TEST", "shops": []}
    shop = {"shopPk": 7, "scanState": "ready", "manifestHash": "TEST", "nextAction": "probes"}
    api._post.return_value = {"state": "waiting_devices", "candidates": []}
    client.shop(day, shop)
    assert api._post.call_args.args[0].endswith("/probes")
    api._post.reset_mock()
    client.shop(day, {**shop, "nextAction": "assigned", "assignedAt": "TEST", "workers": []})
    api._post.assert_not_called()
    client.shop(day, {**shop, "nextAction": "wait"})
    api._post.assert_not_called()


def test_completed_summary(tmp_path):
    from tts_erp_v2.publishing.daily.execution_client import DurableJournal

    api = Mock()
    api.journal = DurableJournal(tmp_path / "journal.json")
    view = {"businessDate": "2026-12-16", "knownExpected": 20, "unscanned": 0}
    api.http.get.return_value.json.side_effect = [{"businessDate": view["businessDate"], "batchId": "TEST",
                                                  "completed": True}, dict(view, shops=[])]
    assert Coordinator({}, tmp_path, api).run(once=True) == view
