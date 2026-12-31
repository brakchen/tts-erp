"""Provider-neutral video generation API tests (all upstream calls faked)."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
import requests.adapters
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from tests.support.runninghub_workflow import graph as runninghub_graph
from tts_erp_v2.access import Role, UserCredential, _access
from tts_erp_v2.access._policy import required_role
from tts_erp_v2.accounts.route_pages import required_pages
from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2 import video_generation as api
from tts_erp_v2.api.v2.video_generation import _routes
from tts_erp_v2.db.models.media import MediaAsset
from tts_erp_v2.db.models.runninghub import (
    CloudQuota,
    GenerationArtifact,
    GenerationAttempt,
    GenerationBatch,
    GenerationJob,
    ProviderResource,
)
from tts_erp_v2.middleware.auth import AuthMiddleware
from tts_erp_v2.video_generation import registry
from tts_erp_v2.video_generation.contracts import MAX_SEED

pytestmark = [pytest.mark.domain_api]


class _MemoryStore:
    def __init__(self) -> None:
        self.freeze_calls: list[str] = []

    def freeze(self, source: dict, key: str) -> dict:
        self.freeze_calls.append(key)
        return {
            **source,
            "bucket": "TEST_frozen",
            "objectKey": key,
            "etag": "TEST_etag",
        }

    def url(self, bucket: str, key: str) -> str:
        return f"https://example.com/{bucket}/{key}?TEST=1"


class _FakeSkuAdapter:
    def __init__(self) -> None:
        self.areas: list[str] = []
        self.closed = False

    def list_skus(self, area_name: str) -> list[dict]:
        self.areas.append(area_name)
        return [
            {
                "skuName": "TEST_5090",
                "maxGpuCount": 8,
                "price": "10.00",
                "vmSize": "g1",
            }
        ]

    def close(self) -> None:
        self.closed = True


def _no_network(*args: object, **kwargs: object) -> None:
    raise AssertionError("outbound HTTP network is forbidden in video generation tests")


@pytest.fixture()
def harness(db_session, monkeypatch):
    app = FastAPI()
    app.include_router(api.router)
    app.add_middleware(AuthMiddleware)

    def override_session():
        yield db_session

    app.dependency_overrides[get_session] = override_session

    store = _MemoryStore()
    sku_adapter = _FakeSkuAdapter()
    factory_calls: list[str] = []
    monkeypatch.setattr(_routes, "get_store", lambda: store)

    def fake_adapter_factory(session, profile):
        factory_calls.append(profile.id)
        return sku_adapter

    monkeypatch.setattr(_routes, "get_provider_adapter", fake_adapter_factory)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _no_network)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", _no_network)

    marker = "TEST_" + uuid4().hex[:10]
    image = MediaAsset(
        kind="image",
        filename=marker + "_img.png",
        content_type="image/png",
        size_bytes=16,
        bucket="TEST_src",
        object_key=marker + "/img.png",
        status="ready",
    )
    video = MediaAsset(
        kind="video",
        filename=marker + "_ref.mp4",
        content_type="video/mp4",
        size_bytes=32,
        bucket="TEST_src",
        object_key=marker + "/ref.mp4",
        status="ready",
    )
    db_session.add_all([image, video])
    db_session.flush()

    yield {
        "client": TestClient(app),
        "store": store,
        "sku_adapter": sku_adapter,
        "factory_calls": factory_calls,
        "image": image,
        "video": video,
        "session": db_session,
        "marker": marker,
    }


def _auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _batch_payload(h, *, count: int = 2, mode: str = "dry-run") -> dict:
    return {
        "requestId": h["marker"] + "_b_" + uuid4().hex[:8],
        "workflowId": "motion-sol16",
        "workflowVersion": 1,
        "mode": mode,
        "items": [
            {
                "productImage": {"assetId": str(h["image"].id)},
                "referenceVideo": {"assetId": str(h["video"].id)},
            }
            for _ in range(count)
        ],
    }


def _create_provider(h, key: str, *, provider: str = "aigate") -> str:
    profile_id = "TEST_vg_p_" + uuid4().hex[:8]
    env_ref = "env:AIGATE_API_KEY" if provider == "aigate" else "env:RUNNINGHUB_API_KEY"
    response = h["client"].put(
        f"/v2/video-generation/providers/{profile_id}",
        headers=_auth(key),
        json={
            "provider": provider,
            "credentialRef": env_ref,
            "config": {"areaName": "TEST_area"},
            "concurrency": 2,
            "enabled": True,
        },
    )
    assert response.status_code == 200, response.text
    return profile_id


def _aigate_graph() -> dict:
    return {
        "137": {"class_type": "LoadImage", "inputs": {"image": "TEST.png"}},
        "155": {"class_type": "VHS_LoadVideo", "inputs": {"video": "TEST.mp4"}},
        "129": {"class_type": "KSampler", "inputs": {"noise_seed": 1}},
        "150": {"class_type": "VHS_VideoCombine", "inputs": {}},
    }


def _bind_motion(
    h, key: str, profile_id: str, *, workflow_id: str = "motion-sol16"
) -> None:
    response = h["client"].post(
        f"/v2/video-generation/providers/{profile_id}/workflow-bindings",
        headers=_auth(key),
        json={
            "workflowId": workflow_id,
            "workflowVersion": 1,
            "graph": _aigate_graph(),
            "validation": {
                "seedNodes": [{"nodeId": "129", "fieldName": "noise_seed", "offset": 0}]
            },
        },
    )
    assert response.status_code == 200, response.text


def test_policy_and_page_permissions() -> None:
    for path in (
        "/v2/video-generation/workflows",
        "/v2/video-generation/batches",
        "/v2/video-generation/batches/TEST_b",
        "/v2/video-generation/jobs/TEST_j",
        "/v2/video-generation/jobs/TEST_j/artifacts",
    ):
        assert required_role("GET", path) is Role.READONLY
        assert required_pages("GET", path, {}) == ("page:runninghub", "page:video-generation")
    for path in (
        "/v2/video-generation/providers",
        "/v2/video-generation/providers/TEST_p/skus",
    ):
        assert required_role("GET", path) is Role.READONLY
        assert required_pages("GET", path, {}) == (
            "page:runninghub",
            "page:video-generation",
            "page:video-providers",
        )
    for method, path in (
        ("POST", "/v2/video-generation/batches"),
        ("POST", "/v2/video-generation/batches/TEST_b/estimate"),
        ("POST", "/v2/video-generation/batches/TEST_b/start"),
        ("POST", "/v2/video-generation/batches/TEST_b/cancel"),
    ):
        assert required_role(method, path) is Role.READWRITE
        assert required_pages(method, path, {}) == ("page:runninghub", "page:video-generation")
    for method, path in (
        ("PUT", "/v2/video-generation/providers/TEST_p"),
        ("POST", "/v2/video-generation/providers/TEST_p/workflow-bindings"),
    ):
        assert required_role(method, path) is Role.READWRITE
        assert required_pages(method, path, {}) == (
            "page:runninghub",
            "page:video-generation",
            "page:video-providers",
        )


def test_provider_profile_secret_guards(harness, readwrite_key, readonly_key) -> None:
    client = harness["client"]
    profile_id = _create_provider(harness, readwrite_key)
    listed = client.get("/v2/video-generation/providers", headers=_auth(readonly_key))
    assert listed.status_code == 200
    mine = [row for row in listed.json()["items"] if row["id"] == profile_id]
    assert len(mine) == 1
    assert "credentialRef" not in mine[0]
    assert mine[0]["workflowBindings"] == {}

    for bad_body in (
        {"provider": "aigate", "credentialRef": "plaintext-key-TEST_secret123"},
        {"provider": "aigate", "credentialRef": "env:lower_case"},
        {
            "provider": "aigate",
            "credentialRef": "env:AIGATE_API_KEY",
            "config": {"apiKey": "plaintext-key-TEST_cfg"},
        },
        {
            "provider": "aigate",
            "credentialRef": "env:AIGATE_API_KEY",
            "apiKey": "plaintext-key-TEST_top",
        },
    ):
        response = client.put(
            f"/v2/video-generation/providers/{profile_id}",
            headers=_auth(readwrite_key),
            json=bad_body,
        )
        assert response.status_code == 422, response.text
        assert "plaintext-key-TEST" not in response.text
    unchanged = client.get(
        "/v2/video-generation/providers", headers=_auth(readonly_key)
    ).json()["items"]
    assert all("credentialRef" not in r for r in unchanged if r["id"] == profile_id)


def test_provider_api_key_is_stored_in_config_center(
    harness, readwrite_key, readonly_key
) -> None:
    from tts_erp_v2.db.models.config import RuntimeConfigSecret
    from tts_erp_v2.proxy.token_service import load_aigate_api_key

    client = harness["client"]
    session = harness["session"]
    profile_id = "TEST_vg_cc_" + uuid4().hex[:8]
    plaintext = "TEST_cc_secret"
    response = client.put(
        f"/v2/video-generation/providers/{profile_id}",
        headers=_auth(readwrite_key),
        json={
            "provider": "aigate",
            "apiKey": plaintext,
            "config": {"baseUrl": "https://waas.aigate.cc", "areaName": "华东一区"},
            "concurrency": 2,
            "priority": 10,
            "enabled": True,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert plaintext not in response.text
    assert "credentialRef" not in body
    credential = body["credential"]
    secret_name = (
        f"vg-{profile_id.lower()}-{hashlib.sha256(profile_id.encode()).hexdigest()[:16]}-api-key"
    )
    assert credential["source"] == "config_center"
    assert credential["configured"] is True
    assert credential["secretName"] == secret_name
    assert credential["fingerprint"]
    row = session.get(RuntimeConfigSecret, secret_name)
    assert row is not None and row.retired_at is None
    assert plaintext.encode() not in row.encrypted_value
    assert load_aigate_api_key(session, f"secret://{secret_name}") == plaintext

    listed = client.get("/v2/video-generation/providers", headers=_auth(readonly_key))
    assert listed.status_code == 200
    assert plaintext not in listed.text
    mine = [item for item in listed.json()["items"] if item["id"] == profile_id]
    assert len(mine) == 1 and mine[0]["credential"] == credential

    rotated = client.put(
        f"/v2/video-generation/providers/{profile_id}",
        headers=_auth(readwrite_key),
        json={
            "provider": "aigate",
            "apiKey": "TEST_rotated_secret",
            "config": {"baseUrl": "https://waas.aigate.cc", "areaName": "华东一区"},
            "concurrency": 2,
            "priority": 10,
            "enabled": True,
        },
    )
    assert rotated.status_code == 200, rotated.text
    rotated_body = rotated.json()
    assert rotated_body["credential"]["secretName"] == secret_name
    assert rotated_body["credential"]["fingerprint"] != credential["fingerprint"]
    assert load_aigate_api_key(session, f"secret://{secret_name}") == "TEST_rotated_secret"

    default_id = "TEST_vg_default_" + uuid4().hex[:8]
    defaulted = client.put(
        f"/v2/video-generation/providers/{default_id}",
        headers=_auth(readwrite_key),
        json={"provider": "aigate", "config": {}},
    )
    assert defaulted.status_code == 200, defaulted.text
    default_credential = defaulted.json()["credential"]
    assert default_credential["source"] == "config_center"
    assert default_credential["configured"] is False
    default_digest = hashlib.sha256(default_id.encode()).hexdigest()[:16]
    assert default_credential["secretName"] == (
        f"vg-{default_id.lower()}-{default_digest}-api-key"
    )


def test_provider_secret_names_do_not_collide_after_sanitizing() -> None:
    first = _routes._provider_secret_name("AIGate:E1")
    second = _routes._provider_secret_name("aigate-e1")
    assert first != second
    assert _routes._SECRET_NAME.fullmatch(first)
    assert len(first) <= 128


def test_workflow_bindings_and_workflows(harness, readwrite_key, readonly_key) -> None:
    client = harness["client"]
    profile_id = _create_provider(harness, readwrite_key)
    response = client.post(
        f"/v2/video-generation/providers/{profile_id}/workflow-bindings",
        headers=_auth(readwrite_key),
        json={
            "workflowId": "motion-sol16",
            "workflowVersion": 1,
            "graph": _aigate_graph(),
            "validation": {
                "seedNodes": [{"nodeId": "129", "fieldName": "noise_seed", "offset": 0}]
            },
            "default": True,
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()
    version_id = data["workflowVersionId"]
    assert data["workflowBindings"] == {"motion-sol16@1": version_id}
    assert data["defaultWorkflows"] == ["motion-sol16@1"]

    bad_graph = client.post(
        f"/v2/video-generation/providers/{profile_id}/workflow-bindings",
        headers=_auth(readwrite_key),
        json={
            "workflowId": "motion-sol16",
            "workflowVersion": 1,
            "graph": {"137": _aigate_graph()["137"]},
            "validation": {},
        },
    )
    assert bad_graph.status_code == 422

    unsupported = client.post(
        f"/v2/video-generation/providers/{profile_id}/workflow-bindings",
        headers=_auth(readwrite_key),
        json={
            "workflowId": "outfit-h3",
            "workflowVersion": 1,
            "workflowVersionId": version_id,
        },
    )
    assert unsupported.status_code == 422

    workflows = client.get(
        "/v2/video-generation/workflows", headers=_auth(readonly_key)
    )
    assert workflows.status_code == 200
    by_id = {row["workflowId"]: row for row in workflows.json()["items"]}
    assert by_id["motion-sol16"]["benchmarkSeconds"] == 233.53
    assert by_id["motion-sol"]["benchmarkSeconds"] == 271.5
    assert by_id["motion-sol16"]["providers"] == ["aigate"]


def test_skus_via_fake_adapter_without_stock_claim(
    harness, readwrite_key, readonly_key
) -> None:
    client = harness["client"]
    profile_id = _create_provider(harness, readwrite_key)
    response = client.get(
        f"/v2/video-generation/providers/{profile_id}/skus",
        params={"areaName": "TEST_area"},
        headers=_auth(readonly_key),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["areaName"] == "TEST_area"
    assert body["items"][0]["skuName"] == "TEST_5090"
    assert body["items"][0]["maxGpuCount"] == 8
    assert "不代表实时库存" in body["note"]
    assert "实时库存" not in str(body["items"])
    assert harness["sku_adapter"].areas == ["TEST_area"]
    assert harness["sku_adapter"].closed is True


def test_auth_tiers_cookie_csrf_and_page_gate(
    harness, monkeypatch, readonly_key
) -> None:
    client = harness["client"]
    assert client.get("/v2/video-generation/providers").status_code == 401
    assert (
        client.get(
            "/v2/video-generation/providers", headers=_auth(readonly_key)
        ).status_code
        == 200
    )
    for method, url in (
        ("POST", "/v2/video-generation/batches"),
        ("PUT", "/v2/video-generation/providers/TEST_x"),
        ("POST", "/v2/video-generation/batches/TEST_b/estimate"),
    ):
        assert (
            client.request(
                method, url, headers=_auth(readonly_key), json={}
            ).status_code
            == 403
        )

    users = {
        "TEST_no_page": UserCredential(
            user_id=9101,
            username="TEST_vg_nopage",
            display_name="TEST",
            role=Role.READWRITE,
            pages=frozenset(),
        ),
        "TEST_with_page": UserCredential(
            user_id=9102,
            username="TEST_vg_withpage",
            display_name="TEST",
            role=Role.READWRITE,
            pages=frozenset({"page:video-generation"}),
        ),
        "TEST_readonly_page": UserCredential(
            user_id=9103,
            username="TEST_vg_ro_page",
            display_name="TEST",
            role=Role.READONLY,
            pages=frozenset({"page:video-generation"}),
        ),
    }
    monkeypatch.setattr(
        _access,
        "authenticate_session_cookie",
        lambda token, *args, **kwargs: users.get(token),
    )
    assert (
        client.get(
            "/v2/video-generation/providers",
            headers={"Cookie": "tts_erp_session=TEST_no_page"},
        ).status_code
        == 403
    )
    cookie_headers = {"Cookie": "tts_erp_session=TEST_with_page"}
    assert (
        client.get("/v2/video-generation/providers", headers=cookie_headers).status_code
        == 200
    )
    csrf_missing = client.put(
        "/v2/video-generation/providers/TEST_csrf_profile",
        headers=cookie_headers,
        json={"provider": "aigate", "credentialRef": "env:AIGATE_API_KEY"},
    )
    assert csrf_missing.status_code == 403
    csrf_ok = client.put(
        "/v2/video-generation/providers/TEST_csrf_profile",
        headers={**cookie_headers, "X-Requested-With": "tts-erp"},
        json={"provider": "aigate", "credentialRef": "env:AIGATE_API_KEY"},
    )
    assert csrf_ok.status_code == 200, csrf_ok.text
    ro_cookie = client.put(
        "/v2/video-generation/providers/TEST_csrf_profile",
        headers={
            "Cookie": "tts_erp_session=TEST_readonly_page",
            "X-Requested-With": "tts-erp",
        },
        json={"provider": "aigate", "credentialRef": "env:AIGATE_API_KEY"},
    )
    assert ro_cookie.status_code == 403


def test_batch_validation_freezing_and_idempotency(harness, readwrite_key) -> None:
    client = harness["client"]
    payload = _batch_payload(harness, count=2)
    created = client.post(
        "/v2/video-generation/batches", headers=_auth(readwrite_key), json=payload
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["status"] == "PLANNED"
    assert body["workflowId"] == "motion-sol16"
    assert body["workflowVersion"] == 1
    assert body["jobCount"] == 2 and body["total"] == 2
    assert body["counts"] == {"PLANNED": 2}
    assert len(body["jobs"]) == 2
    assert harness["store"].freeze_calls and all(
        key.startswith(f"sources/video-generation/{payload['requestId']}/")
        for key in harness["store"].freeze_calls
    )
    first_freeze_count = len(harness["store"].freeze_calls)

    retried = client.post(
        "/v2/video-generation/batches", headers=_auth(readwrite_key), json=payload
    )
    assert retried.status_code == 201
    assert retried.json()["id"] == body["id"]
    assert len(harness["store"].freeze_calls) == first_freeze_count

    session = harness["session"]
    batch_count = session.scalar(
        select(func.count())
        .select_from(GenerationBatch)
        .where(GenerationBatch.id == payload["requestId"])
    )
    job_count = session.scalar(
        select(func.count())
        .select_from(GenerationJob)
        .where(GenerationJob.batch_id == payload["requestId"])
    )
    assert batch_count == 1 and job_count == 2

    conflict = client.post(
        "/v2/video-generation/batches",
        headers=_auth(readwrite_key),
        json={**payload, "items": payload["items"][:1]},
    )
    assert conflict.status_code == 409

    bad_cases = [
        {**_batch_payload(harness, count=1), "workflowId": "unknown-workflow"},
        {**_batch_payload(harness, count=1), "workflowVersion": 99},
        {**_batch_payload(harness, count=1), "items": []},
        {
            **_batch_payload(harness, count=1),
            "items": [
                {
                    "productImage": {"assetId": str(harness["video"].id)},
                    "referenceVideo": {"assetId": str(harness["video"].id)},
                }
            ],
        },
        {
            **_batch_payload(harness, count=1),
            "items": [
                {
                    "productImage": {"assetId": str(harness["image"].id)},
                    "referenceVideo": {"assetId": str(harness["video"].id)},
                    "seed": MAX_SEED + 1,
                }
            ],
        },
    ]
    for bad in bad_cases:
        response = client.post(
            "/v2/video-generation/batches", headers=_auth(readwrite_key), json=bad
        )
        assert response.status_code == 422, response.text

    batches = client.get("/v2/video-generation/batches", headers=_auth(readwrite_key))
    assert batches.status_code == 200
    listed_ids = [row["id"] for row in batches.json()["items"]]
    assert body["id"] in listed_ids
    detail = client.get(
        f"/v2/video-generation/batches/{body['id']}", headers=_auth(readwrite_key)
    )
    assert detail.status_code == 200 and len(detail.json()["jobs"]) == 2
    assert harness["factory_calls"] == []


def test_estimate_formula_benchmark_and_assumptions(
    harness, monkeypatch, readwrite_key
) -> None:
    client = harness["client"]
    profile_id = _create_provider(harness, readwrite_key)
    payload = _batch_payload(harness, count=5)
    batch_id = client.post(
        "/v2/video-generation/batches", headers=_auth(readwrite_key), json=payload
    ).json()["id"]

    real_estimate = registry.estimate_duration
    calls: list[tuple[str, int, int, int]] = []

    def spy_estimate(workflow_id, version, *, job_count, gpu_count):
        calls.append((workflow_id, version, job_count, gpu_count))
        return real_estimate(
            workflow_id, version, job_count=job_count, gpu_count=gpu_count
        )

    monkeypatch.setattr(registry, "estimate_duration", spy_estimate)
    response = client.post(
        f"/v2/video-generation/batches/{batch_id}/estimate",
        headers=_auth(readwrite_key),
        json={
            "providerProfileId": profile_id,
            "skuName": "TEST_5090",
            "gpuCount": 2,
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["jobCount"] == 5 and data["gpuCount"] == 2
    assert data["benchmarkSeconds"] == 233.53
    assert data["estimatedSeconds"] == pytest.approx(3 * 233.53)
    assert calls == [("motion-sol16", 1, 5, 2)]
    completed_at = datetime.fromisoformat(data["estimatedCompletedAt"])
    assert completed_at.tzinfo is not None
    assert (completed_at - datetime.now(UTC)).total_seconds() > 0
    assumption_text = str(data["assumptions"])
    for word in ("开机", "下载", "排队", "人工复核"):
        assert word in assumption_text

    motion_sol = client.post(
        "/v2/video-generation/batches",
        headers=_auth(readwrite_key),
        json={**_batch_payload(harness, count=4), "workflowId": "motion-sol"},
    ).json()["id"]
    sol_est = client.post(
        f"/v2/video-generation/batches/{motion_sol}/estimate",
        headers=_auth(readwrite_key),
        json={
            "providerProfileId": profile_id,
            "skuName": "TEST_5090",
            "gpuCount": 4,
        },
    ).json()
    assert sol_est["benchmarkSeconds"] == 271.5
    assert sol_est["estimatedSeconds"] == pytest.approx(271.5)

    outfit = client.post(
        "/v2/video-generation/batches",
        headers=_auth(readwrite_key),
        json={**_batch_payload(harness, count=1), "workflowId": "outfit-h3"},
    ).json()["id"]
    unavailable = client.post(
        f"/v2/video-generation/batches/{outfit}/estimate",
        headers=_auth(readwrite_key),
        json={
            "providerProfileId": profile_id,
            "skuName": "TEST_5090",
            "gpuCount": 1,
        },
    )
    assert unavailable.status_code == 422
    assert unavailable.json()["detail"] == "ESTIMATE_UNAVAILABLE"

    for gpu_count in (0, 9):
        invalid = client.post(
            f"/v2/video-generation/batches/{batch_id}/estimate",
            headers=_auth(readwrite_key),
            json={
                "providerProfileId": profile_id,
                "skuName": "TEST_5090",
                "gpuCount": gpu_count,
            },
        )
        assert invalid.status_code == 422


def test_start_resources_confirmation_idempotency_and_dry_run_offline(
    harness, readwrite_key
) -> None:
    client = harness["client"]
    profile_id = _create_provider(harness, readwrite_key)

    live_payload = _batch_payload(harness, count=4, mode="live")
    live_id = client.post(
        "/v2/video-generation/batches", headers=_auth(readwrite_key), json=live_payload
    ).json()["id"]
    start_url = f"/v2/video-generation/batches/{live_id}/start"
    denied = client.post(
        start_url,
        headers=_auth(readwrite_key),
        json={
            "confirmPaid": False,
            "providerProfileId": profile_id,
            "skuName": "TEST_5090",
            "gpuCount": 3,
        },
    )
    assert denied.status_code == 409
    assert denied.json()["detail"] == "EXPLICIT_PAID_CONFIRMATION_REQUIRED"

    start_body = {
        "confirmPaid": True,
        "providerProfileId": profile_id,
        "skuName": "TEST_5090",
        "gpuCount": 3,
    }
    missing_binding = client.post(
        start_url, headers=_auth(readwrite_key), json=start_body
    )
    assert missing_binding.status_code == 422
    assert missing_binding.json()["detail"] == "WORKFLOW_BINDING_REQUIRED"
    _bind_motion(harness, readwrite_key, profile_id)
    started = client.post(start_url, headers=_auth(readwrite_key), json=start_body)
    assert started.status_code == 200, started.text
    started_body = started.json()
    assert started_body["status"] == "ACTIVE"
    assert len(started_body["resources"]) == 3
    assert all(r["skuName"] == "TEST_5090" for r in started_body["resources"])
    assert all(r["status"] == "PLANNED" for r in started_body["resources"])
    assert "credentialRef" not in started_body["config"]

    retry = client.post(start_url, headers=_auth(readwrite_key), json=start_body)
    assert retry.status_code == 200 and len(retry.json()["resources"]) == 3
    changed = client.post(
        start_url, headers=_auth(readwrite_key), json={**start_body, "gpuCount": 2}
    )
    assert changed.status_code == 409
    session = harness["session"]
    resource_count = session.scalar(
        select(func.count())
        .select_from(ProviderResource)
        .where(ProviderResource.batch_id == live_id)
    )
    assert resource_count == 3

    dry_payload = _batch_payload(harness, count=3, mode="dry-run")
    dry_id = client.post(
        "/v2/video-generation/batches", headers=_auth(readwrite_key), json=dry_payload
    ).json()["id"]
    dry_start = client.post(
        f"/v2/video-generation/batches/{dry_id}/start",
        headers=_auth(readwrite_key),
        json={
            "confirmPaid": False,
            "providerProfileId": profile_id,
            "skuName": "TEST_5090",
            "gpuCount": 2,
        },
    )
    assert dry_start.status_code == 200
    assert len(dry_start.json()["resources"]) == 2
    assert all(r["status"] == "READY" for r in dry_start.json()["resources"])
    assert harness["factory_calls"] == []


def test_runninghub_start_uses_external_workflow_without_gpu_resources(
    harness, readwrite_key
) -> None:
    client = harness["client"]
    profile_id = _create_provider(harness, readwrite_key, provider="runninghub")
    binding = client.post(
        f"/v2/video-generation/providers/{profile_id}/workflow-bindings",
        headers=_auth(readwrite_key),
        json={
            "workflowId": "outfit-h3",
            "workflowVersion": 1,
            "graph": runninghub_graph(),
            "validation": {},
        },
    )
    assert binding.status_code == 200, binding.text
    payload = _batch_payload(harness, count=1)
    payload["workflowId"] = "outfit-h3"
    batch_id = client.post(
        "/v2/video-generation/batches", headers=_auth(readwrite_key), json=payload
    ).json()["id"]
    started = client.post(
        f"/v2/video-generation/batches/{batch_id}/start",
        headers=_auth(readwrite_key),
        json={
            "confirmPaid": False,
            "providerProfileId": profile_id,
            "skuName": "not-applicable",
            "gpuCount": 1,
        },
    )
    assert started.status_code == 200, started.text
    body = started.json()
    assert body["workflowId"] == "outfit-h3"
    assert body["resources"] == []
    assert body["config"]["workflowId"] == "2111762608670990337"
    assert body["config"]["logicalWorkflowId"] == "outfit-h3"
    assert body["config"]["workflowVersionId"] == binding.json()["workflowVersionId"]


def test_cancel_and_job_artifacts(harness, readwrite_key) -> None:
    client = harness["client"]
    profile_id = _create_provider(harness, readwrite_key)
    _bind_motion(harness, readwrite_key, profile_id)

    planned_id = client.post(
        "/v2/video-generation/batches",
        headers=_auth(readwrite_key),
        json=_batch_payload(harness, count=2),
    ).json()["id"]
    cancelled = client.post(
        f"/v2/video-generation/batches/{planned_id}/cancel",
        headers=_auth(readwrite_key),
        json={"reason": "TEST_manual_cancel"},
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"
    again = client.post(
        f"/v2/video-generation/batches/{planned_id}/cancel",
        headers=_auth(readwrite_key),
    )
    assert again.status_code == 200 and again.json()["status"] == "CANCELLED"
    restart = client.post(
        f"/v2/video-generation/batches/{planned_id}/start",
        headers=_auth(readwrite_key),
        json={
            "confirmPaid": False,
            "providerProfileId": profile_id,
            "skuName": "TEST_5090",
            "gpuCount": 1,
        },
    )
    assert restart.status_code == 409

    active_id = client.post(
        "/v2/video-generation/batches",
        headers=_auth(readwrite_key),
        json=_batch_payload(harness, count=2),
    ).json()["id"]
    client.post(
        f"/v2/video-generation/batches/{active_id}/start",
        headers=_auth(readwrite_key),
        json={
            "confirmPaid": False,
            "providerProfileId": profile_id,
            "skuName": "TEST_5090",
            "gpuCount": 2,
        },
    )
    active_cancel = client.post(
        f"/v2/video-generation/batches/{active_id}/cancel",
        headers=_auth(readwrite_key),
        json={},
    )
    assert active_cancel.status_code == 200
    assert active_cancel.json()["status"] in {"TERMINATING", "TERMINATED"}

    session = harness["session"]
    quota = CloudQuota(id="TEST_vg_quota_" + uuid4().hex[:8], limit_count=1)
    session.add(quota)
    session.flush()
    job = session.scalar(
        select(GenerationJob).where(GenerationJob.batch_id == active_id).limit(1)
    )
    attempt = GenerationAttempt(
        job_id=job.id,
        number=1,
        quota_id=quota.id,
        provider_key="aigate",
        provider_profile_id=profile_id,
        reserved=False,
    )
    session.add(attempt)
    session.flush()
    job.current_attempt_id = attempt.id
    job.status = "SUCCEEDED"
    session.add(
        GenerationArtifact(
            attempt_id=attempt.id,
            kind="final",
            bucket="TEST_out",
            object_key="TEST/videos/out.mp4",
            sha256="a" * 64,
            spec={"width": 720, "height": 1280, "contentType": "video/mp4"},
        )
    )
    session.flush()

    detail = client.get(
        f"/v2/video-generation/jobs/{job.id}", headers=_auth(readwrite_key)
    )
    assert detail.status_code == 200
    detail_body = detail.json()
    assert detail_body["batchId"] == active_id and detail_body["status"] == "SUCCEEDED"
    assert detail_body["attempts"][0]["providerKey"] == "aigate"
    assert len(detail_body["artifacts"]) == 1

    artifacts = client.get(
        f"/v2/video-generation/jobs/{job.id}/artifacts", headers=_auth(readwrite_key)
    )
    assert artifacts.status_code == 200
    assert artifacts.json()["items"][0]["url"].startswith(
        "https://example.com/TEST_out/"
    )
    assert (
        client.get(
            "/v2/video-generation/jobs/TEST_missing_job",
            headers=_auth(readwrite_key),
        ).status_code
        == 404
    )
