from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tts_erp_v2.publishing.daily.adapters import inventory_phone as ip


def fake(names):
    return SimpleNamespace(serial="TEST01", list_accounts=lambda: {
        "serial": "TEST01", "accounts": names, "currentAccount": names[0]})


@pytest.mark.parametrize("names,passed", [(["A", "B", "C"], True), (["A", "B"], False),
                                           (["A", "@a", "C"], False), (["A", "", "C"], False)])
def test_roster(names, passed, monkeypatch):
    restore = Mock(return_value={"screenRestored": True, "screenOff": True, "appClosed": True, "homeVisible": True})
    monkeypatch.setattr(ip, "closeout", restore)
    adb = lambda serial, args: (0, "TEST01")
    data = ip.roster(fake(names), adb, "TEST01", {"timeout": "3"})
    assert data["deviceReady"] is passed
    assert data["noInFlight"] is True
    restore.assert_called_once()


def test_identity():
    with pytest.raises(RuntimeError, match="CAPABILITY"):
        ip.negotiate(SimpleNamespace())
    with pytest.raises(RuntimeError, match="SERIAL"):
        ip.hardware(lambda *args: (0, "OTHER"), "TEST01")
    phone = Mock()
    phone.ensure_account.return_value = {"verified": True, "observedAccount": "B", "serial": "TEST01"}
    with pytest.raises(RuntimeError):
        ip.ensure(phone, lambda *args: (0, "TEST01"), "TEST01", "A")
    phone.ensure_account.return_value.update(observedAccount="@a")
    assert ip.ensure(phone, lambda *args: (0, "TEST01"), "TEST01", "A")["observedAccount"] == "@a"


@pytest.mark.parametrize("first", [True, False])
def test_ui_receipt(first):
    payload = {"deviceSerial": "TEST01", "expectedAccount": "a", "publicationMarker": "#tkd" + "a" * 32}
    phone = Mock()
    method = phone.ui_publication_result if first else phone.verify_by_run_id
    method.return_value = {"serial": "TEST01", "runId": "TEST_run", "observedAccount": "a", "status": "verified",
                               "publicationMarker": payload["publicationMarker"], "posted": True, "uniqueMatch": True}
    def read():
        return ip.ui_observation(phone, payload, "TEST_run", published=(0, {}) if first else None)
    assert read()["verdict"] == "published"
    assert "platformVideoId" not in read()
    method.return_value["posted"] = False
    assert read()["verdict"] == "inconclusive"
    method.return_value["serial"] = "other"
    with pytest.raises(RuntimeError, match="IDENTITY"):
        read()
    (phone.verify_by_run_id if first else phone.ui_publication_result).assert_not_called()
    phone.publish.assert_not_called()
