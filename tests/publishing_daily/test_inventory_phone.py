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
