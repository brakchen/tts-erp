from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from tts_erp_v2.sync_worker import queue

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]
FX = "fx.sync"
BASE = "/v2/admin/sync-jobs"


@pytest.fixture
def headers(readwrite_key):
    return {"Authorization": f"Bearer {readwrite_key}", "X-Requested-With": "tts-erp"}


def seed(engine, name=FX, status="succeeded", targets=None):
    with engine.begin() as c:
        return c.scalar(
            text("""INSERT INTO integration.sync_runs(job_name,source,targets,status)
            VALUES (:name,'manual',:targets,:status) RETURNING id"""),
            {"name": name, "targets": targets or ["system"], "status": status},
        )


def test_list_cancel(api_client, db_engine, headers, readonly_key):
    url = f"{BASE}/{FX}/runs"
    old = seed(db_engine)
    rid = seed(db_engine, status="queued")
    jobs = api_client.get("/v2/sync/jobs", headers=headers).json()["jobs"]
    assert next(j for j in jobs if j["job_name"] == FX)["latest_run"] == {
        "run_id": rid,
        "source": "manual",
        "status": "queued",
    }
    path = f"{url}/{rid}"
    denied = {"Authorization": f"Bearer {readonly_key}"}
    assert api_client.get(url, headers=denied).status_code == 403
    assert (
        api_client.post(
            path + "/cancel", headers=denied, json={"reason": "TEST"}
        ).status_code
        == 403
    )
    assert api_client.get(url + "?limit=101", headers=headers).status_code == 422
    page = api_client.get(url + "?limit=1", headers=headers).json()
    assert page["next_cursor"] == rid
    assert page["items"][0]["actions"] == ["cancel"]
    assert (
        api_client.get(url + f"?cursor={rid}", headers=headers).json()["items"][0][
            "run_id"
        ]
        == old
    )
    for suffix in ("", "/cancel"):
        wrong = f"{BASE}/analytics.shop_fee_rate/runs/{rid}" + suffix
        response = (
            api_client.post(wrong, headers=headers, json={"reason": "TEST"})
            if suffix
            else api_client.get(wrong, headers=headers)
        )
        assert response.status_code == 404
    assert (
        api_client.post(
            path + "/cancel", headers=headers, json={"reason": "  "}
        ).status_code
        == 422
    )
    for reason in ("TEST_first", "TEST_repeat"):
        response = api_client.post(
            path + "/cancel", headers=headers, json={"reason": reason}
        )
        assert response.status_code == 200 and response.json()["status"] == "cancelled"
    with db_engine.connect() as c:
        row = c.execute(
            text(
                "select actor,reason from integration.sync_run_cancellations where run_id=:id"
            ),
            {"id": rid},
        ).one()
        assert row.actor and row.reason == "TEST_first"
    detail = api_client.get(path, headers=headers).json()
    assert (
        detail["finished_at"]
        and not detail["actions"]
        and "TEST_first" not in str(detail)
    )
    with pytest.raises(RuntimeError, match="cancelled"):
        queue.wait_for_run(sessionmaker(bind=db_engine), rid, 1)
    assert (
        api_client.post(
            f"{url}/{old}/cancel", headers=headers, json={"reason": "TEST"}
        ).status_code
        == 409
    )


@pytest.mark.parametrize(
    "name,target", [(FX, "system"), ("tiktok.orders", "TEST_shop")]
)
def test_detail_whitelist(api_client, headers, db_engine, name, target):
    import json

    rid = seed(db_engine, name, targets=[target])
    with db_engine.begin() as c:
        for attempt in [2, 1, 3]:
            system = (name == FX) != (attempt == 3)
            extra = (
                {"queue_run_id": rid, "queue_attempt": attempt}
                if system
                else {"run_id": rid, "attempt": attempt, "shop_id": target}
            )
            extra["reason"] = "TEST_secret"
            c.execute(
                text("""insert into integration.sync_jobs(job_name,status,extra,error_message)
            values (:n,'failed',cast(:e as jsonb),'TEST_stack')"""),
                {"n": name, "e": json.dumps(extra)},
            )
    response = api_client.get(f"{BASE}/{name}/runs/{rid}", headers=headers)
    assert response.status_code == 200
    assert "TEST_secret" not in response.text and "TEST_stack" not in response.text
    attempts = response.json()["targets"][0]["attempts"]
    assert [a["attempt"] for a in attempts] == [1, 2]


def test_cancel_races_dispatch(api_client, headers, db_engine, monkeypatch):
    factory = sessionmaker(bind=db_engine)
    barrier = Barrier(2)
    calls = []
    rid = seed(db_engine, status="queued")

    def child(cmd, check):
        calls.append(int(cmd[-1]))
        with db_engine.begin() as c:
            c.execute(
                text(
                    "update integration.sync_runs set status='succeeded',finished_at=now() where id=:id and status='running'"
                ),
                {"id": rid},
            )

    monkeypatch.setattr(queue.subprocess, "run", child)

    def dispatch():
        barrier.wait(10)
        queue.dispatch(factory, FX)

    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(dispatch)
        barrier.wait(10)
        response = api_client.post(
            f"{BASE}/{FX}/runs/{rid}/cancel",
            headers=headers,
            json={"reason": "TEST_race"},
        )
        future.result()
    assert (response.status_code, calls) in [(200, []), (409, [rid])]


