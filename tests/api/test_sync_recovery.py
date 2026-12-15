from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from tts_erp_v2.sync_worker import queue

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]
NAME = "fx.sync"


def headers(key):
    return {"Authorization": f"Bearer {key}", "X-Requested-With": "tts-erp"}


def test_recovery(api_client, db_engine, admin_key, readwrite_key, monkeypatch):
    factory = sessionmaker(bind=db_engine)
    rid = queue.submit(factory, NAME, "manual")
    root = f"/v2/admin/sync-jobs/{NAME}/runs/{rid}"
    admin = headers(admin_key)

    def post(action, **body):
        return api_client.post(root + "/" + action, headers=admin, json=body)

    def detail():
        return api_client.get(root, headers=admin).json()

    claim = queue.claim(factory, NAME)
    assert claim and claim[0] == rid
    token = claim[1]
    stop = {"claim_id": token, "stop_evidence": "TEST_process_exited"}
    decision = dict(
        **stop,
        outcome="failed",
        failures=1,
        audit_evidence="TEST_audit",
        business_evidence="TEST_key",
        external_evidence="TEST_external",
    )
    assert detail()["heartbeat_at"] is None
    assert detail()["recovery_action"] == "review"
    assert (
        api_client.get(root, headers=headers(readwrite_key)).json()["recovery_action"]
        is None
    )
    assert post("resolve", **decision).status_code == 409
    assert (
        api_client.post(
            root + "/review", headers=headers(readwrite_key), json=stop
        ).status_code
        == 403
    )
    assert (
        post("review", claim_id=str(uuid4()), stop_evidence="TEST").status_code == 409
    )
    assert post("review", **stop).status_code == 200
    with pytest.raises(queue.Busy):
        queue.submit(factory, NAME, "cli")
    assert post("resolve", **{**decision, "external_evidence": " "}).status_code == 422
    assert post("resolve", **decision).status_code == 200
    assert post("resolve", **decision).status_code == 409
    assert detail()["status"] == "failed"
    assert detail()["recovery_action"] == "replay"
    assert not queue.progress(factory, rid, token, "late")
    assert not queue.finish(factory, rid, token, "succeeded", 1, 0)
    assert queue.claim(factory, NAME) is None
    replay = {"claim_id": token, "reason": "TEST_replay"}
    response = post("replay", **replay)
    assert response.status_code == 200, response.text
    new = response.json()
    assert detail()["recovery_action"] is None
    assert new["run_id"] != rid and new["replay_of"] == rid
    assert post("replay", **replay).status_code == 409
    with db_engine.begin() as c:
        assert c.execute(
            text(
                "select action from integration.sync_run_reviews where run_id=:id order by id"
            ),
            {"id": rid},
        ).scalars().all() == ["review", "failed", "replay"]
    assert (
        api_client.post(
            f"/v2/admin/sync-jobs/{NAME}/runs/{new['run_id']}/cancel",
            headers=admin,
            json={"reason": "TEST_cleanup"},
        ).status_code
        == 200
    )
    assert post("replay", **replay).status_code == 409


def test_live_child_blocks_recovery_even_if_pulse_stalls(
    api_client, admin_key, db_engine, monkeypatch
):
    from threading import Event

    from tts_erp_v2.sync_worker import ownership

    factory = sessionmaker(bind=db_engine)
    rid = queue.submit(factory, NAME, "manual")
    _, token = queue.claim(factory, NAME)
    root = f"/v2/admin/sync-jobs/{NAME}/runs/{rid}"
    admin = headers(admin_key)
    evidence = {"claim_id": token, "stop_evidence": "TEST_old_parent_gone"}
    pulse = Event()
    original = ownership.progress

    def notify(*args):
        result = original(*args)
        if result:
            pulse.set()
        return result

    monkeypatch.setattr(ownership, "progress", notify)
    monkeypatch.setattr(ownership, "HEARTBEAT_SECONDS", 0.05)
    with ownership.execution_guard(factory, rid, token):
        with factory.begin() as transaction:
            transaction.execute(text("select 1"))
            assert pulse.wait(5)
            data = api_client.get(root, headers=admin).json()
            assert (
                data["heartbeat_at"] and data["worker_instance"] and data["child_pid"]
            )
        monkeypatch.setattr(ownership, "INSTANCE", "TEST_new_parent")
        assert queue.claim(factory, NAME) is None
        assert not queue.finish(factory, rid, str(uuid4()), "failed", 0, 1)
        assert not queue.progress(factory, rid, str(uuid4()), "stale")
        response = api_client.post(root + "/review", headers=admin, json=evidence)
        assert response.status_code == 409 and "owns" in response.text
        with pytest.raises(queue.Busy):
            queue.submit(factory, NAME, "manual")
    # Even a dropped advisory connection does not make an existing local PID safe.
    assert (
        api_client.post(root + "/review", headers=admin, json=evidence).status_code
        == 409
    )
    with pytest.raises(RuntimeError, match="already started"):
        queue.execute(factory, rid, token)
    assert queue.finish(factory, rid, token, "succeeded", 1, 0)


