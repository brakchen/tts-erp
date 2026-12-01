from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest

from tts_erp_v2.publishing.daily.execution_client import (
    DurableJournal, ExecutionClient, ExecutionError, UncertainEffect, input_hash,
)

pytestmark = [pytest.mark.domain_publishing, pytest.mark.layer_unit]


def action(**overrides):
    value = {"actionId": str(uuid4()), "operation": "publish_one", "input": {"accountId": "a", "deviceSerial": "d"},
             "ownerGeneration": 1, "controlVersion": 3, "heartbeatSeconds": 0.05, "lastSequence": 0}
    value.update(overrides)
    value["inputHash"] = input_hash(value["input"])
    return value


def client(tmp_path, handler):
    journal = DurableJournal(tmp_path / "receipt.json")
    with journal.transaction() as data:
        data["sessions"] = {"session": "test-session-secret"}
    return ExecutionClient("http://localhost/tts", "test-bearer", journal,
                           transport=httpx.MockTransport(handler))


def grant(request):
    body = json.loads(request.content)
    if request.url.path.endswith("authorize-step"):
        return httpx.Response(200, json={"granted": True, "grantId": "g", "controlVersion": body["controlVersion"],
            "ownerGeneration": body["ownerGeneration"], "expiresAt": (datetime.now(UTC) + timedelta(minutes=1)).isoformat()})
    return httpx.Response(200, json={"controlVersion": 3})


def test_lost_claim_response_reuses_durable_request_id_after_restart(tmp_path):
    calls = []
    owned = action()
    def server(request):
        calls.append(json.loads(request.content))
        assert request.url.path == "/tts/v2/daily-video/executor/claim"
        if len(calls) == 1:
            raise httpx.ReadTimeout("response lost", request=request)
        return httpx.Response(200, json={"status": "action", "action": owned})
    first = client(tmp_path, server)
    with pytest.raises(ExecutionError, match="CONTROL_TRANSPORT_UNKNOWN"):
        first.claim("session", request_key="claim-1")
    first.close()
    second = ExecutionClient("http://localhost/tts", "test-bearer", DurableJournal(tmp_path / "receipt.json"),
                             transport=httpx.MockTransport(server))
    assert second.claim("session", request_key="claim-1")["action"] == owned
    assert calls[0] == calls[1]
    assert calls[0]["sessionToken"] == "test-session-secret"
    second.close()


def test_write_then_exception_is_never_reexecuted(tmp_path):
    api = client(tmp_path, grant)
    ctx = api.context("session", action())
    effects = []
    def write():
        effects.append("external write")
        raise TimeoutError("reply lost")
    with pytest.raises(TimeoutError):
        ctx.step("submit", write, irreversible=True)
    with pytest.raises(UncertainEffect, match="STEP_RECONCILIATION_REQUIRED"):
        api.context("session", ctx.action).step("submit", write, irreversible=True)
    assert effects == ["external write"]
    api.close()


