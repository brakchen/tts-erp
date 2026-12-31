from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import shlex
import shutil
import sys
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from tts_erp_v2.proxy import token_service
from tts_erp_v2.proxy.errors import SigningError
from tts_erp_v2.video_generation import instance_runner
from tts_erp_v2.video_generation.contracts import (
    AttemptSnapshot,
    JobSnapshot,
    ProviderCommand,
    ProviderError,
    ResourceSnapshot,
)
from tts_erp_v2.video_generation.providers import aigate
from tts_erp_v2.video_generation.providers.aigate import (
    AIGateAdapter,
    AigateAdapter,
    AigateClient,
    SshResult,
    extract_ssh_target,
    open_paramiko_session,
)
from tts_erp_v2.video_generation.registry import bind_workflow

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_unit]

API_KEY = "TEST_aigate_api_key_very_secret"
SSH_PASSWORD = "TEST_ssh_password_very_secret"
BASE_URL = "https://waas.aigate.cc"


def _load_fixtures() -> Any:
    path = Path(__file__).with_name("fixtures.py")
    spec = importlib.util.spec_from_file_location(
        "video_generation_aigate_fixtures", path
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fixtures = _load_fixtures()


def ok(data: Any) -> httpx.Response:
    return httpx.Response(200, json={"code": 0, "msg": None, "ok": True, "data": data})


class ApiMock:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.bodies: list[dict[str, Any] | None] = []
        self.skus: list[dict[str, Any]] = []
        self.start_queue: list[Any] = []
        self.page_handler: Any = None
        self.statuses: list[Any] = []
        self.detail: dict[str, Any] = {
            "instanceId": "TEST_remote_1",
            "operationStatus": "2",
            "instanceUtilList": [
                {
                    "name": "ssh",
                    "protocol": "TCP",
                    "port": 22,
                    "instancePort": "42429",
                    "host": "gpu.example.aigate.cc",
                    "userAccount": "root",
                    "password": SSH_PASSWORD,
                    "config": json.dumps(
                        {"containerPort": 22, "exposedPort": 42429, "protocol": "TCP"}
                    ),
                }
            ],
        }
        self.release_response: Any = ok(None)
        self.start_calls = 0

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.headers.get("Authorization") == f"Bearer {API_KEY}"
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        self.bodies.append(body)
        path = request.url.path
        if path == "/api/openapi/instance/skuList" and request.method == "GET":
            return ok(self.skus)
        if path == "/api/openapi/instance/start" and request.method == "POST":
            self.start_calls += 1
            item = (
                self.start_queue.pop(0)
                if self.start_queue
                else ok(
                    {
                        "instanceId": "TEST_remote_1",
                        "instanceStatus": "9",
                        "operationStatus": "9",
                        "instanceName": body["instanceName"],
                    }
                )
            )
            if isinstance(item, Exception):
                raise item
            return item
        if path == "/api/openapi/instance/page" and request.method == "POST":
            if callable(self.page_handler):
                return self.page_handler(body)
            return ok({"total": 0, "records": []})
        if path == "/api/openapi/instance/status" and request.method == "GET":
            value = self.statuses.pop(0) if self.statuses else "2"
            return value if isinstance(value, httpx.Response) else ok(value)
        if path == "/api/openapi/instance/get" and request.method == "GET":
            return ok(self.detail)
        if path == "/api/openapi/instance/release" and request.method == "GET":
            return self.release_response
        raise AssertionError(f"Unexpected AIGate request: {request.method} {path}")


def adapter_for(mock: ApiMock, **kwargs: Any) -> AigateAdapter:
    return AigateAdapter(api_key=API_KEY, transport=mock.transport, **kwargs)


def resource(**overrides: Any) -> ResourceSnapshot:
    values: dict[str, Any] = {
        "id": "TEST_res_1",
        "batch_id": "TEST_batch_1",
        "provider_profile_id": "TEST_profile_1",
        "remote_id": None,
        "sku_name": "4090-24GB-DDR5",
        "status": "PLANNED",
    }
    values.update(overrides)
    return ResourceSnapshot(**values)


def provision_config() -> dict[str, Any]:
    return {"areaName": "华东一区", "imageId": 123456789, "imageType": "3"}


def job() -> JobSnapshot:
    return JobSnapshot(
        id="TEST_job_1",
        batch_id="TEST_batch_1",
        mode="live",
        workflow_id="motion-sol16",
        workflow_version=1,
        inputs={
            "image": {
                "bucket": "TEST_bucket",
                "objectKey": "TEST_image.png",
                "filename": "TEST_image.png",
                "contentType": "image/png",
            },
            "video": {
                "bucket": "TEST_bucket",
                "objectKey": "TEST_video.mp4",
                "filename": "TEST_video.mp4",
                "contentType": "video/mp4",
            },
        },
        seed=12345,
        identity={"requestId": "TEST_req"},
        config={"provider": "aigate"},
    )


def graph() -> dict[str, Any]:
    return fixtures.workflow_graph()


def test_list_skus_returns_only_safe_fields_verbatim() -> None:
    mock = ApiMock()
    mock.skus = [
        {
            "areaName": "华东一区",
            "skuName": "4090-24GB-DDR5",
            "price": "199",
            "vmSize": "24",
            "cpuMf": "2.5",
            "cpuCore": 20,
            "memorySize": "100",
            "sysDiskSize": "100",
            "maxGpuCount": 3,
            "password": "SHOULD_DROP",
            "internalToken": "SHOULD_DROP",
            "stockStatus": "充足",
            "availableCount": 99,
        }
    ]
    adapter = adapter_for(mock)
    result = adapter.list_skus("华东一区")
    assert result == [
        {
            "areaName": "华东一区",
            "skuName": "4090-24GB-DDR5",
            "price": "199",
            "vmSize": "24",
            "cpuMf": "2.5",
            "cpuCore": 20,
            "memorySize": "100",
            "sysDiskSize": "100",
            "maxGpuCount": 3,
        }
    ]
    assert "库存" not in json.dumps(result, ensure_ascii=False)
    assert "stockStatus" not in json.dumps(result)
    assert mock.requests[0].url.params["areaName"] == "华东一区"


def test_default_http_transport_disables_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[int] = []
    real_http_transport = httpx.HTTPTransport

    def factory(*, retries: int, **kwargs: Any) -> httpx.BaseTransport:
        captured.append(retries)
        return real_http_transport(retries=retries, **kwargs)

    monkeypatch.setattr(aigate.httpx, "HTTPTransport", factory)
    client = AigateClient(API_KEY)
    client.close()
    assert captured == [0]
    assert API_KEY not in repr(client.http.headers.get("accept"))


@pytest.mark.parametrize(
    ("response", "kind"),
    [
        (
            httpx.Response(200, json={"code": 1, "ok": False, "msg": "no"}),
            "DEFINITE_REJECTION",
        ),
        (httpx.Response(200, json={"code": 0, "ok": False}), "DEFINITE_REJECTION"),
        (
            httpx.Response(
                200, json={"code": True, "ok": True, "data": {"instanceId": "1"}}
            ),
            "DEFINITE_REJECTION",
        ),
        (
            httpx.Response(
                200, json={"code": "0", "ok": True, "data": {"instanceId": "1"}}
            ),
            "DEFINITE_REJECTION",
        ),
        (
            httpx.Response(200, json={"code": 0, "ok": True, "data": {}}),
            "SUBMISSION_UNKNOWN",
        ),
        (
            httpx.Response(
                200, json={"code": 0, "ok": True, "data": {"instanceId": ""}}
            ),
            "SUBMISSION_UNKNOWN",
        ),
        (
            httpx.Response(
                200, json={"code": 0, "ok": True, "data": {"instanceId": True}}
            ),
            "SUBMISSION_UNKNOWN",
        ),
        (httpx.Response(500, json={"code": 1}), "SUBMISSION_UNKNOWN"),
        (httpx.Response(400, json={"code": 1}), "DEFINITE_REJECTION"),
        (httpx.Response(503, text="bad gateway"), "SUBMISSION_UNKNOWN"),
    ],
)
def test_create_requires_code_zero_ok_true_and_valid_instance_id(
    response: httpx.Response, kind: str
) -> None:
    mock = ApiMock()
    mock.start_queue.append(response)
    adapter = adapter_for(mock)
    body = {
        "skuName": "4090",
        "areaName": "华东一区",
        "count": 1,
        "imageId": 1,
        "imageType": "3",
        "instanceName": "vg-TEST_res_1",
    }
    with pytest.raises(ProviderError) as exc_info:
        adapter.client.start_instance(body)
    assert exc_info.value.kind == kind
    assert mock.start_calls == 1


def test_create_transport_timeout_is_unknown_without_retry() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("simulated timeout containing " + API_KEY)

    client = AigateClient(API_KEY, transport=httpx.MockTransport(handler))
    with pytest.raises(ProviderError) as exc_info:
        client.start_instance({"instanceName": "vg-x"})
    assert exc_info.value.kind == "SUBMISSION_UNKNOWN"
    assert API_KEY not in str(exc_info.value)
    assert API_KEY not in json.dumps(exc_info.value.receipt)


def test_provision_creates_one_instance_with_fixed_name_and_body() -> None:
    mock = ApiMock()
    adapter = adapter_for(mock)
    update = adapter.provision(
        resource(), {**provision_config(), "gpuModel": "RTX4090"}
    )
    assert update.status == "PROVISIONING"
    assert update.remote_id == "TEST_remote_1"
    assert mock.bodies[-1] == {
        "skuName": "4090-24GB-DDR5",
        "areaName": "华东一区",
        "count": 1,
        "imageId": 123456789,
        "imageType": "3",
        "instanceName": "vg-TEST_res_1",
    }
    assert mock.bodies[-1]["instanceName"] == f"vg-{resource().id}"


def test_provision_supports_gpu_model_when_sku_missing() -> None:
    mock = ApiMock()
    adapter = adapter_for(mock)
    adapter.provision(
        resource(sku_name=None), {**provision_config(), "gpuModel": "RTX4090-48G"}
    )
    assert mock.bodies[-1]["gpuModel"] == "RTX4090-48G"
    assert "skuName" not in mock.bodies[-1]


def test_provision_invalid_config_never_calls_start() -> None:
    mock = ApiMock()
    adapter = adapter_for(mock)
    for bad_config in (
        {},
        {**provision_config(), "areaName": ""},
        {**provision_config(), "imageId": True},
    ):
        with pytest.raises(ProviderError) as exc_info:
            adapter.provision(resource(), bad_config)
        assert exc_info.value.kind == "CONFIGURATION"
    with pytest.raises(ProviderError):
        adapter.provision(resource(sku_name=None), provision_config())
    assert mock.start_calls == 0


def test_provision_advances_one_bounded_status_step_per_call() -> None:
    mock = ApiMock()
    mock.statuses = ["9", "2", "4"]
    adapter = adapter_for(mock)
    r1 = adapter.provision(
        resource(remote_id="TEST_remote_1", status="PROVISIONING"), {}
    )
    assert (r1.status, r1.remote_id) == ("PROVISIONING", "TEST_remote_1")
    r2 = adapter.provision(resource(remote_id="TEST_remote_1", status=r1.status), {})
    assert r2.status == "READY"
    r3 = adapter.provision(resource(remote_id="TEST_remote_1", status=r2.status), {})
    assert r3.status == "FAILED"
    assert len(mock.requests) == 3
    assert mock.start_calls == 0


def test_unknown_creation_reconciles_read_only_zero_one_and_multiple_matches() -> None:
    mock = ApiMock()
    mock.start_queue.append(httpx.ReadTimeout("lost response"))
    adapter = adapter_for(mock)

    unknown = adapter.provision(resource(), provision_config())
    assert unknown.status == "UNKNOWN"
    assert unknown.remote_id is None
    assert unknown.provider_state["creationUnknown"] is True
    assert mock.start_calls == 1

    unknown_resource = resource(
        status=unknown.status, provider_state=unknown.provider_state
    )
    mock.page_handler = lambda body: ok(
        {
            "total": 1,
            "records": [{"instanceId": "OTHER", "instanceName": "vg-someone-else"}],
        }
    )
    still_unknown = adapter.provision(unknown_resource, provision_config())
    assert still_unknown.status == "UNKNOWN"
    assert still_unknown.provider_state["creationUnknown"] is True
    assert mock.start_calls == 1
    page_posts = [m for m in mock.bodies if m and m.get("pageSize") == 20]
    assert page_posts[-1] == {"current": 1, "pageSize": 20}

    mock.page_handler = lambda body: ok(
        {
            "total": 2,
            "records": [
                {"instanceId": "FOUND_123", "instanceName": "vg-TEST_res_1"},
                {"instanceId": "OTHER", "instanceName": "vg-other"},
            ],
        }
    )
    mock.statuses = ["2"]
    adopted = adapter.provision(unknown_resource, provision_config())
    assert adopted.remote_id == "FOUND_123"
    assert adopted.status == "READY"
    assert adopted.provider_state["creationUnknown"] is False
    assert mock.start_calls == 1

    mock.page_handler = lambda body: ok(
        {
            "total": 2,
            "records": [
                {"instanceId": "DUP_1", "instanceName": "vg-TEST_res_1"},
                {"instanceId": "DUP_2", "instanceName": "vg-TEST_res_1"},
            ],
        }
    )
    with pytest.raises(ProviderError, match="AIGATE_INSTANCE_NAME_AMBIGUOUS"):
        adapter.provision(unknown_resource, provision_config())
    assert mock.start_calls == 1


def test_unknown_creation_scans_all_pages_and_rejects_missing_id() -> None:
    mock = ApiMock()
    adapter = adapter_for(mock)

    def pages(body: dict[str, Any]) -> httpx.Response:
        if body["current"] == 1:
            return ok(
                {
                    "total": 21,
                    "records": [
                        {"instanceId": f"N{i}", "instanceName": f"other-{i}"}
                        for i in range(20)
                    ],
                }
            )
        return ok(
            {
                "total": 21,
                "records": [
                    {"instanceId": "PAGE2_ID", "instanceName": "vg-TEST_res_1"}
                ],
            }
        )

    mock.page_handler = pages
    found = adapter.provision(resource(status="UNKNOWN"), provision_config())
    assert found.remote_id == "PAGE2_ID"

    mock.page_handler = lambda body: ok(
        {
            "total": 1,
            "records": [{"instanceId": "", "instanceName": "vg-TEST_res_1"}],
        }
    )
    with pytest.raises(ProviderError):
        adapter.provision(resource(status="UNKNOWN"), provision_config())


def test_definite_create_rejection_returns_failed_resource_update() -> None:
    mock = ApiMock()
    mock.start_queue.append(
        httpx.Response(
            200,
            json={
                "code": 1001,
                "ok": False,
                "msg": f"balance low {API_KEY}",
                "errCode": "NO_BALANCE",
            },
        )
    )
    adapter = adapter_for(mock)
    update = adapter.provision(resource(), provision_config())
    assert update.status == "FAILED"
    assert update.error == "AIGATE_CREATE_REJECTED"
    assert update.receipt["errCode"] == "NO_BALANCE"
    assert API_KEY not in json.dumps(update.receipt)
    assert update.provider_state.get("creationUnknown") is None


def test_release_is_independent_and_returns_status() -> None:
    mock = ApiMock()
    adapter = adapter_for(mock)
    update = adapter.release(resource(remote_id="TEST_remote_1", status="READY"))
    assert update.status == "RELEASED"
    assert update.remote_id == "TEST_remote_1"
    release_requests = [
        request for request in mock.requests if request.url.path.endswith("/release")
    ]
    assert len(release_requests) == 1
    assert release_requests[0].method == "GET"
    assert release_requests[0].url.params["instanceId"] == "TEST_remote_1"

    count = len(mock.requests)
    assert adapter.release(resource(status="RELEASED")).status == "RELEASED"
    assert len(mock.requests) == count


def test_extract_ssh_target_uses_exposed_port_and_never_reprs_password() -> None:
    mock = ApiMock()
    target = extract_ssh_target(mock.detail, "TEST_remote_1")
    assert target.host == "gpu.example.aigate.cc"
    assert target.port == 42429
    assert target.username == "root"
    assert SSH_PASSWORD not in repr(target)
    assert SSH_PASSWORD not in json.dumps(
        aigate.redact_secrets({"ssh": vars(target)}, (SSH_PASSWORD,))
    )


def test_open_paramiko_session_requires_pinned_host_key() -> None:
    target = extract_ssh_target(ApiMock().detail, "TEST_remote_1")
    with pytest.raises(ProviderError) as exc_info:
        open_paramiko_session(target)
    assert exc_info.value.kind == "CONFIGURATION"


def test_open_paramiko_session_pins_fingerprint_before_password_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeKey:
        def __init__(self, payload: bytes) -> None:
            self.payload = payload

        def asbytes(self) -> bytes:
            return self.payload

    good_key = FakeKey(b"TEST_GOOD_HOST_KEY")
    bad_key = FakeKey(b"TEST_BAD_HOST_KEY")
    fingerprint = "SHA256:" + base64.b64encode(
        hashlib.sha256(good_key.asbytes()).digest()
    ).decode("ascii").rstrip("=")

    class FakeSSHException(Exception):
        pass

    class FakePolicyBase:
        pass

    class FakeRejectPolicy:
        pass

    clients: list[Any] = []

    class FakeClient:
        def __init__(self) -> None:
            self.policy: Any = None
            self.password_sent = False
            self.closed = False
            clients.append(self)

        def set_missing_host_key_policy(self, policy: Any) -> None:
            self.policy = policy

        def connect(self, **kwargs: Any) -> None:
            self.policy.missing_host_key(self, kwargs["hostname"], server_key)
            self.password_sent = True
            assert kwargs["look_for_keys"] is False
            assert kwargs["allow_agent"] is False

        def get_transport(self) -> Any:
            return SimpleNamespace(get_remote_server_key=lambda: server_key)

        def close(self) -> None:
            self.closed = True

    fake_module = SimpleNamespace(
        SSHClient=FakeClient,
        MissingHostKeyPolicy=FakePolicyBase,
        RejectPolicy=FakeRejectPolicy,
        SSHException=FakeSSHException,
    )
    monkeypatch.setitem(sys.modules, "paramiko", fake_module)
    target = extract_ssh_target(ApiMock().detail, "TEST_remote_1")

    server_key = good_key
    session = open_paramiko_session(target, host_key_sha256=fingerprint)
    assert clients[-1].password_sent is True
    session.close()
    assert clients[-1].closed is True

    server_key = bad_key
    with pytest.raises(ProviderError) as exc_info:
        open_paramiko_session(target, host_key_sha256=fingerprint)
    assert exc_info.value.kind == "READ_UNAVAILABLE"
    assert clients[-1].password_sent is False
    assert SSH_PASSWORD not in json.dumps(exc_info.value.receipt)


class FilesystemFakeSsh:
    """SFTP mapped into tmp_path plus offline real runner execution."""

    def __init__(
        self,
        root: Path,
        *,
        comfy: Any | None = None,
        scripted_states: list[dict[str, Any]] | None = None,
        fail_stderr: str = "",
    ) -> None:
        self.root = root.resolve()
        self.comfy = comfy
        self.scripted_states = list(scripted_states or [])
        self.fail_stderr = fail_stderr
        self.commands: list[str] = []
        self.uploads: list[str] = []
        self.writes: list[str] = []
        self.closes = 0

    def local(self, remote_path: str) -> Path:
        pure = PurePosixPath(remote_path)
        assert pure.is_absolute() and ".." not in pure.parts
        return self.root / str(pure).lstrip("/")

    def exists(self, remote_path: str) -> bool:
        return self.local(remote_path).exists()

    def write_text(self, remote_path: str, content: str) -> None:
        target = self.local(remote_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        self.writes.append(remote_path)

    def upload(self, source: str | Path | bytes, remote_path: str) -> None:
        target = self.local(remote_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(source, bytes):
            target.write_bytes(source)
        else:
            shutil.copyfile(source, target)
        self.uploads.append(remote_path)

    def download(self, remote_path: str, destination: Path) -> None:
        source = self.local(remote_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)

    def close(self) -> None:
        self.closes += 1

    def run(self, command: str, timeout: float = 60) -> SshResult:
        self.commands.append(command)
        if self.fail_stderr:
            return SshResult(1, "", self.fail_stderr)
        argv = shlex.split(command)
        assert "tts_erp_v2.video_generation.instance_runner" in argv
        if "--cancel" in argv:
            return SshResult(0, "{}", "")
        assert "--once" in argv
        if self.scripted_states:
            state = (
                self.scripted_states.pop(0)
                if len(self.scripted_states) > 1
                else self.scripted_states[0]
            )
            return SshResult(0, json.dumps(state))

        spec_path = Path(argv[argv.index("--spec") + 1])
        spec = json.loads(self.local(spec_path).read_text(encoding="utf-8"))
        spec["stateDirectory"] = str(self.local(spec["stateDirectory"]))
        for key in ("image", "video"):
            value = spec[key]
            if "://" not in value and not Path(value).is_file():
                spec[key] = str(self.local(value))

        def comfy_transport(request: httpx.Request) -> httpx.Response:
            response = self.comfy.handle(request)
            prefix = "/history/"
            if request.method == "GET" and request.url.path.startswith(prefix):
                prompt_id = request.url.path[len(prefix) :]
                body = response.json()
                if isinstance(body, dict) and body and prompt_id not in body:
                    return httpx.Response(200, json={prompt_id: body})
            return response

        with instance_runner.InstanceRunner(
            spec,
            transport=httpx.MockTransport(comfy_transport),
            poll_interval=0,
        ) as runner:
            state = runner.advance()
        if isinstance(state.get("outputPath"), str):
            local_output = Path(state["outputPath"]).resolve()
            remote_output = "/" + local_output.relative_to(self.root).as_posix()
            state = {**state, "outputPath": remote_output}
        return SshResult(0, json.dumps(state))


def fake_ssh_factory(fake: FilesystemFakeSsh) -> Any:
    def factory(target: Any, **kwargs: Any) -> FilesystemFakeSsh:
        assert target.host
        return fake

    return factory


def command_for(
    action: str,
    workflow: Any,
    attempt_id: str = "TEST_attempt_1",
    task_id: str | None = None,
) -> ProviderCommand:
    return ProviderCommand(
        action=action,  # type: ignore[arg-type]
        job=job(),
        attempt=AttemptSnapshot(
            id=attempt_id,
            number=1,
            task_id=task_id,
            resource_id="TEST_res_1",
        ),
        workflow=workflow,
        resource=resource(remote_id="TEST_remote_1", status="READY"),
    )


def fetch_test_input(source: dict[str, Any], destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source["contentType"].startswith("image/"):
        destination.write_bytes(b"TEST_LOCAL_IMAGE_BYTES")
    else:
        destination.write_bytes(b"TEST_LOCAL_VIDEO_BYTES")


def test_real_runner_bridge_lifecycle(tmp_path: Path) -> None:
    mock = ApiMock()
    comfy = fixtures.FakeComfyUI()
    comfy.history_queue("prompt-1", [{}, fixtures.history_entry("prompt-1")])
    comfy.view_payloads["TEST_result.mp4"] = b"TEST_FINAL_MP4_BYTES"
    fake_ssh = FilesystemFakeSsh(tmp_path / "remote", comfy=comfy)
    binding = bind_workflow(
        "motion-sol16",
        1,
        provider="aigate",
        graph=graph(),
        validation={
            "seedNodes": [
                {"nodeId": "129", "fieldName": "noise_seed", "offset": 0},
                {"nodeId": "180", "fieldName": "seed", "offset": 100000},
            ]
        },
    )
    image_file = tmp_path / "local-source.png"
    video_file = tmp_path / "local-source.mp4"
    image_file.write_bytes(b"TEST_LOCAL_IMAGE_BYTES")
    video_file.write_bytes(b"TEST_LOCAL_VIDEO_BYTES")
    prepared = binding.prepare(str(image_file), str(video_file), 12345)
    adapter = AigateAdapter(
        client=AigateClient(API_KEY, transport=mock.transport),
        ssh_factory=fake_ssh_factory(fake_ssh),
        input_fetcher=fetch_test_input,
    )

    first = adapter.advance(command_for("submit", prepared))
    assert first.status == "QUEUED"
    assert first.remote_id == "prompt-1"

    attempt = AttemptSnapshot(
        id="TEST_attempt_1",
        number=1,
        task_id=first.remote_id,
        resource_id="TEST_res_1",
    )
    refresh_cmd = ProviderCommand(
        action="refresh",
        job=job(),
        attempt=attempt,
        workflow=prepared,
        resource=resource(remote_id="TEST_remote_1", status="READY"),
    )
    second = adapter.advance(refresh_cmd)
    third = adapter.advance(refresh_cmd)
    fourth = adapter.advance(refresh_cmd)
    assert second.status == "RUNNING"
    assert third.status == "SUCCEEDED"
    assert fourth.status == "SUCCEEDED"
    assert comfy.prompt_post_count == 1
    assert third.output is not None
    assert third.output.kind == "sftp"
    assert third.output.node_id == "150"
    assert third.output.value.endswith("/output.mp4")

    # Subsequent polls use worker-shaped null resource/workflow and reuse spec.json.
    worker_refresh = ProviderCommand(
        action="refresh",
        job=job(),
        attempt=AttemptSnapshot(
            id="TEST_attempt_1",
            number=1,
            task_id=fourth.remote_id,
            resource_id="TEST_res_1",
            provider_state=fourth.provider_state,
        ),
        workflow=None,
        resource=None,
    )
    assert adapter.advance(worker_refresh).status == "SUCCEEDED"

    destination = tmp_path / "downloaded.mp4"
    adapter.download(third.output, destination)
    assert destination.read_bytes() == b"TEST_FINAL_MP4_BYTES"

    for update in (first, second, third, fourth):
        serialized = json.dumps(
            {
                "state": update.provider_state,
                "receipt": update.receipt,
                "error": update.error,
            }
        )
        assert API_KEY not in serialized
        assert SSH_PASSWORD not in serialized


def test_runner_failure_and_invalid_output_handling(tmp_path: Path) -> None:
    mock = ApiMock()
    fake_ssh = FilesystemFakeSsh(
        tmp_path / "remote",
        scripted_states=[
            {"status": "FAILED", "errorCode": "COMFYUI_PROMPT_REJECTED"},
            {"status": "SUCCEEDED"},
        ],
    )
    adapter = adapter_for(
        mock,
        ssh_factory=fake_ssh_factory(fake_ssh),
        input_fetcher=fetch_test_input,
    )
    failed = adapter.advance(command_for("submit", graph()))
    assert failed.status == "FAILED"
    assert failed.error == "COMFYUI_PROMPT_REJECTED"
    assert failed.output is None

    with pytest.raises(ProviderError) as exc_info:
        adapter.advance(command_for("refresh", graph(), task_id="prompt-1"))
    assert exc_info.value.kind == "OUTPUT_INVALID"


def test_runner_submission_unknown_never_leaks_secrets(tmp_path: Path) -> None:
    mock = ApiMock()
    fake_ssh = FilesystemFakeSsh(
        tmp_path / "remote",
        fail_stderr=f"auth failed {SSH_PASSWORD} {API_KEY}",
    )
    adapter = adapter_for(
        mock,
        ssh_factory=fake_ssh_factory(fake_ssh),
        input_fetcher=fetch_test_input,
    )
    with pytest.raises(ProviderError) as exc_info:
        adapter.advance(command_for("submit", graph()))
    assert exc_info.value.kind == "SUBMISSION_UNKNOWN"
    encoded = json.dumps(exc_info.value.receipt) + str(exc_info.value)
    assert SSH_PASSWORD not in encoded
    assert API_KEY not in encoded


def test_cancel_uses_runner_bridge_and_does_not_release_instance(
    tmp_path: Path,
) -> None:
    mock = ApiMock()
    fake_ssh = FilesystemFakeSsh(tmp_path / "remote")
    adapter = adapter_for(mock, ssh_factory=fake_ssh_factory(fake_ssh))
    update = adapter.advance(command_for("cancel", graph()))
    assert update.status == "CANCELLED"
    assert any("--cancel" in cmd for cmd in fake_ssh.commands)
    assert not any(request.url.path.endswith("/release") for request in mock.requests)


def test_shared_fake_ssh_session_compatible(tmp_path: Path) -> None:
    mock = ApiMock()
    shared = fixtures.FakeSshSession()
    shared.results = [
        (0, json.dumps({"status": "QUEUED", "promptId": "p-shared"}), ""),
        (0, json.dumps({"status": "SUCCEEDED", "outputPath": "/tmp/out.mp4"}), ""),
    ]
    adapter = adapter_for(mock, ssh_factory=lambda target: shared)
    first = adapter.advance(command_for("submit", graph()))
    assert first.status == "QUEUED"
    assert any(path.endswith("/spec.json") for path in shared.files)

    attempt = AttemptSnapshot(
        id="TEST_attempt_1",
        number=1,
        task_id=first.remote_id,
        provider_state=first.provider_state,
    )
    done = adapter.advance(
        ProviderCommand(
            action="refresh",
            job=job(),
            attempt=attempt,
            workflow=None,
            resource=None,
        )
    )
    assert done.status == "SUCCEEDED" and done.output is not None
    shared.files[done.output.value] = "TEST_MP4_TEXT"
    target_file = tmp_path / "out.mp4"
    adapter.download(done.output, target_file)
    assert target_file.read_bytes() == b"TEST_MP4_TEXT"


def test_dry_run_construction_without_session_never_makes_http_calls() -> None:
    mock = ApiMock()
    adapter = AigateAdapter(
        credential_ref="env:AIGATE_UNSET_OR_PRESENT_API_KEY",
        config=provision_config(),
        transport=mock.transport,
    )
    update = adapter.provision(resource(), provision_config())
    assert update.status == "READY"
    assert update.provider_state["simulated"] is True
    assert mock.requests == []


def test_download_sha256_mismatch_removes_partial_file(tmp_path: Path) -> None:
    mock = ApiMock()
    fake_ssh = FilesystemFakeSsh(
        tmp_path / "remote",
        scripted_states=[
            {
                "status": "SUCCEEDED",
                "outputPath": "/tmp/tts-video-generation/TEST_attempt_1/output.mp4",
                "sha256": "0" * 64,
            }
        ],
    )
    output_local = fake_ssh.local("/tmp/tts-video-generation/TEST_attempt_1/output.mp4")
    output_local.parent.mkdir(parents=True, exist_ok=True)
    output_local.write_bytes(b"TEST_TAMPERED_BYTES")
    adapter = adapter_for(
        mock,
        ssh_factory=fake_ssh_factory(fake_ssh),
        input_fetcher=fetch_test_input,
    )
    done = adapter.advance(command_for("submit", graph()))
    assert done.output is not None
    destination = tmp_path / "out.mp4"
    with pytest.raises(ProviderError) as exc_info:
        adapter.download(done.output, destination)
    assert exc_info.value.kind == "OUTPUT_INVALID"
    assert not destination.exists()


def test_adapter_accepts_client_positional_or_keyword_credential_ref(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock = ApiMock()
    client = AigateClient(API_KEY, transport=mock.transport)
    assert AigateAdapter(client).list_skus("华东一区") == []
    assert AIGateAdapter is AigateAdapter

    monkeypatch.setenv("AIGATE_CUSTOM_API_KEY", API_KEY)
    via_ref = AigateAdapter(
        credential_ref="env:AIGATE_CUSTOM_API_KEY",
        session=object(),
        transport=mock.transport,
    )
    assert via_ref.list_skus("华东一区") == []
    via_ref.close()


@pytest.mark.parametrize(
    "reference",
    [
        "env:AIGATE_API_KEY",
        "env:AIGATE_REGION2_API_KEY",
        "env:AIGATE_2_API_KEY",
    ],
)
def test_load_aigate_api_key_env_namespace(
    monkeypatch: pytest.MonkeyPatch, reference: str
) -> None:
    env_name = reference[4:]
    monkeypatch.setenv(env_name, "  " + API_KEY + "  ")
    assert token_service.load_aigate_api_key(None, reference) == API_KEY


@pytest.mark.parametrize(
    "reference",
    [
        "env:RUNNINGHUB_API_KEY",
        "env:OTHER_AIGATE_API_KEY",
        "env:AIGATE_API_KEY_EXTRA",
        "env:aigate_api_key",
        "env:AIGATE_API_KEY?x=1",
        "AIGATE_API_KEY",
        "integration:",
        "integration:acct",
        "vault:AIGATE_API_KEY",
        "secret://",
        "secret://UPPER_CASE",
        "secret://a/b",
        "",
    ],
)
def test_load_aigate_api_key_rejects_unapproved_references(
    monkeypatch: pytest.MonkeyPatch, reference: str
) -> None:
    monkeypatch.setenv("AIGATE_API_KEY", API_KEY)
    monkeypatch.setenv("OTHER_AIGATE_API_KEY", API_KEY)
    monkeypatch.setenv("RUNNINGHUB_API_KEY", API_KEY)
    with pytest.raises(SigningError) as exc_info:
        token_service.load_aigate_api_key(None, reference)
    assert API_KEY not in str(exc_info.value)


def test_load_aigate_api_key_integration_uses_encrypted_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[Any, str, str]] = []
    fake_session = object()

    def fake_load(session: Any, *, provider: str, external_account_id: str) -> Any:
        calls.append((session, provider, external_account_id))
        return SimpleNamespace(access_token=API_KEY)

    monkeypatch.setattr(token_service, "load_credentials", fake_load)
    assert (
        token_service.load_aigate_api_key(fake_session, "integration:TEST_acct_1")
        == API_KEY
    )
    assert calls == [(fake_session, "aigate", "TEST_acct_1")]

    monkeypatch.setattr(token_service, "load_credentials", lambda *a, **k: None)
    with pytest.raises(SigningError) as exc_info:
        token_service.load_aigate_api_key(fake_session, "integration:missing")
    assert API_KEY not in str(exc_info.value)


def test_load_aigate_api_key_secret_reference_uses_config_center() -> None:
    row = SimpleNamespace(encrypted_value=token_service.encrypt(API_KEY), retired_at=None)
    calls: list[str] = []

    def fake_get(model: object, name: str) -> object | None:
        calls.append(name)
        return row if name == "aigate-east1-key" else None

    session = SimpleNamespace(get=fake_get)
    assert token_service.load_aigate_api_key(session, "secret://aigate-east1-key") == API_KEY
    assert calls == ["aigate-east1-key"]
    with pytest.raises(SigningError) as exc_info:
        token_service.load_aigate_api_key(session, "secret://missing-key")
    assert API_KEY not in str(exc_info.value)
    row.retired_at = object()
    with pytest.raises(SigningError):
        token_service.load_aigate_api_key(session, "secret://aigate-east1-key")
    with pytest.raises(SigningError):
        token_service.load_aigate_api_key(None, "secret://aigate-east1-key")