def test_commit_then_child_crash(api_client, admin_key, db_engine, monkeypatch):
    from tts_erp_v2.jobs.exchangerate import sync
    from tts_erp_v2.jobs.runner import run_job

    factory = sessionmaker(bind=db_engine)
    rid = queue.submit(factory, NAME, "scheduled")

    def business(session):
        with run_job(session, job_name=NAME):
            return {"status": "fetched"}

    def crash(*args):
        raise RuntimeError("TEST_crash_after_commit")

    def child(cmd, check):
        queue.execute(factory, int(cmd[-1]), cmd[-2])

    monkeypatch.setattr(sync, queue.JOBS[NAME].entrypoint, business)
    monkeypatch.setattr(queue, "finish", crash)
    monkeypatch.setattr(queue.subprocess, "run", child)
    with pytest.raises(RuntimeError, match="TEST_crash"):
        queue.dispatch(factory, NAME)
    root = f"/v2/admin/sync-jobs/{NAME}/runs/{rid}"
    admin = headers(admin_key)
    before = api_client.get(root, headers=admin).json()
    assert (
        before["status"] == "needs_review"
        and before["targets"][0]["attempts"][0]["status"] == "succeeded"
    )
    assert queue.claim(factory, NAME) is None
    with pytest.raises(queue.Busy):
        queue.submit(factory, NAME, "manual")
    proof = {
        "claim_id": before["claim_id"],
        "outcome": "succeeded",
        "failures": 0,
        "stop_evidence": "TEST_exit",
        "audit_evidence": "TEST_audit",
        "business_evidence": "TEST_key",
        "external_evidence": "TEST_upstream",
    }
    assert (
        api_client.post(root + "/resolve", headers=admin, json=proof).status_code == 409
    )
    # Simulate the original process disappearing after its transaction committed.
    with db_engine.begin() as c:
        c.execute(
            text(
                "update integration.sync_runs set child_pid=2147483647 where id=:id and status='needs_review' and claim_id=:token"
            ),
            {"id": rid, "token": before["claim_id"]},
        )
    assert (
        api_client.post(root + "/resolve", headers=admin, json=proof).status_code == 200
    )
    after = api_client.get(root, headers=admin).json()
    assert after["status"] == "succeeded" and after["targets"] == before["targets"]
    assert (
        api_client.post(
            root + "/replay",
            headers=admin,
            json={"claim_id": before["claim_id"], "reason": "TEST"},
        ).status_code
        == 409
    )


def test_legacy_requires_manual_stop_proof(api_client, admin_key, db_engine):
    with db_engine.begin() as c:
        rid = c.scalar(
            text("""INSERT INTO integration.sync_runs(job_name,source,targets,status,started_at)
        VALUES ('fx.sync','manual',ARRAY['system'],'running',now()-interval '1 year') RETURNING id""")
        )
    root = f"/v2/admin/sync-jobs/{NAME}/runs/{rid}"
    admin = headers(admin_key)
    detail = api_client.get(root, headers=admin).json()
    assert detail["status"] == "running" and detail["heartbeat_at"] is None
    assert (
        api_client.post(
            root + "/review", headers=admin, json={"claim_id": None}
        ).status_code
        == 422
    )
    proof = {"claim_id": None, "stop_evidence": "TEST_stopped"}
    assert (
        api_client.post(root + "/review", headers=admin, json=proof).status_code == 200
    )
    assert (
        api_client.post(
            root + "/resolve",
            headers=admin,
            json=dict(
                **proof,
                outcome="succeeded",
                failures=0,
                audit_evidence="TEST_audit",
                business_evidence="TEST_business",
                external_evidence="TEST_remote",
            ),
        ).status_code
        == 200
    )