@pytest.mark.parametrize("failure", ["denied", "expired", "wrong_generation", "wrong_control"])
def test_invalid_grants_never_call_tool(tmp_path, failure):
    def server(request):
        response = grant(request).json()
        if failure == "denied":
            response["granted"] = False
        elif failure == "expired":
            response["expiresAt"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        elif failure == "wrong_generation":
            response["ownerGeneration"] = 99
        else:
            response["controlVersion"] = 99
        return httpx.Response(200, json=response)
    api = client(tmp_path, server)
    effects = []
    with pytest.raises(ExecutionError):
        api.context("session", action()).step("submit", lambda: effects.append("write"))
    assert not effects
    api.close()


def test_heartbeat_continues_during_long_tool_call_and_stops_next_step(tmp_path):
    pulses = []
    stopped = threading.Event()
    def server(request):
        if request.url.path.endswith("heartbeat"):
            pulses.append(1)
            if len(pulses) > 1:
                stopped.set()
                return httpx.Response(200, json={"controlVersion": 4})
        return grant(request)
    api = client(tmp_path, server)
    effects = []
    with api.context("session", action()) as ctx:
        def slow_read():
            assert stopped.wait(timeout=2)
            return {"observed": True}
        with pytest.raises(ExecutionError, match="EXECUTION_CONTROL_LOST"):
            ctx.step("prepare", slow_read)
        with pytest.raises(ExecutionError, match="EXECUTION_CONTROL_LOST"):
            ctx.step("submit", lambda: effects.append("write"))
    assert len(pulses) >= 2 and effects == []
    api.close()


def test_heartbeat_tolerates_isolated_transport_blip(tmp_path):
    calls = [0]
    blipped = threading.Event()
    def server(request):
        if request.url.path.endswith("heartbeat"):
            calls[0] += 1
            if calls[0] == 2:  # the first background pulse only
                blipped.set()
                return httpx.Response(500, json={"detail": {"code": "TEST_BLIP"}})
            return httpx.Response(200, json={"controlVersion": 3})
        return grant(request)
    api = client(tmp_path, server)
    with api.context("session", action()) as ctx:
        def slow_read():
            assert blipped.wait(timeout=2)
            time.sleep(0.3)  # outlast the blip so later pulses succeed again
            return {"observed": True}
        assert ctx.step("prepare", slow_read) == {"observed": True}
        assert not ctx.lost.is_set()
        assert ctx.last_heartbeat_error and "TEST_BLIP" in ctx.last_heartbeat_error
    api.close()


def test_heartbeat_sustained_outage_eventually_loses_control(tmp_path):
    calls = [0]
    def server(request):
        if request.url.path.endswith("heartbeat"):
            calls[0] += 1
            if calls[0] > 1:  # initial heartbeat succeeds, every pulse fails
                return httpx.Response(500, json={"detail": {"code": "TEST_BLIP"}})
            return httpx.Response(200, json={"controlVersion": 3})
        return grant(request)
    api = client(tmp_path, server)
    effects = []
    with api.context("session", action()) as ctx:
        def slow_read():
            time.sleep(1)  # exceeds the 3-interval outage tolerance
            return {"observed": True}
        with pytest.raises(ExecutionError, match="EXECUTION_CONTROL_LOST"):
            ctx.step("prepare", slow_read)
        with pytest.raises(ExecutionError, match="EXECUTION_CONTROL_LOST"):
            ctx.step("submit", lambda: effects.append("write"))
    assert effects == []
    assert ctx.last_heartbeat_error and "TEST_BLIP" in ctx.last_heartbeat_error
    api.close()


def test_generation_resume_keeps_sequence_but_gets_new_step_permission(tmp_path):
    requests = []
    def server(request):
        requests.append((request.url.path, json.loads(request.content)))
        return grant(request)
    api = client(tmp_path, server)
    owned = action(lastSequence=7)
    assert api.context("session", owned).step("prepare", lambda: {"ready": False}) == {"ready": False}
    resumed = {**owned, "ownerGeneration": 2, "lastSequence": 8}
    assert api.context("session", resumed).step("prepare", lambda: {"ready": True}) == {"ready": True}
    events = [body for path, body in requests if path.endswith("events")]
    assert [e["sequence"] for e in events] == [8, 9]
    permits = [body for path, body in requests if path.endswith("authorize-step")]
    assert permits[0]["requestId"] != permits[1]["requestId"]
    api.close()


def test_recover_replays_pending_receipts_but_never_external_action(tmp_path):
    calls = []
    fail_event = [True]
    def server(request):
        if request.method == "GET":
            assert request.headers["X-Daily-Session-Token"] == "test-session-secret"
            assert "sessionToken" not in request.url.params
            return httpx.Response(200, json={"status": "unknown"})
        body = json.loads(request.content)
        calls.append((request.url.path, body))
        if request.url.path.endswith("events") and fail_event[0]:
            fail_event[0] = False
            raise httpx.ReadTimeout("lost", request=request)
        return grant(request)
    api = client(tmp_path, server)
    owned = action()
    effects = []
    with pytest.raises(ExecutionError):
        api.context("session", owned).step("submit", lambda: effects.append("write") or {"ok": True})
    assert api.recover(owned["actionId"], "session") == {"status": "unknown"}
    events = [body for path, body in calls if path.endswith("events")]
    assert events[0] == events[1] and effects == ["write"]
    api.close()


def test_changed_input_and_request_key_conflicts_are_rejected(tmp_path):
    api = client(tmp_path, grant)
    owned = action()
    owned["input"]["accountId"] = "other"
    with pytest.raises(ExecutionError, match="ACTION_INPUT_HASH_MISMATCH"):
        api.context("session", owned)
    api._post("/executor/claim", {"a": 1}, "one")
    with pytest.raises(ExecutionError, match="REQUEST_KEY_CONFLICT"):
        api._post("/executor/claim", {"a": 2}, "one")
    api.close()


def test_session_secret_generated_and_persisted_not_self_granted(tmp_path):
    requests = []
    def server(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"executionSessionId": "new-session"})
    api = client(tmp_path, server)
    metadata = {"clientInstance": "test", "protocolVersion": "1", "resources": ["device:d"],
                "operations": ["publish_one"], "shopPks": [4]}
    api.register(request_key="registration", **metadata)
    api.register(request_key="registration", **metadata)
    assert len(requests) == 1 and len(requests[0]["sessionToken"]) >= 32
    assert api._session("new-session")["sessionToken"] == requests[0]["sessionToken"]
    api.close()


