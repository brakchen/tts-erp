from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from tts_erp_v2.db.models.publishing_daily import DailyVideoTask
from tts_erp_v2.publishing.daily import inventory_service as inv
from tts_erp_v2.publishing.daily import service
from tts_erp_v2.publishing.daily.domain import DailyError

from .test_inventory_dispatch import worker
from .test_inventory_plan import probed
from .test_inventory_scope import ACTOR, scope  # noqa: F401

pytestmark = pytest.mark.domain_publishing


def claimed(db):
    row, request = probed(db)
    inv.commit_plan(db, ACTOR, request)
    session = worker(db)
    action = service.claim_work(db, ACTOR, session)["action"]
    params = {**session, **{k: action[k] for k in ("actionId", "ownerGeneration", "inputHash", "controlVersion")}}
    data = action["input"]
    facts = {**data, "observedSerial": data["deviceSerial"], "observedAccount": data["expectedAccount"],
             "runId": "TEST_run", "prepared": True}
    return params, facts, db.get(DailyVideoTask, UUID(action["videoTaskId"]))


def permit(db, params, step):
    return service.authorize_step(db, ACTOR, {**params, "requestId": str(uuid4()), "stepId": step})


def observe(db, params, seq, step, result):
    return service.append_events(db, ACTOR, {**params, "requestId": str(uuid4()), "eventId": str(uuid4()),
        "kind": "observation", "sequence": seq, "facts": {"stepId": step, "result": result}})


def prepared(db):
    params, facts, task = claimed(db)
    for i, step in enumerate(("ensure_account", "prepare"), 1):
        permit(db, params, step)
        observe(db, params, i, step, facts)
    return params, facts, task


def test_submit(db_session, scope, monkeypatch):
    db = db_session
    params, facts, task = prepared(db)
    with pytest.raises(DailyError):
        permit(db, params, "submit")
    monkeypatch.setenv("DAILY_INVENTORY_SUBMIT", "1")
    grant = permit(db, params, "submit")
    assert task.submitted_at is None
    with pytest.raises(DailyError):
        permit(db, params, "submit")
    observe(db, params, 3, "submit", {**facts, "clickReturned": True, "grantId": grant["grantId"]})
    assert task.submitted_at and task.publish_status == "submitted_unconfirmed"


def test_account(db_session, scope):
    params, facts, task = claimed(db_session)
    permit(db_session, params, "ensure_account")
    with pytest.raises(DailyError):
        observe(db_session, params, 1, "ensure_account", {**facts, "observedAccount": "wrong"})
    assert task.submitted_at is None


@pytest.mark.parametrize("seconds, count", [(5, 1), (0.05, 0)])
def test_inventory_monotonic_boundary(tmp_path, seconds, count):
    from datetime import UTC, datetime, timedelta

    import httpx

    from tts_erp_v2.publishing.daily.execution_client import ExecutionError

    from .test_execution_client import action, client

    def handler(request):
        now = datetime.now(UTC)
        return httpx.Response(200, json={"granted": True, "controlVersion": 3, "ownerGeneration": 1,
            "grantId": "TEST_grant", "serverNow": now.isoformat(), "expiresAt": (now + timedelta(seconds=seconds)).isoformat()})

    api = client(tmp_path, handler)
    ctx = api.context("session", action(input={"executionMode": "inventory_v2"}))
    calls = []

    def click():
        calls.append(1)
        return {"clickReturned": True}

    if count:
        ctx.step("submit", click, irreversible=True)
        ctx.step("submit", click, irreversible=True)
    else:
        with pytest.raises(ExecutionError):
            ctx.step("submit", click, irreversible=True)
    assert len(calls) == count