def test_drain_prevents_new_work(db_engine):
    from threading import Event

    from tts_erp_v2.sync_worker import scheduler

    stopping = Event()
    stopping.set()

    def unavailable():
        pytest.fail("opened DB while draining")

    scheduler._make_executor(queue.JOBS[NAME], unavailable, stopping)()
    queue.dispatch(unavailable, NAME, stopping)


def test_competing_decisions_record_only_one(db_engine):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from fastapi import HTTPException, Request

    from tts_erp_v2.api.v2.sync_runs import Resolution, resolve_run

    factory = sessionmaker(bind=db_engine)
    with db_engine.begin() as c:
        rid = c.scalar(
            text("""INSERT INTO integration.sync_runs(job_name,source,targets,status)
          VALUES ('fx.sync','manual',ARRAY['system'],'needs_review') RETURNING id""")
        )
    barrier = Barrier(2)

    def decide(outcome):
        request = Request(
            {
                "type": "http",
                "api_key_role": "admin",
                "username": "TEST_" + outcome,
                "headers": [],
            }
        )
        evidence = Resolution(
            claim_id=None,
            outcome=outcome,
            failures=int(outcome == "failed"),
            stop_evidence="TEST_exit",
            audit_evidence="TEST_audit",
            business_evidence="TEST_key",
            external_evidence="TEST_external",
        )
        with factory() as session:
            barrier.wait(10)
            try:
                return resolve_run(request, NAME, rid, evidence, session).status
            except HTTPException as error:
                assert error.status_code == 409
                return None

    with ThreadPoolExecutor(2) as pool:
        results = list(filter(None, pool.map(decide, ["succeeded", "failed"])))
    assert len(results) == 1
    with db_engine.connect() as c:
        assert c.execute(
            text("""SELECT r.status,a.action,a.actor FROM integration.sync_runs r
            JOIN integration.sync_run_reviews a ON r.id=a.run_id WHERE r.id=:id"""),
            {"id": rid},
        ).one() == (results[0], results[0], "user:TEST_" + results[0])


@pytest.mark.parametrize(
    "name,audit_status",
    [("spu.image_mirror", "succeeded"), ("raw.cold_archive", "failed")],
)
def test_partial_system_resolution(
    api_client, db_engine, admin_key, name, audit_status
):
    factory = sessionmaker(bind=db_engine)
    rid = queue.submit(factory, name, "manual")
    root = f"/v2/admin/sync-jobs/{name}/runs/{rid}"
    admin = headers(admin_key)
    _, token = queue.claim(factory, name)
    stop = {"claim_id": token, "stop_evidence": "TEST_stopped"}
    assert (
        api_client.post(root + "/review", headers=admin, json=stop).status_code == 200
    )
    proof = dict(
        **stop,
        outcome="partial",
        failures=0,
        audit_evidence="TEST_audit",
        business_evidence="TEST_verified",
        external_evidence="TEST_objects",
    )
    assert (
        api_client.post(root + "/resolve", headers=admin, json=proof).status_code == 409
    )
    with db_engine.begin() as c:
        c.execute(
            text("""insert into integration.sync_jobs
            (job_name,status,finished_at,rows_total,rows_inserted,rows_failed,extra)
            values (:name,:audit_status,now(),5,2,1,
            jsonb_build_object('queue_run_id',cast(:rid as bigint),'queue_attempt',1))"""),
            {"name": name, "rid": rid, "audit_status": audit_status},
        )
    response = api_client.post(root + "/resolve", headers=admin, json=proof)
    assert response.status_code == 200
    run = response.json()
    assert (run["status"], run["successes"], run["failures"]) == ("partial", 0, 0)
    assert api_client.get(root, headers=admin).json()["recovery_action"] is None
