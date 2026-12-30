from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx


def workflow_graph() -> dict[str, Any]:
    return {
        "137": {"class_type": "LoadImage", "inputs": {"image": "TEST_template.png"}},
        "155": {
            "class_type": "VHS_LoadVideo",
            "inputs": {"video": "TEST_template.mp4"},
        },
        "129": {"class_type": "KSampler", "inputs": {"noise_seed": 1}},
        "180": {"class_type": "KSampler", "inputs": {"seed": 2}},
        "150": {
            "class_type": "VHS_VideoCombine",
            "inputs": {"filename_prefix": "TEST_out"},
        },
        "188": {"class_type": "SaveImage", "inputs": {"filename_prefix": "TEST_other"}},
    }


def runner_spec(tmp_path: Path, **overrides: Any) -> dict[str, Any]:
    image_path = tmp_path / "TEST_image.png"
    video_path = tmp_path / "TEST_video.mp4"
    if not image_path.exists():
        image_path.write_bytes(b"TEST_IMAGE_BYTES")
    if not video_path.exists():
        video_path.write_bytes(b"TEST_VIDEO_BYTES")
    value: dict[str, Any] = {
        "attemptId": "TEST_attempt_1",
        "graph": workflow_graph(),
        "image": str(image_path),
        "video": str(video_path),
        "seed": 123,
        "outputNode": 150,
        "stateDirectory": str(tmp_path / "TEST_state"),
        "seedNodes": [
            {"nodeId": "129", "fieldName": "noise_seed", "offset": 0},
            {"nodeId": "180", "fieldName": "seed", "offset": 100000},
        ],
    }
    value.update(overrides)
    return value


def history_entry(
    prompt_id: str,
    *,
    outputs: dict[str, Any] | None = None,
    attempt_id: str = "TEST_attempt_1",
    status: dict[str, Any] | None = None,
    client_id: str | None = None,
) -> dict[str, Any]:
    return {
        "prompt": [
            1,
            prompt_id,
            {},
            {
                "client_id": client_id or f"tts-video-{attempt_id}",
                "attempt_id": attempt_id,
            },
            ["150"],
        ],
        "status": status or {"status_str": "success", "completed": True},
        "outputs": outputs
        if outputs is not None
        else {
            "150": {
                "videos": [
                    {
                        "filename": "TEST_result.mp4",
                        "subfolder": "",
                        "type": "output",
                    }
                ]
            }
        },
    }


class FakeComfyUI:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.prompt_bodies: list[dict[str, Any]] = []
        self.upload_requests: list[httpx.Request] = []
        self.prompt_ids: list[str] = ["prompt-1"]
        self.submit_errors: list[Exception] = []
        self.submit_status = 200
        self.submit_body: dict[str, Any] | None = None
        self.history_pages: dict[str, list[Any]] = {}
        self.all_history: dict[str, Any] = {}
        self.view_payload = b"TEST_MP4_CONTENT"
        self.view_payloads: dict[str, bytes] = {}
        self.upload_status = 200

    @property
    def prompt_post_count(self) -> int:
        return sum(
            1
            for request in self.requests
            if request.method == "POST" and request.url.path == "/prompt"
        )

    def history_queue(self, prompt_id: str, items: list[Any]) -> None:
        self.history_pages[prompt_id] = list(items)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host not in {"127.0.0.1", "localhost"}:
            body = (
                b"TEST_REMOTE_IMAGE"
                if request.url.path.endswith(".png")
                else b"TEST_REMOTE_VIDEO"
            )
            return httpx.Response(200, content=body)

        path = request.url.path
        if request.method == "POST" and path == "/upload/image":
            self.upload_requests.append(request)
            if self.upload_status != 200:
                return httpx.Response(
                    self.upload_status, json={"error": "upload failed"}
                )
            disposition = ""
            for line in request.content.decode("latin1").splitlines():
                if "filename=" in line:
                    disposition = line
                    break
            filename = "uploaded.bin"
            if 'filename="' in disposition:
                filename = disposition.split('filename="', 1)[1].split('"', 1)[0]
            return httpx.Response(
                200,
                json={"name": filename, "subfolder": "TEST_input", "type": "input"},
            )

        if request.method == "POST" and path == "/prompt":
            body = json.loads(request.content.decode("utf-8"))
            self.prompt_bodies.append(body)
            if self.submit_errors:
                raise self.submit_errors.pop(0)
            if self.submit_status != 200:
                return httpx.Response(
                    self.submit_status, json={"error": "TEST_rejected"}
                )
            prompt_id = (
                self.prompt_ids.pop(0)
                if self.prompt_ids
                else f"prompt-{len(self.prompt_bodies)}"
            )
            return httpx.Response(
                200,
                json=self.submit_body or {"prompt_id": prompt_id},
            )

        if request.method == "GET" and path == "/history":
            return httpx.Response(200, json=self.all_history)

        if request.method == "GET" and path.startswith("/history/"):
            prompt_id = unquote(path.removeprefix("/history/"))
            queue = self.history_pages.get(prompt_id, [])
            item = queue.pop(0) if len(queue) > 1 else (queue[0] if queue else {})
            if isinstance(item, Exception):
                raise item
            if isinstance(item, dict) and item and prompt_id not in item:
                item = {prompt_id: item}
            return httpx.Response(200, json=item)

        if request.method == "POST" and path in {"/interrupt", "/queue"}:
            return httpx.Response(200, json={})

        if request.method == "GET" and path == "/view":
            filename = request.url.params.get("filename", "")
            return httpx.Response(
                200, content=self.view_payloads.get(filename, self.view_payload)
            )

        return httpx.Response(404, json={"error": "unexpected route"})


class FakeSshSession:
    def __init__(self) -> None:
        self.files: dict[str, str] = {}
        self.commands: list[str] = []
        self.results: list[Any] = []

    def write_text(self, remote_path: str, content: str) -> None:
        self.files[remote_path] = content

    def read_text(self, remote_path: str) -> str:
        return self.files[remote_path]

    def run(self, command: str, *, timeout: float = 60) -> tuple[int, str, str]:
        self.commands.append(command)
        item = self.results.pop(0) if self.results else (0, "{}", "")
        if isinstance(item, Exception):
            raise item
        if isinstance(item, dict):
            return 0, json.dumps(item), ""
        return item
