"""Runner contracts: one session per phone, recovery, and local exclusion.

No device is touched: the phone adapter and the API client are fakes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Self
from uuid import uuid4

import pytest

from tts_erp_v2.publishing.daily import client_cli
from tts_erp_v2.publishing.daily import runner as R
from tts_erp_v2.publishing.daily.execution_client import (
    DurableJournal,
    ExecutionError,
    input_hash,
)

pytestmark = [pytest.mark.domain_publishing]

SCOPE = {
    "serial": "TEST_phone",
    "clientInstance": "TEST_node/TEST_phone",
    "resources": ["device:TEST_phone"],
    "operations": list(R.PHONE_OPERATIONS),
    "shopPks": [4],
}
PLANNER = {"stores": [{"shopPk": 4, "accounts": [
    {"accountId": "TEST_account", "accountName": "TEST_user", "deviceSerial": "TEST_phone"},
    {"accountId": "TEST_other", "accountName": "TEST_other_user", "deviceSerial": "TEST_phone"},
]}]}
RUNNER = {
    "clientInstance": "TEST_node",
    "resources": ["device:TEST_phone"],
    "operations": list(R.PHONE_OPERATIONS),
    "shopPks": [4],
}


def _action(operation: str = "precheck_device") -> dict:
    action = {
        "actionId": str(uuid4()), "operation": operation, "ownerGeneration": 1,
        "input": {"deviceSerial": "TEST_phone", "accountId": "TEST_account"}, "lastSequence": 0,
    }
    action["inputHash"] = input_hash(action["input"])
    return action


class FakeContext:
    def __init__(self, action: dict) -> None:
        self.action = action
        self.last_heartbeat_error = None
        self.finished: list[dict] = []
        self.events: list[tuple] = []

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> bool:
        return False

    def event(self, kind: str, facts: dict, *, event_key: str, evidence_refs: list | None = None) -> dict:
        self.events.append((kind, facts))
        return {}

    def finish(self, outcome: str, *, reason_code: str | None = None, facts: dict | None = None,
               evidence_refs: list | None = None) -> dict:
        self.finished.append({"outcome": outcome, "reasonCode": reason_code, "facts": facts or {}})
        return {"accepted": True, "action": {"status": "blocked" if outcome == "blocked" else "settled"}, "batch": {}}


class FakeClient:
    def __init__(self, claims: list | None = None, recovered: dict | None = None) -> None:
        self.claims = list(claims or [])
        self.recovered = dict(recovered or {})
        self.contexts: list[FakeContext] = []
        self.reconciles: list[dict] = []
        self.registered: list[dict] = []
        self.closed = False

    def register(self, *, request_key: str, **metadata: object) -> dict:
        self.registered.append({"key": request_key, **metadata})
        return {"executionSessionId": "TEST_session"}

    def ensure_batch(self, business_date: str) -> dict:
        return {"batchId": "TEST_batch", "businessDate": business_date}

    def claim(self, session_id: str, *, request_key: str) -> dict:
        if self.claims:
            return self.claims.pop(0)
        return {"status": "wait", "reason": "NO_ELIGIBLE_WORK", "retryAfterSeconds": 0.01}

    def context(self, session_id: str, action: dict) -> FakeContext:
        context = FakeContext(action)
        self.contexts.append(context)
        return context

    def recover(self, action_id: str, session_id: str) -> dict:
        return self.recovered[action_id]

    def reconcile(self, action_id: str, *, facts: dict, evidence_refs: list, request_key: str) -> dict:
        self.reconciles.append({"actionId": action_id, "facts": facts, "evidenceRefs": evidence_refs})
        return {}

    def close(self) -> None:
        self.closed = True


def _device(tmp_path: Path, client: FakeClient, *, execute_fn=None) -> R.DeviceRunner:
    journal = DurableJournal(tmp_path / "journal.json")
    return R.DeviceRunner(
        scope=SCOPE, client=client, journal=journal, adapter={"lockDirectory": str(tmp_path / "locks")},
        status=R.DeviceStatus(tmp_path / "status", "TEST_phone"), lock_directory=tmp_path / "locks",
        execute_fn=execute_fn or (lambda context, config, dry_run=False: {"outcome": "precheck_passed", "facts": {}}),
    )


def _status(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "status" / "TEST_phone.json").read_text(encoding="utf-8"))


def test_device_scopes_create_one_session_per_phone():
    scopes = R.device_scopes(PLANNER, RUNNER)
    assert [scope["serial"] for scope in scopes] == ["TEST_phone"]
    assert scopes[0]["resources"] == ["device:TEST_phone"]
    assert scopes[0]["clientInstance"] == "TEST_node/TEST_phone"
    assert scopes[0]["shopPks"] == [4]


def test_device_scopes_reject_a_resource_the_node_did_not_declare():
    narrowed = {**RUNNER, "resources": []}
    with pytest.raises(ValueError, match="RUNNER_RESOURCES_MISSING"):
        R.device_scopes(PLANNER, narrowed)
    with pytest.raises(ValueError, match="UNKNOWN_DEVICE"):
        R.device_scopes(PLANNER, RUNNER, only=["TEST_missing"])


def test_run_executes_the_claimed_action_then_exits_when_idle(tmp_path):
    client = FakeClient(claims=[{"status": "action", "action": _action()}])
    result = _device(tmp_path, client).run(idle_exit=0.2, max_runtime=10)
    assert result["ok"] is True
    assert result["reason"] == "NO_WORK"
    assert client.contexts[0].finished[0]["outcome"] == "precheck_passed"
    assert _status(tmp_path)["done"] == 1
    assert client.closed is True


def test_execute_failure_is_reported_as_unknown_never_retried(tmp_path):
    def explode(context, config, dry_run=False):
        raise ExecutionError("ADAPTER_RESULT_MISSING")

    client = FakeClient(claims=[{"status": "action", "action": _action("publish_one")}])
    _device(tmp_path, client, execute_fn=explode).run(idle_exit=0.2, max_runtime=10)
    assert client.contexts[0].finished == [
        {"outcome": "unknown", "reasonCode": "ADAPTER_RESULT_MISSING", "facts": {}}
    ]


def test_recovery_reconciles_an_orphaned_action_with_local_evidence(tmp_path):
    journal = DurableJournal(tmp_path / "journal.json")
    action = _action("verify_submission")
    with journal.transaction() as data:
        data["requests"][f"{action['actionId']}:{action['ownerGeneration']}:finish"] = {"body": {}}
        data["actions"][action["actionId"]] = {"sessionId": "TEST_session", "action": action}
    client = FakeClient(recovered={
        action["actionId"]: {"action": {**action, "status": "orphaned", "writeIntent": False}},
    })
    device = R.DeviceRunner(
        scope=SCOPE, client=client, journal=journal, adapter={"lockDirectory": str(tmp_path / "locks")},
        status=R.DeviceStatus(tmp_path / "status", "TEST_phone"), lock_directory=tmp_path / "locks",
    )
    device.session_id = "TEST_session"
    assert device.recover() == 1
    entry = client.reconciles[0]
    assert entry["facts"] == {
        "executorStopped": True, "noInFlight": True, "controlReturned": True, "reasonCode": "RUNNER_RESTARTED",
    }
    assert entry["evidenceRefs"][0].startswith("urn:tts-daily:evidence:sha256:")
    with journal.transaction() as data:
        assert data["reconcileAttempts"][action["actionId"]] == 1


def test_recovery_stops_after_the_reconcile_budget(tmp_path):
    journal = DurableJournal(tmp_path / "journal.json")
    action = _action()
    with journal.transaction() as data:
        data["actions"][action["actionId"]] = {"sessionId": "TEST_session", "action": action}
        data["reconcileAttempts"] = {action["actionId"]: R.MAX_RECONCILE_ATTEMPTS}
    client = FakeClient(recovered={action["actionId"]: {"action": {**action, "status": "orphaned"}}})
    device = R.DeviceRunner(
        scope=SCOPE, client=client, journal=journal, adapter={"lockDirectory": str(tmp_path / "locks")},
        status=R.DeviceStatus(tmp_path / "status", "TEST_phone"), lock_directory=tmp_path / "locks",
    )
    device.session_id = "TEST_session"
    assert device.recover() == 0
    assert client.reconciles == []


def test_recovery_skips_actions_already_seen_terminal(tmp_path):
    journal = DurableJournal(tmp_path / "journal.json")
    action = _action()
    with journal.transaction() as data:
        data["actions"][action["actionId"]] = {
            "sessionId": "TEST_session", "action": action, "settledGeneration": action["ownerGeneration"],
        }
    client = FakeClient()  # any request would raise: recover() has no entry for this action
    device = R.DeviceRunner(
        scope=SCOPE, client=client, journal=journal, adapter={"lockDirectory": str(tmp_path / "locks")},
        status=R.DeviceStatus(tmp_path / "status", "TEST_phone"), lock_directory=tmp_path / "locks",
    )
    device.session_id = "TEST_session"
    assert device.recover() == 0
    assert client.reconciles == []


def test_recovery_never_settles_another_phone_s_action(tmp_path):
    journal = DurableJournal(tmp_path / "journal.json")
    action = _action()
    action["deviceSerial"] = "TEST_other_phone"
    with journal.transaction() as data:
        data["actions"][action["actionId"]] = {"sessionId": "TEST_session", "action": action}
    client = FakeClient(recovered={action["actionId"]: {"action": {**action, "status": "leased"}}})
    device = R.DeviceRunner(
        scope=SCOPE, client=client, journal=journal, adapter={"lockDirectory": str(tmp_path / "locks")},
        status=R.DeviceStatus(tmp_path / "status", "TEST_phone"), lock_directory=tmp_path / "locks",
    )
    device.session_id = "TEST_session"
    assert device.recover() == 0
    assert client.contexts == []
    assert client.reconciles == []


def test_a_second_runner_for_the_same_phone_is_refused(tmp_path):
    holder = R._DeviceLock(tmp_path / "locks", "TEST_phone")
    assert holder.acquire() is True
    try:
        client = FakeClient()
        result = _device(tmp_path, client).run(idle_exit=0.2, max_runtime=10)
    finally:
        holder.release()
    assert result == {"serial": "TEST_phone", "ok": False, "code": "DEVICE_ALREADY_RUNNING"}
    assert client.registered == []


def test_a_revoked_grant_registers_a_fresh_session(tmp_path):
    class RevokingClient(FakeClient):
        def __init__(self) -> None:
            super().__init__()
            self.revoked = False

        def claim(self, session_id, *, request_key):
            if not self.revoked:
                self.revoked = True
                raise ExecutionError("EXECUTOR_GRANT_REVOKED")
            return {"status": "wait", "reason": "NO_ELIGIBLE_WORK", "retryAfterSeconds": 0.01}

    client = RevokingClient()
    _device(tmp_path, client).run(idle_exit=0.2, max_runtime=10)
    assert len(client.registered) == 2
    assert client.registered[0]["key"] != client.registered[1]["key"]


def test_print_plan_needs_no_credentials(tmp_path, monkeypatch, capsys):
    planner = tmp_path / "planner.json"
    runner = tmp_path / "runner.json"
    adapter = tmp_path / "adapter.json"
    for path, value in ((planner, PLANNER), (runner, RUNNER), (adapter, {"lockDirectory": str(tmp_path)})):
        path.write_text(json.dumps(value), encoding="utf-8")
    monkeypatch.delenv("TTS_ERP_URL", raising=False)
    monkeypatch.delenv("TTS_ERP_EXECUTOR_TOKEN", raising=False)
    code = client_cli.main(["run", "--planner", str(planner), "--runner", str(runner),
                            "--adapter", str(adapter), "--print-plan"])
    printed = json.loads(capsys.readouterr().out)
    assert code == 0
    assert printed["executed"] is False
    assert [item["serial"] for item in printed["devices"]] == ["TEST_phone"]
