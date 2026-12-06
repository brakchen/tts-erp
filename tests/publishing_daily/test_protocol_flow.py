"""Actual SDK -> FastAPI -> PostgreSQL; external device observations are simulated."""
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2.daily_video import router
from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyEvent,
    DailyVideoTask,
)
from tts_erp_v2.publishing.daily.domain import OPERATIONS
from tts_erp_v2.publishing.daily.execution_client import DurableJournal, ExecutionClient
from tts_erp_v2.publishing.daily.manifest import (
    Account,
    Source,
    build_manifest,
    build_store_plan,
)

pytestmark = [pytest.mark.domain_publishing]


@pytest.mark.parametrize("first_read", ["verify_submission", "scan_link_candidates"])
def test_real_sdk_api_daily_flow_and_ui_projection(db_session, tmp_path, first_read):
    app = FastAPI()
    @app.middleware("http")
    async def identity(request, call_next):
        request.scope.update(api_key_role="admin", api_key_hash="TEST_protocol", auth_method="bearer")
        return await call_next(request)
    app.include_router(router)
    app.dependency_overrides[get_session] = lambda: db_session
    browser = TestClient(app)
    resources = ["device:TEST_protocol_phone", "account:TEST_protocol_account", "browser:shop:4", "link:global"]
    assert browser.post("/v2/daily-video/executor-grants", json={"requestId": str(uuid4()),
        "expectedVersion": 0, "actor": "key:TEST_protocol", "resources": resources,
        "operations": sorted(OPERATIONS), "shopPks": [4]}).status_code == 200

    def relay(request):
        response = browser.request(request.method, str(request.url), content=request.content, headers=dict(request.headers))
        return httpx.Response(response.status_code, content=response.content, headers=dict(response.headers))
    sdk = ExecutionClient("https://testserver", "TEST_bearer", DurableJournal(tmp_path / "journal.json"), transport=httpx.MockTransport(relay))
    day = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    source = tmp_path / day
    folder = source / "1234567890123456789"
    folder.mkdir(parents=True)
    (folder / "1.mp4").write_bytes(b"TEST_video_bytes")
    (folder / "越南语TikTok带货文案.txt").write_text("TEST Vietnamese caption #test", encoding="utf-8")
    account = Account("TEST_protocol_account", "test_protocol_user", "TEST_protocol_phone")
    manifest = build_manifest(day, [build_store_plan(4, day, [Source("TEST_source", source, tmp_path)], [account.device_serial])])
    preview = sdk.preview(manifest, request_key="preview")
    assert preview["plannedCount"] == 1
    created = sdk.submit(manifest, request_key="submit-plan")
    batch_id = created["batchId"]
    row = db_session.get(DailyBatch, UUID(batch_id))
    row.policy = {**row.policy, "cutoff": "24:00", "linkWaitSeconds": 0}
    db_session.commit()
    registration = sdk.register(request_key="register", clientInstance="TEST_protocol_client",
        protocolVersion="1", resources=resources, operations=sorted(OPERATIONS), shopPks=[4])
    session_id = registration["executionSessionId"]
    seen = []
    for index in range(10):
        claimed = sdk.claim(session_id, request_key=f"claim-{index}")
        if claimed["status"] == "done":
            break
        assert claimed["status"] == "action", claimed
        action = claimed["action"]
        operation, inputs = action["operation"], action["input"]
        seen.append(operation)
        ctx = sdk.context(session_id, action)
        ctx.heartbeat()
        facts = {"accountId": account.account_id, "deviceSerial": account.device_serial, "noInFlight": True}
        if operation == "precheck_device":
            facts.update(deviceReady=True, observedAccountIds=[account.account_id], screenOriginals={"brightness": 15})
            ctx.step("observe", lambda: facts)  # noqa: B023
            result = ctx.finish("precheck_passed", facts=facts)
        elif operation == "publish_one":
            ctx.step("prepare", lambda: {"prepared": True, **facts})  # noqa: B023
            ctx.step("submit", lambda: {"submissionAttempted": True, **facts}, irreversible=True)  # noqa: B023
            result = ctx.finish("submitted", facts=facts)
            # Both reads are enqueued by this submission transaction. PG now()
            # gives them the same created_at, so UUID order may legitimately
            # claim either first. Exercise both orders deterministically rather
            # than require an undocumented scheduler preference.
            reads = list(db_session.scalars(select(DailyAction).where(
                DailyAction.batch_id == UUID(batch_id), DailyAction.status == "queued",
                DailyAction.operation.in_(["verify_submission", "scan_link_candidates"]))))
            assert {read.operation for read in reads} == {"verify_submission", "scan_link_candidates"}
            # Later actions also use this transaction's PostgreSQL now(). A
            # wall-clock offset can put these reads after link/audit/closeout
            # when setup is slow, so order against their original DB epoch.
            read_epoch = min(read.created_at for read in reads)
            for read in reads:
                read.created_at = read_epoch - timedelta(seconds=2 if read.operation == first_read else 1)
            db_session.commit()
        elif operation == "verify_submission":
            facts.update(verdict="published", platformVideoId="TEST_protocol_post", musicStatus="original_retained")
            ctx.step("observe", lambda: facts)  # noqa: B023
            result = ctx.finish("published_verified", facts=facts)
        elif operation == "scan_link_candidates":
            expected = inputs["expectedVideos"]
            assert len(expected) == 1
            assert expected[0]["publicationMarker"] in expected[0]["caption"].split()
            facts.update(scanComplete=True, pageCount=1,
                observedAt=datetime.now(UTC).isoformat(), adapterVersion="TEST_protocol_scan",
                rows=[{"platformVideoId": "TEST_protocol_post", "username": item["accountName"],
                       "caption": item["caption"], "createdAt": item["submittedAt"],
                       "linkedProductIds": []} for item in expected])
            ctx.step("read", lambda: facts)  # noqa: B023
            result = ctx.finish("candidates_observed", facts=facts)
            assert result["action"]["result"]["matchedVideoTaskIds"] == [expected[0]["videoTaskId"]]
            assert result["action"]["result"]["unresolvedVideoTaskIds"] == []
        elif operation == "link_one":
            ctx.step("read", lambda: {"linkedProductIds": [], **facts})  # noqa: B023
            ctx.step("create_once", lambda: {"created": True, **facts}, irreversible=True)  # noqa: B023
            facts.update(platformVideoId=inputs["platformVideoId"], linkedProductIds=[inputs["productId"]], scanComplete=True)
            ctx.step("verify", lambda: facts)  # noqa: B023
            result = ctx.finish("linked_verified", facts=facts)
        elif operation == "audit_batch":
            facts.update(scanComplete=True, verifiedVideoTaskIds=inputs["videoTaskIds"])
            ctx.step("verify", lambda: facts)  # noqa: B023
            result = ctx.finish("audit_passed", facts=facts)
        elif operation == "closeout_device":
            facts.update(appClosed=True, homeVisible=True, screenRestored=True, screenOff=True)
            ctx.step("closeout", lambda: facts)  # noqa: B023
            result = ctx.finish("closed_out", facts=facts)
        else:
            pytest.fail(f"Unexpected operation: {operation}")
        assert result["accepted"] is True
        if result["batch"]["phase"] == "complete":
            break
    else:
        pytest.fail("workflow did not settle")
    sdk.close()
    expected_reads = ["verify_submission", "scan_link_candidates"] if first_read == "verify_submission" else ["scan_link_candidates"]
    assert seen == ["precheck_device", "publish_one", *expected_reads, "link_one", "audit_batch", "closeout_device"]
    verify = db_session.scalar(select(DailyAction).where(DailyAction.batch_id == UUID(batch_id), DailyAction.operation == "verify_submission"))
    assert verify.status == ("settled" if first_read == "verify_submission" else "cancelled")
    stored = db_session.scalar(select(DailyVideoTask).where(DailyVideoTask.batch_id == UUID(batch_id)))
    assert stored.platform_video_id == "TEST_protocol_post"
    permits = list(db_session.scalars(select(DailyEvent).where(
        DailyEvent.batch_id == UUID(batch_id), DailyEvent.kind == "action.step_authorized")))
    assert sum(event.payload.get("stepId") == "submit" for event in permits) == 1
    assert sum(event.payload.get("stepId") == "create_once" for event in permits) == 1
    final = browser.get(f"/v2/daily-video/batches/{batch_id}").json()
    assert final["status"] == "complete"
    assert final["counts"]["planned"] == final["counts"]["publishedVerified"] == final["counts"]["linkedVerified"] == 1
    assert final["counts"]["musicExceptions"] == final["counts"]["unknown"] == 0
    assert final["closeout"]["status"] == "complete"
    assert browser.get("/v2/daily-video/resources").json()["items"]
    browser.close()
