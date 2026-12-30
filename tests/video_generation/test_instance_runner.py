from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

from tts_erp_v2.video_generation import instance_runner
from tts_erp_v2.video_generation.contracts import ProviderError
from tts_erp_v2.video_generation.instance_runner import (
    ERROR_SPEC_CONFLICT,
    InstanceRunner,
    SpecError,
    parse_spec,
    read_state,
    state_path,
)

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_unit]


def _load_fixtures() -> Any:
    path = Path(__file__).with_name("fixtures.py")
    spec = importlib.util.spec_from_file_location(
        "video_generation_test_fixtures", path
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fixtures = _load_fixtures()


def make_runner(
    value: dict[str, Any],
    fake: Any,
) -> InstanceRunner:
    return InstanceRunner(
        value,
        transport=httpx.MockTransport(fake.handle),
        poll_interval=0,
    )


def read_disk_state(value: dict[str, Any]) -> dict[str, Any]:
    path = state_path(value["stateDirectory"], value["attemptId"])
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "override",
    [
        {"attemptId": "../escape"},
        {"attemptId": ""},
        {"attemptId": "a/b"},
        {"outputNode": 151},
        {"outputNode": "other"},
        {"seed": True},
        {"seed": -1},
        {"seed": 2**53},
        {"image": ""},
        {"video": 123},
        {"stateDirectory": ""},
        {"stateDirectory": "   "},
        {"graph": {}},
        {"graph": {"150": {"class_type": "VHS_VideoCombine", "inputs": {}}}},
        {"seedNodes": [{"nodeId": "129", "fieldName": "noise_seed", "offset": -1}]},
        {"seedNodes": "129"},
        {"comfyuiUrl": "http://0.0.0.0:8188"},
        {"comfyuiUrl": "http://192.0.2.10:8188"},
        {"comfyuiUrl": "https://example.com"},
    ],
)
def test_invalid_spec_rejected(tmp_path: Path, override: dict[str, Any]) -> None:
    value = fixtures.runner_spec(tmp_path, **override)
    with pytest.raises(SpecError) as exc_info:
        parse_spec(json.dumps(value))
    assert exc_info.value.code == "INVALID_SPEC"


def test_invalid_json_and_non_local_base_url_rejected(tmp_path: Path) -> None:
    with pytest.raises(SpecError):
        parse_spec("{not-json")
    value = fixtures.runner_spec(tmp_path)
    with pytest.raises(SpecError):
        InstanceRunner(value, base_url="http://10.0.0.8:8188")
    with pytest.raises(SpecError):
        state_path(tmp_path, "../../outside")