def test_success_evidence_is_durable_hash_checked_and_exportable(tmp_path):
    requests = []
    def server(request):
        requests.append(json.loads(request.content))
        return grant(request)
    api = client(tmp_path, server)
    ctx = api.context("session", action())
    observed = {"deviceReady": True, "observedAccountIds": ["a"]}
    ctx.finish("precheck_passed", facts=observed)
    reference = requests[-1]["evidenceRefs"][0]
    exported = DurableJournal(tmp_path / "receipt.json").export_evidence(reference)
    assert exported["receipt"]["facts"] == observed
    assert input_hash(exported["receipt"]) == exported["sha256"]
    with api.journal.transaction() as data:
        data["evidence"][exported["sha256"]]["receipt"]["facts"]["deviceReady"] = False
    with pytest.raises(ExecutionError, match="EVIDENCE_UNAVAILABLE_OR_CHANGED"):
        api.journal.export_evidence(reference)
    api.close()


def test_manifest_submit_lost_response_uses_same_request_id_and_normalized_body(tmp_path):
    calls = []
    def server(request):
        calls.append(json.loads(request.content))
        assert request.url.path == "/tts/v2/daily-video/batches"
        if len(calls) == 1:
            raise httpx.ReadTimeout("lost response", request=request)
        return httpx.Response(200, json={"batchId": "batch"})
    api = client(tmp_path, server)
    preview = {"businessDate": "2026-11-29", "storePlans": [], "manifestHash": "server-hash",
               "serverTime": "not part of manifest", "plannedCount": 20, "requestId": "old-preview-id"}
    with pytest.raises(ExecutionError):
        api.submit(preview, request_key="create-batch")
    assert api.submit(preview, request_key="create-batch") == {"batchId": "batch"}
    assert calls[0] == calls[1]
    assert "serverTime" not in calls[0] and "plannedCount" not in calls[0]
    assert calls[0]["requestId"] != "old-preview-id"
    api.close()


def test_preview_client_path_is_registered_in_actual_api_router(tmp_path):
    from tts_erp_v2.api.v2.daily_video import router
    preview_route = next(route for route in router.routes if route.name == "preview")
    def server(request):
        assert request.url.path.removeprefix("/tts") == preview_route.path
        assert request.method in preview_route.methods
        return httpx.Response(200, json={"manifestHash": "normalized"})
    api = client(tmp_path, server)
    assert api.preview({"businessDate": "2026-11-29", "storePlans": []}, request_key="preview") == {"manifestHash": "normalized"}
    api.close()
