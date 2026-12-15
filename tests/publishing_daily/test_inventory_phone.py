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


def test_phone_display_contract(tmp_path):
    import json
    from pathlib import Path

    import httpx

    from tts_erp_v2.publishing.daily.domain import published_evidence
    from tts_erp_v2.publishing.daily.evidence_archive import export_receipt

    from .test_execution_client import action, client

    # Produced by test_publication_proof.ProofTests.check in the separate phone tree.
    receipt = json.loads(Path(__file__).with_name("TEST_display_receipt.json").read_text())
    phone = Mock()
    phone.verify_by_run_id.return_value = receipt
    snapshot = {"executionMode": "inventory_v2", "expectedAccount": "@One", "deviceSerial": "TEST01",
                "runId": "TEST_run", "publicationMarker": "#tkd" + "a" * 32}
    facts = ip.display_observation(phone, snapshot)
    assert "noInFlight" not in facts
    assert published_evidence(facts, snapshot, facts) == "7123456789012345678"
    with pytest.raises(RuntimeError):
        ip.display_observation(phone, {**snapshot, "deviceSerial": "TEST_other"})

    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"status": "settled"})

    api = client(tmp_path, handler)
    current = action(operation="verify_submission", input=snapshot)
    ctx = api.context("session", current)
    ctx.finish("published_verified", facts=facts, evidence_refs=facts["evidenceRefs"])
    ref = facts["evidenceRefs"][0]
    assert export_receipt(api.journal, ref)["receipt"] == receipt["platformProof"]
    original = action(input=snapshot)
    with api.journal.transaction() as data:
        data["actions"][original["actionId"]] = {"action": original}
        data["steps"][original["actionId"] + ":1:prepare"] = {"status": "finished", "result": {"runId": "TEST_run"}}
    api.submit_proof(original["actionId"], ref)
    assert sent[-1]["evidenceOnly"] is True
    assert "controlReturned" not in sent[-1]["facts"]
    assert published_evidence(sent[-1]["facts"], snapshot, sent[-1]) == receipt["platformVideoId"]
    api.close()