def test_prompt_id_persisted_then_unique_output_node_mp4_succeeds(
    tmp_path: Path,
) -> None:
    value = fixtures.runner_spec(tmp_path)
    original_graph = json.loads(json.dumps(value["graph"]))
    fake = fixtures.FakeComfyUI()
    fake.history_queue(
        "prompt-1",
        [
            {},
            fixtures.history_entry(
                "prompt-1",
                outputs={
                    "150": {
                        "images": [
                            {
                                "filename": "preview.png",
                                "subfolder": "",
                                "type": "output",
                            },
                        ],
                        "videos": [
                            {
                                "filename": "final.mp4",
                                "subfolder": "sub",
                                "type": "output",
                            },
                        ],
                    },
                    "188": {
                        "videos": [
                            {
                                "filename": "other.mp4",
                                "subfolder": "",
                                "type": "output",
                            },
                        ]
                    },
                },
            ),
        ],
    )
    fake.view_payloads["final.mp4"] = b"TEST_MAIN_MP4_BYTES"

    with make_runner(value, fake) as runner:
        submitted = runner.advance()
        assert submitted["status"] == "QUEUED"
        assert submitted["promptId"] == "prompt-1"
        assert read_disk_state(value)["promptId"] == "prompt-1"
        assert not any(request.method == "GET" for request in fake.requests)

        prompt_body = fake.prompt_bodies[0]
        assert prompt_body["client_id"] == f"tts-video-{value['attemptId']}"
        assert prompt_body["extra_data"]["attempt_id"] == value["attemptId"]
        assert (
            prompt_body["prompt"]["137"]["inputs"]["image"]
            == "TEST_input/TEST_attempt_1-image.png"
        )
        assert (
            prompt_body["prompt"]["155"]["inputs"]["video"]
            == "TEST_input/TEST_attempt_1-video.mp4"
        )
        assert prompt_body["prompt"]["129"]["inputs"]["noise_seed"] == 123
        assert prompt_body["prompt"]["180"]["inputs"]["seed"] == 100123
        assert value["graph"] == original_graph

        running = runner.advance()
        assert running["status"] == "RUNNING"
        assert "errorCode" not in running

        succeeded = runner.advance()
        assert succeeded["status"] == "SUCCEEDED"
        assert succeeded["sha256"] == hashlib.sha256(b"TEST_MAIN_MP4_BYTES").hexdigest()
        output_path = Path(succeeded["outputPath"])
        assert output_path.is_file()
        assert output_path.read_bytes() == b"TEST_MAIN_MP4_BYTES"
        assert read_disk_state(value)["status"] == "SUCCEEDED"

        history_gets = sum(
            1
            for request in fake.requests
            if request.method == "GET" and request.url.path.startswith("/history/")
        )
        terminal_again = runner.advance()
        assert terminal_again == succeeded
        assert (
            sum(
                1
                for request in fake.requests
                if request.method == "GET" and request.url.path.startswith("/history/")
            )
            == history_gets
        )

    with make_runner(value, fake) as restarted:
        after_restart = restarted.run()
        assert after_restart["status"] == "SUCCEEDED"
        assert fake.prompt_post_count == 1


def test_restart_recovers_prompt_id_without_new_prompt(tmp_path: Path) -> None:
    value = fixtures.runner_spec(tmp_path)
    fake = fixtures.FakeComfyUI()
    with make_runner(value, fake) as first:
        assert first.advance()["promptId"] == "prompt-1"

    fake.history_queue("prompt-1", [{}, fixtures.history_entry("prompt-1")])
    with make_runner(value, fake) as resumed:
        assert resumed.advance()["status"] == "RUNNING"

    with make_runner(value, fake) as resumed_again:
        final = resumed_again.run(max_wait_seconds=1)
        assert final["status"] == "SUCCEEDED"
        assert final["promptId"] == "prompt-1"
        assert fake.prompt_post_count == 1


def test_uncertain_submission_stays_unknown_and_never_reposts(tmp_path: Path) -> None:
    value = fixtures.runner_spec(tmp_path)
    fake = fixtures.FakeComfyUI()
    fake.submit_errors.append(httpx.ReadTimeout("response lost"))

    with make_runner(value, fake) as first:
        unknown = first.advance()
        assert unknown["status"] == "SUBMISSION_UNKNOWN"
        assert unknown["promptId"] is None
        assert unknown["errorCode"] == "SUBMISSION_UNKNOWN"
        assert read_disk_state(value)["status"] == "SUBMISSION_UNKNOWN"

    for _ in range(3):
        with make_runner(value, fake) as restarted:
            state = restarted.advance()
            assert state["status"] == "SUBMISSION_UNKNOWN"
            assert state["promptId"] is None

    assert fake.prompt_post_count == 1
    assert any(request.url.path == "/history" for request in fake.requests)


