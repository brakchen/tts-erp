"""Actual SDK -> FastAPI -> PostgreSQL; external device observations are simulated."""
from datetime import datetime
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2.daily_video import router
from tts_erp_v2.db.models.publishing_daily import DailyBatch
from tts_erp_v2.publishing.daily.domain import OPERATIONS
from tts_erp_v2.publishing.daily.execution_client import DurableJournal, ExecutionClient
from tts_erp_v2.publishing.daily.manifest import Account, Source, build_manifest, build_store_plan

pytestmark = [pytest.mark.domain_publishing]


def test_real_sdk_api_daily_flow_and_ui_projection(db_session, tmp_path):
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
    manifest = build_manifest(day, [build_store_plan(4, day, [Source("TEST_source", source, tmp_path)], [account])])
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
            ctx.step("observe", lambda: facts)
            result = ctx.finish("precheck_passed", facts=facts)
        elif operation == "publish_one":
            ctx.step("prepare", lambda: {"prepared": True, **facts})
            ctx.step("submit", lambda: {"submissionAttempted": True, **facts}, irreversible=True)
            result = ctx.finish("submitted", facts=facts)
        elif operation == "verify_submission":
            facts.update(verdict="published", platformVideoId="TEST_protocol_post", musicStatus="original_retained")
            ctx.step("observe", lambda: facts)
            result = ctx.finish("published_verified", facts=facts)
        elif operation == "link_one":
            ctx.step("read", lambda: {"linkedProductIds": [], **facts})
            ctx.step("create_once", lambda: {"created": True, **facts}, irreversible=True)
            facts.update(platformVideoId=inputs["platformVideoId"], linkedProductIds=[inputs["productId"]], scanComplete=True)
            ctx.step("verify", lambda: facts)
            result = ctx.finish("linked_verified", facts=facts)
        elif operation == "audit_batch":
            facts.update(scanComplete=True, verifiedVideoTaskIds=inputs["videoTaskIds"])
            ctx.step("verify", lambda: facts)
            result = ctx.finish("audit_passed", facts=facts)
        elif operation == "closeout_device":
            facts.update(appClosed=True, homeVisible=True, screenRestored=True, screenOff=True)
            ctx.step("closeout", lambda: facts)
            result = ctx.finish("closed_out", facts=facts)
        else:
            pytest.fail(f"Unexpected operation: {operation}")
        assert result["accepted"] is True
        if result["batch"]["phase"] == "complete":
            break
    else:
        pytest.fail("workflow did not settle")
    sdk.close()
    assert seen == ["precheck_device", "publish_one", "verify_submission", "link_one", "audit_batch", "closeout_device"]
    final = browser.get(f"/v2/daily-video/batches/{batch_id}").json()
    assert final["status"] == "complete"
    assert final["counts"]["planned"] == final["counts"]["publishedVerified"] == final["counts"]["linkedVerified"] == 1
    assert final["counts"]["musicExceptions"] == final["counts"]["unknown"] == 0
    assert final["closeout"]["status"] == "complete"
    assert browser.get("/v2/daily-video/resources").json()["items"]
    browser.close()