def test_cancel_keeps_business_health(api_client, db_engine, headers):
    from sqlalchemy.orm import Session

    from scripts.watchdog_sync import _recent_runs
    from tts_erp_v2.api.v2.sync_status import _latest_sync_jobs

    def snapshot():
        with Session(db_engine) as s:
            last = _latest_sync_jobs(s).get(FX)
            return last.id if last else None, [j.id for j in _recent_runs(s, FX)]

    before = snapshot()
    rid = seed(db_engine, status="queued")
    url = f"{BASE}/{FX}/runs/{rid}/cancel"
    assert (
        api_client.post(
            url, headers=headers, json={"reason": "TEST_health"}
        ).status_code
        == 200
    )
    assert snapshot() == before


def test_cancel_cookie_requires_csrf():
    from fastapi import HTTPException, Request

    from tts_erp_v2.api.v2.sync_runs import Cancel, cancel_run

    request = Request(
        {
            "type": "http",
            "headers": [],
            "auth_method": "cookie",
            "username": "TEST_actor",
        }
    )
    with pytest.raises(HTTPException) as exc:
        cancel_run(request, FX, 1, Cancel(reason="TEST_reason"), None)
    assert exc.value.status_code == 403


def test_audit_error_rolls_back_cancel(db_session):
    from fastapi import Request
    from sqlalchemy import event

    from tts_erp_v2.api.v2.sync_runs import Cancel, cancel_run

    factory = sessionmaker(
        bind=db_session.connection(), join_transaction_mode="create_savepoint"
    )
    rid = queue.submit(factory, FX, "manual")
    request = Request({"type": "http", "headers": [], "username": "TEST_operator"})

    def reject_audit(state):
        if "INSERT INTO integration.sync_run_cancellations" in str(state.statement):
            raise RuntimeError("TEST_audit_error")

    with factory() as session:
        event.listen(session, "do_orm_execute", reject_audit)
        with pytest.raises(RuntimeError, match="TEST_audit_error"):
            cancel_run(request, FX, rid, Cancel(reason="TEST_reason"), session)
    with factory() as session:
        assert (
            session.scalar(
                text("SELECT status FROM integration.sync_runs WHERE id=:id"),
                {"id": rid},
            )
            == "queued"
        )


@pytest.mark.parametrize(
    "failed,reason", [(2, "部分图片镜像失败"), (0, "本批无镜像写入")]
)
def test_mirror_counts(api_client, headers, db_engine, failed, reason):
    name = "spu.image_mirror"
    rid = seed(db_engine, name, "partial" if failed else "succeeded")
    with db_engine.begin() as c:
        c.execute(
            text("""INSERT INTO integration.sync_jobs
                (job_name,status,rows_total,rows_inserted,rows_failed,extra)
                VALUES (:name,'succeeded',7,0,:failed,
                jsonb_build_object('queue_run_id',cast(:rid as bigint),'queue_attempt',1))"""),
            {"name": name, "failed": failed, "rid": rid},
        )
    response = api_client.get(f"{BASE}/{name}/runs/{rid}", headers=headers)
    assert response.status_code == 200
    (attempt,) = response.json()["targets"][0]["attempts"]
    assert (
        attempt["rows_total"],
        attempt["rows_inserted"],
        attempt["rows_failed"],
    ) == (7, 0, failed)
    assert attempt["reason"] == reason
    assert attempt["display_status"] == ("partial" if failed else "succeeded")
    jobs = api_client.get("/v2/sync/jobs", headers=headers).json()["jobs"]
    current = next(j for j in jobs if j["job_name"] == name)
    assert current["is_exception"] is bool(failed)


@pytest.fixture
def forecast_run(db_engine):
    name = "analytics.profit_forecast"
    rid = seed(db_engine, name)
    try:
        yield name, rid
    finally:
        with db_engine.begin() as c:
            c.execute(
                text("""DELETE FROM integration.sync_jobs
                WHERE job_name=:name AND extra->>'queue_run_id'=:rid"""),
                {"name": name, "rid": str(rid)},
            )
            c.execute(
                text(
                    "DELETE FROM integration.sync_runs WHERE job_name=:name AND id=:rid"
                ),
                {"name": name, "rid": rid},
            )


def test_forecast_business_keys_are_separate_from_queue_id(
    api_client, headers, db_engine, forecast_run
):
    import json
    from uuid import uuid4

    name, rid = forecast_run
    daily, hourly, shadow = [str(uuid4()) for _ in range(3)]
    extra = {
        "queue_run_id": rid,
        "queue_attempt": 1,
        "run_id": daily,
        "intraday": {"run_id": hourly},
        "shadow_run_id": shadow,
        "model": "TEST_private",
    }
    with db_engine.begin() as c:
        c.execute(
            text("""insert into integration.sync_jobs(job_name,status,extra)
            values (:name,'succeeded',cast(:data as jsonb))"""),
            {"name": name, "data": json.dumps(extra)},
        )
    response = api_client.get(f"{BASE}/{name}/runs/{rid}", headers=headers)
    assert response.status_code == 200 and "TEST_private" not in response.text
    body = response.json()
    assert body["run_id"] == rid
    (attempt,) = body["targets"][0]["attempts"]
    assert attempt["forecast_run_ids"] == {
        "daily": daily,
        "intraday": hourly,
        "shadow": shadow,
    }