def test_uncertain_submission_reconciles_by_attempt_id_and_completes(
    tmp_path: Path,
) -> None:
    value = fixtures.runner_spec(tmp_path)
    fake = fixtures.FakeComfyUI()
    fake.submit_errors.append(httpx.ConnectTimeout("connection dropped after send"))

    with make_runner(value, fake) as first:
        assert first.advance()["status"] == "SUBMISSION_UNKNOWN"

    submitted = fake.prompt_bodies[0]
    recovered_entry = fixtures.history_entry("prompt-lost")
    recovered_entry["prompt"][2] = submitted["prompt"]
    recovered_entry["prompt"][3]["client_id"] = submitted["client_id"]
    unrelated = fixtures.history_entry("prompt-other", attempt_id="TEST_other_attempt")
    fake.all_history = {"prompt-lost": recovered_entry, "prompt-other": unrelated}
    fake.history_queue("prompt-lost", [fixtures.history_entry("prompt-lost")])

    with make_runner(value, fake) as reconciler:
        reconciled = reconciler.advance()
        assert reconciled["status"] == "QUEUED"
        assert reconciled["promptId"] == "prompt-lost"
        assert "errorCode" not in reconciled

        done = reconciler.run(max_wait_seconds=1)
        assert done["status"] == "SUCCEEDED"
        assert done["promptId"] == "prompt-lost"
        assert fake.prompt_post_count == 1


def test_reconcile_ambiguous_matches_remains_unknown(tmp_path: Path) -> None:
    value = fixtures.runner_spec(tmp_path)
    fake = fixtures.FakeComfyUI()
    fake.submit_errors.append(httpx.ReadTimeout("lost"))

    with make_runner(value, fake) as runner:
        assert runner.advance()["status"] == "SUBMISSION_UNKNOWN"
        fake.all_history = {
            "prompt-a": fixtures.history_entry("prompt-a"),
            "prompt-b": fixtures.history_entry("prompt-b"),
        }
        state = runner.advance()
        assert state["status"] == "SUBMISSION_UNKNOWN"
        assert state["promptId"] is None
        assert fake.prompt_post_count == 1


def test_crash_between_submit_intent_and_post_never_reposts(tmp_path: Path) -> None:
    value = fixtures.runner_spec(tmp_path)
    fake = fixtures.FakeComfyUI()
    runner = make_runner(value, fake)
    original_post = runner.http.post

    class SimulatedCrash(RuntimeError):
        pass

    def crash_on_prompt(path: str, **kwargs: Any) -> httpx.Response:
        if path == "/prompt":
            raise SimulatedCrash("killed before request dispatch")
        return original_post(path, **kwargs)

    runner.http.post = crash_on_prompt  # type: ignore[method-assign]
    with pytest.raises(SimulatedCrash):
        runner.advance()

    intent = read_disk_state(value)
    assert intent["submissionStarted"] is True
    assert intent["status"] == "SUBMISSION_UNKNOWN"
    runner.close()

    with make_runner(value, fake) as restarted:
        recovered = restarted.advance()
        assert recovered["status"] == "SUBMISSION_UNKNOWN"
        assert fake.prompt_post_count == 0


def test_definite_prompt_rejection_is_terminal_and_not_repeated(tmp_path: Path) -> None:
    value = fixtures.runner_spec(tmp_path)
    fake = fixtures.FakeComfyUI()
    fake.submit_status = 400

    with make_runner(value, fake) as first:
        failed = first.advance()
        assert failed["status"] == "FAILED"
        assert failed["errorCode"] == "COMFYUI_PROMPT_REJECTED"
        assert "outputPath" not in failed

    with make_runner(value, fake) as restarted:
        again = restarted.advance()
        assert again["status"] == "FAILED"
        assert again["errorCode"] == "COMFYUI_PROMPT_REJECTED"
        assert fake.prompt_post_count == 1


@pytest.mark.parametrize(
    ("outputs", "expected_code"),
    [
        (
            {"150": {"images": [{"filename": "a.png", "type": "output"}]}},
            "MAIN_VIDEO_CANDIDATES_INVALID",
        ),
        (
            {"188": {"videos": [{"filename": "other.mp4", "type": "output"}]}},
            "MAIN_VIDEO_CANDIDATES_INVALID",
        ),
        (
            {"150": {"videos": [{"filename": "clip.webm", "type": "output"}]}},
            "MAIN_VIDEO_CANDIDATES_INVALID",
        ),
        (
            {
                "150": {
                    "videos": [
                        {"filename": "a.mp4", "type": "output"},
                        {"filename": "b.mp4", "type": "output"},
                    ]
                }
            },
            "MAIN_VIDEO_AMBIGUOUS",
        ),
    ],
)
def test_missing_or_multiple_output_mp4_fails(
    tmp_path: Path, outputs: dict[str, Any], expected_code: str
) -> None:
    value = fixtures.runner_spec(tmp_path)
    fake = fixtures.FakeComfyUI()
    fake.history_queue(
        "prompt-1", [fixtures.history_entry("prompt-1", outputs=outputs)]
    )

    with make_runner(value, fake) as runner:
        runner.advance()
        failed = runner.advance()
        assert failed["status"] == "FAILED"
        assert failed["errorCode"] == expected_code
        assert failed["error"] == expected_code
        assert "outputPath" not in failed
        assert "sha256" not in failed
        assert fake.prompt_post_count == 1


def test_comfyui_execution_error_has_fixed_code(tmp_path: Path) -> None:
    value = fixtures.runner_spec(tmp_path)
    fake = fixtures.FakeComfyUI()
    entry = fixtures.history_entry(
        "prompt-1",
        outputs={},
        status={
            "status_str": "error",
            "completed": False,
            "messages": [["execution_error", {"exception_message": "boom"}]],
        },
    )
    fake.history_queue("prompt-1", [entry])
    with make_runner(value, fake) as runner:
        runner.advance()
        failed = runner.advance()
        assert failed["status"] == "FAILED"
        assert failed["errorCode"] == "COMFYUI_EXECUTION_FAILED"


def test_poll_network_error_keeps_running_and_recovers(tmp_path: Path) -> None:
    value = fixtures.runner_spec(tmp_path)
    fake = fixtures.FakeComfyUI()
    fake.history_queue(
        "prompt-1",
        [httpx.ReadTimeout("poll timeout"), fixtures.history_entry("prompt-1")],
    )
    with make_runner(value, fake) as runner:
        runner.advance()
        transient = runner.advance()
        assert transient["status"] == "RUNNING"
        assert transient["lastErrorCode"] == "COMFYUI_POLL_UNAVAILABLE"
        final = runner.advance()
        assert final["status"] == "SUCCEEDED"
        assert fake.prompt_post_count == 1


def test_atomic_state_write_keeps_previous_state_and_cleans_tmp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    value = fixtures.runner_spec(tmp_path)
    fake = fixtures.FakeComfyUI()
    fake.history_queue("prompt-1", [{}])
    with make_runner(value, fake) as runner:
        runner.advance()
        target = runner.spec.state_path
        before = target.read_bytes()
        real_replace = os.replace

        def failing_replace(src: str | Path, dst: str | Path) -> None:
            if Path(dst) == target:
                raise OSError("simulated power loss before atomic replace")
            real_replace(src, dst)

        monkeypatch.setattr(instance_runner.os, "replace", failing_replace)
        with pytest.raises(OSError):
            runner.advance()

        assert target.read_bytes() == before
        assert json.loads(target.read_text(encoding="utf-8"))["status"] == "QUEUED"
        assert list(target.parent.glob("*.tmp")) == []
        assert list(target.parent.glob(".*.tmp")) == []

        monkeypatch.setattr(instance_runner.os, "replace", real_replace)
        assert runner.advance()["status"] == "RUNNING"
        assert list(target.parent.glob("*.tmp")) == []


def test_atomic_replace_observes_complete_old_and_new_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    value = fixtures.runner_spec(tmp_path)
    fake = fixtures.FakeComfyUI()
    fake.history_queue("prompt-1", [{}, fixtures.history_entry("prompt-1")])
    real_replace = os.replace
    observed: list[tuple[str, str]] = []

    def checking_replace(src: str | Path, dst: str | Path) -> None:
        if Path(dst).name == "state.json":
            old_status = (
                json.loads(Path(dst).read_text(encoding="utf-8"))["status"]
                if Path(dst).exists()
                else "MISSING"
            )
            new_status = json.loads(Path(src).read_text(encoding="utf-8"))["status"]
            observed.append((old_status, new_status))
        real_replace(src, dst)

    monkeypatch.setattr(instance_runner.os, "replace", checking_replace)
    with make_runner(value, fake) as runner:
        final = runner.run(max_wait_seconds=1)
        assert final["status"] == "SUCCEEDED"
    assert observed[0][0] == "MISSING"
    assert ("SUBMISSION_UNKNOWN", "QUEUED") in observed
    assert ("QUEUED", "RUNNING") in observed
    assert observed[-1] == ("RUNNING", "SUCCEEDED")


def test_conflicting_spec_for_same_attempt_is_rejected(tmp_path: Path) -> None:
    value = fixtures.runner_spec(tmp_path)
    fake = fixtures.FakeComfyUI()
    with make_runner(value, fake) as runner:
        assert runner.advance()["status"] == "QUEUED"

    changed = dict(value)
    changed["seed"] = 999
    with make_runner(changed, fake) as other:
        with pytest.raises(SpecError) as exc_info:
            other.advance()
        assert exc_info.value.code == ERROR_SPEC_CONFLICT
    assert fake.prompt_post_count == 1


def test_missing_local_input_fails_with_fixed_code(tmp_path: Path) -> None:
    value = fixtures.runner_spec(tmp_path, image=str(tmp_path / "missing.png"))
    fake = fixtures.FakeComfyUI()
    with make_runner(value, fake) as runner:
        failed = runner.advance()
        assert failed["status"] == "FAILED"
        assert failed["errorCode"] == "INPUT_FILE_MISSING"
        assert fake.prompt_post_count == 0


def test_signed_url_inputs_are_uploaded_without_persisting_signature(
    tmp_path: Path,
) -> None:
    value = fixtures.runner_spec(
        tmp_path,
        image="https://cdn.example.com/pic.png?X-Amz-Signature=secret-image-token",
        video="https://cdn.example.com/clip.mp4?token=secret-video-token",
    )
    fake = fixtures.FakeComfyUI()
    fake.history_queue("prompt-1", [fixtures.history_entry("prompt-1")])
    with make_runner(value, fake) as runner:
        final = runner.run(max_wait_seconds=1)
        assert final["status"] == "SUCCEEDED"
        prompt = fake.prompt_bodies[0]["prompt"]
        assert prompt["137"]["inputs"]["image"].endswith("-image.png")
        assert prompt["155"]["inputs"]["video"].endswith("-video.mp4")

    state_text = runner.spec.state_path.read_text(encoding="utf-8")
    assert "secret-image-token" not in state_text
    assert "secret-video-token" not in state_text
    assert (
        read_state(value["stateDirectory"], value["attemptId"])["status"] == "SUCCEEDED"
    )


def test_omitted_seed_is_generated_once_and_persisted(tmp_path: Path) -> None:
    value = fixtures.runner_spec(tmp_path, seed=None)
    value.pop("seed")
    fake = fixtures.FakeComfyUI()
    with make_runner(value, fake) as runner:
        submitted = runner.advance()
        assert submitted["status"] == "QUEUED"
        assert isinstance(submitted["seed"], int)
    with make_runner(value, fake) as restarted:
        state = restarted.advance()
        assert state["seed"] == submitted["seed"]
        assert fake.prompt_post_count == 1


def test_local_cancel_is_idempotent_and_blocks_resubmission(tmp_path: Path) -> None:
    value = fixtures.runner_spec(tmp_path)
    fake = fixtures.FakeComfyUI()
    with make_runner(value, fake) as runner:
        runner.advance()
        cancelled = runner.cancel()
        assert cancelled["status"] == "FAILED"
        assert cancelled["errorCode"] == "CANCELLED"
        again = runner.cancel()
        assert again == cancelled
        assert fake.prompt_post_count == 1


def _bridge_spec() -> dict[str, Any]:
    graph = fixtures.workflow_graph()
    return {
        "attemptId": "TEST_attempt_1",
        "workflow": graph,
        "graph": graph,
        "stagedInputs": {
            "image": "/tmp/tts-video-generation/TEST_work/image.png",
            "video": "/tmp/tts-video-generation/TEST_work/video.mp4",
        },
        "seed": 123,
        "outputNode": "150",
    }


def test_ssh_bridge_submit_writes_fixed_spec_and_runs_once() -> None:
    ssh = fixtures.FakeSshSession()
    work_dir = "/tmp/tts-video-generation/TEST_attempt_1-0123456789ab"
    spec_path = f"{work_dir}/spec.json"
    ssh.results.append(
        (
            0,
            json.dumps(
                {"attemptId": "TEST_attempt_1", "status": "QUEUED", "promptId": "p-1"}
            ),
            "",
        )
    )
    state = instance_runner.submit(ssh, _bridge_spec(), work_dir)
    assert state["status"] == "QUEUED"
    assert state["promptId"] == "p-1"
    written = json.loads(ssh.files[spec_path])
    assert written["image"].endswith("/image.png")
    assert written["video"].endswith("/video.mp4")
    assert written["stateDirectory"] == work_dir
    assert written["outputNode"] == 150
    assert "--once" in ssh.commands[0]
    assert "tts_erp_v2.video_generation.instance_runner" in ssh.commands[0]


def test_ssh_bridge_unknown_submission_raises_unknown_kind_without_retry() -> None:
    ssh = fixtures.FakeSshSession()
    work_dir = "/tmp/tts-video-generation/TEST_attempt_1-0123456789ab"
    unknown = {
        "attemptId": "TEST_attempt_1",
        "status": "SUBMISSION_UNKNOWN",
        "errorCode": "SUBMISSION_UNKNOWN",
    }
    ssh.results.extend([(0, json.dumps(unknown), ""), (0, json.dumps(unknown), "")])
    with pytest.raises(ProviderError) as exc_info:
        instance_runner.submit(ssh, _bridge_spec(), work_dir)
    assert exc_info.value.kind == "SUBMISSION_UNKNOWN"
    assert len(ssh.commands) == 1


def test_ssh_bridge_status_and_cancel_use_fixed_paths() -> None:
    ssh = fixtures.FakeSshSession()
    work_dir = "/tmp/tts-video-generation/TEST_attempt_1-0123456789ab"
    done = {
        "attemptId": "TEST_attempt_1",
        "status": "SUCCEEDED",
        "promptId": "p-1",
        "outputPath": f"{work_dir}/TEST_attempt_1/output.mp4",
        "sha256": "a" * 64,
    }
    ssh.results.append((0, json.dumps(done), ""))
    state = instance_runner.status(ssh, "TEST_attempt_1", work_dir)
    assert state["status"] == "SUCCEEDED"
    assert "--once" in ssh.commands[-1]
    assert f"{work_dir}/spec.json" in ssh.commands[-1]

    ssh.results.append(RuntimeError("ssh connection lost"))
    with pytest.raises(ProviderError) as exc_info:
        instance_runner.status(ssh, "TEST_attempt_1", work_dir)
    assert exc_info.value.kind == "READ_UNAVAILABLE"

    cancelled = {
        "attemptId": "TEST_attempt_1",
        "status": "FAILED",
        "errorCode": "CANCELLED",
    }
    ssh.results.append((0, json.dumps(cancelled), ""))
    result = instance_runner.cancel(ssh, "TEST_attempt_1", work_dir)
    assert result is not None and result["errorCode"] == "CANCELLED"
    assert "--cancel" in ssh.commands[-1]


def test_ssh_bridge_rejects_unsafe_attempt_id_before_remote_side_effect() -> None:
    ssh = fixtures.FakeSshSession()
    bad = {**_bridge_spec(), "attemptId": "TEST_attempt_1; touch /tmp/pwn"}
    with pytest.raises(SpecError):
        instance_runner.submit(ssh, bad, "/tmp/tts-video-generation/TEST_x")
    assert ssh.commands == []
    assert ssh.files == {}
