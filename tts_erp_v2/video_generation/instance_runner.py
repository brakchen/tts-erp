from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import posixpath
import re
import secrets
import shlex
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self
from urllib.parse import quote, urlsplit

import httpx

from tts_erp_v2.video_generation.contracts import MAX_SEED, ProviderError

DEFAULT_COMFYUI_URL = "http://127.0.0.1:8188"
OUTPUT_NODE = "150"
IMAGE_NODE = "137"
VIDEO_NODE = "155"
STATE_FILENAME = "state.json"
STATE_VERSION = 1

STATUSES = frozenset({"QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "SUBMISSION_UNKNOWN"})
TERMINAL_STATUSES = frozenset({"SUCCEEDED", "FAILED"})

ERROR_INVALID_SPEC = "INVALID_SPEC"
ERROR_SPEC_CONFLICT = "SPEC_CONFLICT"
ERROR_INPUT_FILE_MISSING = "INPUT_FILE_MISSING"
ERROR_INPUT_DOWNLOAD_FAILED = "INPUT_DOWNLOAD_FAILED"
ERROR_INPUT_UPLOAD_FAILED = "INPUT_UPLOAD_FAILED"
ERROR_GRAPH_INVALID = "INVALID_GRAPH"
ERROR_PROMPT_REJECTED = "COMFYUI_PROMPT_REJECTED"
ERROR_SUBMISSION_UNKNOWN = "SUBMISSION_UNKNOWN"
ERROR_EXECUTION_FAILED = "COMFYUI_EXECUTION_FAILED"
ERROR_VIDEO_MISSING = "MAIN_VIDEO_CANDIDATES_INVALID"
ERROR_VIDEO_AMBIGUOUS = "MAIN_VIDEO_AMBIGUOUS"

_ATTEMPT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_PROMPT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_MAX_INPUT_BYTES = 2 * 1024 * 1024 * 1024


class SpecError(ValueError):
    def __init__(
        self, code: str = ERROR_INVALID_SPEC, detail: str | None = None
    ) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class StateError(RuntimeError):
    pass


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _canonical_hash(value: Any) -> str:
    raw = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _validate_attempt_id(value: Any) -> str:
    if not isinstance(value, str) or not _ATTEMPT_RE.fullmatch(value):
        raise SpecError(detail="attemptId")
    return value


def _validate_local_base_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise SpecError(detail="comfyuiUrl") from exc
    if (
        parsed.scheme != "http"
        or parsed.hostname not in _LOOPBACK_HOSTS
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or port is not None
        and not 1 <= port <= 65535
    ):
        raise SpecError(detail="comfyuiUrl")
    host = (
        f"[{parsed.hostname}]" if ":" in str(parsed.hostname) else str(parsed.hostname)
    )
    return f"http://{host}" + (f":{port}" if port else "")


def _is_source_string(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        return False
    if "://" not in value:
        return True
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    return (
        parsed.scheme in {"http", "https"}
        and bool(parsed.hostname)
        and parsed.username is None
        and parsed.password is None
    )


def _validate_graph(graph: Any, output_node: str) -> dict[str, Any]:
    if not isinstance(graph, dict) or not graph:
        raise SpecError(detail="graph")
    for node_id, node in graph.items():
        if (
            not isinstance(node_id, str)
            or not isinstance(node, dict)
            or not isinstance(node.get("class_type"), str)
            or not isinstance(node.get("inputs"), dict)
        ):
            raise SpecError(detail="graph")
    expected = {
        IMAGE_NODE: "LoadImage",
        VIDEO_NODE: "VHS_LoadVideo",
        output_node: "VHS_VideoCombine",
    }
    for node_id, class_type in expected.items():
        node = graph.get(node_id)
        if not isinstance(node, dict) or node.get("class_type") != class_type:
            raise SpecError(detail=f"graph.{node_id}")
    return copy.deepcopy(graph)


def _validate_seed_nodes(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise SpecError(detail="seedNodes")
    result: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in value:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("nodeId"), str)
            or not isinstance(item.get("fieldName"), str)
            or type(item.get("offset")) is not int
            or item["offset"] < 0
            or (item["nodeId"], item["fieldName"]) in seen
        ):
            raise SpecError(detail="seedNodes")
        seen.add((item["nodeId"], item["fieldName"]))
        result.append(
            {
                "nodeId": item["nodeId"],
                "fieldName": item["fieldName"],
                "offset": item["offset"],
            }
        )
    return result


class RunnerSpec:
    def __init__(
        self,
        *,
        attempt_id: str,
        graph: dict[str, Any],
        image: str,
        video: str,
        seed: int | None,
        output_node: str,
        state_directory: Path,
        seed_nodes: list[dict[str, Any]] | None = None,
        comfyui_url: str = DEFAULT_COMFYUI_URL,
    ) -> None:
        self.attempt_id = _validate_attempt_id(attempt_id)
        if output_node != OUTPUT_NODE and output_node != 150:  # type: ignore[comparison-overlap]
            raise SpecError(detail="outputNode")
        self.output_node = OUTPUT_NODE
        self.graph = _validate_graph(graph, self.output_node)
        if not _is_source_string(image) or not _is_source_string(video):
            raise SpecError(detail="inputs")
        self.image = image
        self.video = video
        if seed is not None and (type(seed) is not int or not 0 <= seed <= MAX_SEED):
            raise SpecError(detail="seed")
        self.seed = seed
        if not isinstance(state_directory, Path) or not str(state_directory).strip():
            raise SpecError(detail="stateDirectory")
        self.state_directory = state_directory.expanduser().resolve()
        self.seed_nodes = _validate_seed_nodes(seed_nodes or [])
        self.comfyui_url = _validate_local_base_url(comfyui_url)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> RunnerSpec:
        if not isinstance(value, Mapping):
            raise SpecError()
        graph = value.get("graph", value.get("workflow"))
        raw_seed_nodes = value.get("seedNodes")
        if (
            "graph" in value
            and "workflow" in value
            and value["graph"] != value["workflow"]
        ):
            raise SpecError(detail="graph")
        seed = value.get("seed")
        output_node = value.get("outputNode", OUTPUT_NODE)
        if isinstance(output_node, int) and type(output_node) is int:
            normalized_output_node: Any = (
                str(output_node) if output_node == 150 else output_node
            )
        else:
            normalized_output_node = output_node
        state_directory = value.get("stateDirectory")
        if (
            not isinstance(state_directory, str)
            or not state_directory.strip()
            or "\x00" in state_directory
        ):
            raise SpecError(detail="stateDirectory")
        return cls(
            attempt_id=value.get("attemptId"),
            graph=graph,
            image=value.get("image"),
            video=value.get("video"),
            seed=seed,
            output_node=normalized_output_node,
            state_directory=Path(state_directory),
            seed_nodes=raw_seed_nodes,
            comfyui_url=value.get("comfyuiUrl", DEFAULT_COMFYUI_URL)
            if isinstance(value.get("comfyuiUrl", DEFAULT_COMFYUI_URL), str)
            else "",
        )

    @property
    def client_id(self) -> str:
        return f"tts-video-{self.attempt_id}"

    def hash_payload(self) -> dict[str, Any]:
        return {
            "attemptId": self.attempt_id,
            "graph": self.graph,
            "image": self.image,
            "video": self.video,
            "seed": self.seed,
            "outputNode": self.output_node,
            "seedNodes": self.seed_nodes,
        }

    @property
    def spec_hash(self) -> str:
        return _canonical_hash(self.hash_payload())

    @property
    def attempt_dir(self) -> Path:
        return self.state_directory / self.attempt_id

    @property
    def state_path(self) -> Path:
        return self.attempt_dir / STATE_FILENAME


def parse_spec(
    value: RunnerSpec | Mapping[str, Any] | str | bytes | Path,
) -> RunnerSpec:
    if isinstance(value, RunnerSpec):
        return value
    if isinstance(value, Path):
        try:
            raw = json.loads(value.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SpecError() from exc
        return RunnerSpec.from_dict(raw)
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SpecError() from exc
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise SpecError() from exc
    if not isinstance(value, Mapping):
        raise SpecError()
    return RunnerSpec.from_dict(value)


def state_path(state_directory: str | Path, attempt_id: str) -> Path:
    safe_attempt = _validate_attempt_id(attempt_id)
    return Path(state_directory).expanduser().resolve() / safe_attempt / STATE_FILENAME


def _read_json_file(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StateError("STATE_UNREADABLE") from exc
    if not isinstance(value, dict) or value.get("status") not in STATUSES:
        raise StateError("STATE_INVALID")
    return value


def read_state(state_directory: str | Path, attempt_id: str) -> dict[str, Any] | None:
    path = state_path(state_directory, attempt_id)
    if not path.exists():
        return None
    return _read_json_file(path)


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        if os.name != "nt":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _url_suffix(source: str, default: str) -> str:
    name = Path(urlsplit(source).path).name if "://" in source else Path(source).name
    suffix = Path(name).suffix.lower()
    if 2 <= len(suffix) <= 10 and suffix[1:].isalnum():
        return suffix
    return default


@contextmanager
def _attempt_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


class InstanceRunner:
    def __init__(
        self,
        spec: RunnerSpec | Mapping[str, Any] | str | bytes | Path,
        *,
        base_url: str | None = None,
        transport: httpx.BaseTransport | None = None,
        client: httpx.Client | None = None,
        download_client: httpx.Client | None = None,
        poll_interval: float = 5.0,
        timeout_seconds: float = 60.0,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.spec = parse_spec(spec)
        if base_url is not None:
            self.base_url = _validate_local_base_url(base_url)
        else:
            self.base_url = self.spec.comfyui_url
        self._owns_client = client is None
        self.http = client or httpx.Client(
            base_url=self.base_url,
            transport=transport,
            timeout=timeout_seconds,
            trust_env=False,
            follow_redirects=False,
        )
        self._owns_download_client = download_client is None
        self.download_http = download_client or httpx.Client(
            transport=transport,
            timeout=timeout_seconds,
            trust_env=False,
            follow_redirects=False,
        )
        self.poll_interval = max(0.0, float(poll_interval))
        self._sleeper = sleeper

    def close(self) -> None:
        if self._owns_client:
            self.http.close()
        if self._owns_download_client:
            self.download_http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _save(self, state: dict[str, Any]) -> dict[str, Any]:
        state["version"] = STATE_VERSION
        state["attemptId"] = self.spec.attempt_id
        state["specHash"] = self.spec.spec_hash
        state["outputNode"] = self.spec.output_node
        state["updatedAt"] = _utc_now()
        _write_json_atomic(self.spec.state_path, state)
        return state

    def _fail(self, state: dict[str, Any], code: str) -> dict[str, Any]:
        state["status"] = "FAILED"
        state["errorCode"] = code
        state["error"] = code
        state.pop("lastErrorCode", None)
        return self._save(state)

    def _clear_errors(self, state: dict[str, Any]) -> None:
        for key in ("errorCode", "error", "lastErrorCode"):
            state.pop(key, None)

    def _load_or_init_state(self) -> dict[str, Any]:
        path = self.spec.state_path
        if path.exists():
            state = _read_json_file(path)
            if state.get("attemptId") != self.spec.attempt_id:
                raise StateError("STATE_ATTEMPT_MISMATCH")
            if state.get("specHash") != self.spec.spec_hash:
                raise SpecError(
                    ERROR_SPEC_CONFLICT, "attemptId already bound to other spec"
                )
            return state
        if self.spec.attempt_dir.is_symlink():
            raise StateError("STATE_DIRECTORY_SYMLINK")
        seed = (
            self.spec.seed
            if self.spec.seed is not None
            else secrets.randbelow(MAX_SEED + 1)
        )
        return {
            "version": STATE_VERSION,
            "attemptId": self.spec.attempt_id,
            "specHash": self.spec.spec_hash,
            "outputNode": self.spec.output_node,
            "status": "QUEUED",
            "promptId": None,
            "seed": seed,
            "submissionStarted": False,
            "createdAt": _utc_now(),
        }

    def _materialize_input(
        self, source: str, kind: str, default_suffix: str
    ) -> tuple[Path | None, str | None]:
        if "://" not in source:
            path = Path(source).expanduser()
            if not path.is_file():
                return None, ERROR_INPUT_FILE_MISSING
            return path, None
        target_dir = self.spec.attempt_dir / "inputs"
        target = target_dir / f"{kind}{_url_suffix(source, default_suffix)}"
        part = target.with_suffix(target.suffix + ".part")
        target_dir.mkdir(parents=True, exist_ok=True)
        try:
            with self.download_http.stream("GET", source) as response:
                response.raise_for_status()
                size = 0
                with part.open("wb") as handle:
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > _MAX_INPUT_BYTES:
                            raise httpx.HTTPError("input too large")
                        handle.write(chunk)
            if size == 0:
                raise httpx.HTTPError("empty input")
            os.replace(part, target)
            return target, None
        except (httpx.HTTPError, OSError):
            return None, ERROR_INPUT_DOWNLOAD_FAILED
        finally:
            part.unlink(missing_ok=True)

    def _upload_input(self, path: Path, remote_stem: str) -> str:
        suffix = path.suffix if 2 <= len(path.suffix) <= 10 else ".bin"
        filename = f"{remote_stem}{suffix}"
        with path.open("rb") as handle:
            response = self.http.post(
                "/upload/image",
                files={"image": (filename, handle, "application/octet-stream")},
                data={"type": "input", "overwrite": "true"},
            )
        response.raise_for_status()
        body = response.json()
        if (
            not isinstance(body, dict)
            or not isinstance(body.get("name"), str)
            or not body["name"]
        ):
            raise ValueError("upload name missing")
        name = body["name"]
        subfolder = body.get("subfolder")
        if isinstance(subfolder, str) and subfolder:
            return f"{subfolder.strip('/')}/{name}"
        return name

    def _prepare_graph(self, seed: int) -> dict[str, Any]:
        image_path, image_error = self._materialize_input(
            self.spec.image, "image", ".png"
        )
        if image_path is None:
            raise SpecError(image_error or ERROR_INPUT_FILE_MISSING)
        video_path, video_error = self._materialize_input(
            self.spec.video, "video", ".mp4"
        )
        if video_path is None:
            raise SpecError(video_error or ERROR_INPUT_FILE_MISSING)

        graph = copy.deepcopy(self.spec.graph)
        try:
            image_name = self._upload_input(image_path, f"{self.spec.attempt_id}-image")
            video_name = self._upload_input(video_path, f"{self.spec.attempt_id}-video")
        except (httpx.HTTPError, OSError, ValueError) as exc:
            raise SpecError(ERROR_INPUT_UPLOAD_FAILED) from exc

        graph[IMAGE_NODE]["inputs"]["image"] = image_name
        graph[VIDEO_NODE]["inputs"]["video"] = video_name
        for item in self.spec.seed_nodes:
            node_id = item["nodeId"]
            field_name = item["fieldName"]
            node = graph.get(node_id)
            if not isinstance(node, dict) or field_name not in node["inputs"]:
                raise SpecError(ERROR_GRAPH_INVALID)
            value = seed + item["offset"]
            if value < 0 or value > 2**53 - 1:
                raise SpecError(ERROR_GRAPH_INVALID)
            node["inputs"][field_name] = value
        return graph

    def _reconcile(self, state: dict[str, Any]) -> dict[str, Any]:
        try:
            response = self.http.get("/history")
            response.raise_for_status()
            entries = response.json()
        except (httpx.HTTPError, ValueError):
            state["lastErrorCode"] = ERROR_SUBMISSION_UNKNOWN
            return self._save(state)
        if not isinstance(entries, dict):
            state["lastErrorCode"] = ERROR_SUBMISSION_UNKNOWN
            return self._save(state)
        matches = [
            prompt_id
            for prompt_id, entry in entries.items()
            if isinstance(prompt_id, str)
            and _PROMPT_ID_RE.fullmatch(prompt_id)
            and isinstance(entry, dict)
            and self._entry_matches_attempt(entry)
        ]
        if len(matches) != 1:
            state["lastErrorCode"] = ERROR_SUBMISSION_UNKNOWN
            return self._save(state)
        self._clear_errors(state)
        state["promptId"] = matches[0]
        state["status"] = "QUEUED"
        return self._save(state)

    def _entry_matches_attempt(self, entry: dict[str, Any]) -> bool:
        client_id = self.spec.client_id
        candidates: list[Mapping[str, Any]] = []
        prompt = entry.get("prompt")
        if (
            isinstance(prompt, list)
            and len(prompt) >= 4
            and isinstance(prompt[3], Mapping)
        ):
            candidates.append(prompt[3])
        elif isinstance(prompt, Mapping):
            candidates.append(prompt)
        if isinstance(entry.get("extra_data"), Mapping):
            candidates.append(entry["extra_data"])
        for meta in candidates:
            if (
                meta.get("client_id") == client_id
                or meta.get("attempt_id") == self.spec.attempt_id
            ):
                return True
            nested = meta.get("extra_data")
            if isinstance(nested, Mapping) and (
                nested.get("client_id") == client_id
                or nested.get("attempt_id") == self.spec.attempt_id
            ):
                return True
        return False

    def _submit(self, state: dict[str, Any]) -> dict[str, Any]:
        try:
            graph = self._prepare_graph(int(state["seed"]))
        except SpecError as exc:
            code = exc.code if exc.code != ERROR_INVALID_SPEC else ERROR_GRAPH_INVALID
            return self._fail(state, code)

        state["submissionStarted"] = True
        state["status"] = "SUBMISSION_UNKNOWN"
        state.pop("lastErrorCode", None)
        self._save(state)

        try:
            response = self.http.post(
                "/prompt",
                json={
                    "prompt": graph,
                    "client_id": self.spec.client_id,
                    "extra_data": {"attempt_id": self.spec.attempt_id},
                },
            )
        except httpx.HTTPError:
            state["errorCode"] = ERROR_SUBMISSION_UNKNOWN
            state["error"] = ERROR_SUBMISSION_UNKNOWN
            return self._save(state)

        if 200 <= response.status_code < 300:
            try:
                body = response.json()
            except ValueError:
                body = None
            prompt_id = body.get("prompt_id") if isinstance(body, dict) else None
            if isinstance(prompt_id, str) and _PROMPT_ID_RE.fullmatch(prompt_id):
                self._clear_errors(state)
                state["promptId"] = prompt_id
                state["status"] = "QUEUED"
                return self._save(state)
            state["errorCode"] = ERROR_SUBMISSION_UNKNOWN
            state["error"] = ERROR_SUBMISSION_UNKNOWN
            return self._save(state)

        if 400 <= response.status_code < 500 and response.status_code not in {
            408,
            425,
            429,
        }:
            return self._fail(state, ERROR_PROMPT_REJECTED)
        state["errorCode"] = ERROR_SUBMISSION_UNKNOWN
        state["error"] = ERROR_SUBMISSION_UNKNOWN
        return self._save(state)

    def _video_candidates(self, node_output: Any) -> list[dict[str, Any]]:
        if not isinstance(node_output, dict):
            return []
        found: dict[tuple[str, str, str], dict[str, Any]] = {}
        for key in ("videos", "images", "gifs"):
            items = node_output.get(key)
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                filename = item.get("filename")
                subfolder = item.get("subfolder") or ""
                file_type = item.get("type") or "output"
                if (
                    isinstance(filename, str)
                    and filename.lower().endswith(".mp4")
                    and isinstance(subfolder, str)
                    and isinstance(file_type, str)
                    and file_type == "output"
                ):
                    found[(filename, subfolder, file_type)] = {
                        "filename": filename,
                        "subfolder": subfolder,
                        "type": file_type,
                    }
        return [found[key] for key in sorted(found)]

    def _execution_failed(self, entry: dict[str, Any]) -> bool:
        status = entry.get("status")
        if not isinstance(status, dict):
            return False
        if status.get("status_str") in {"error", "failed"}:
            return True
        messages = status.get("messages")
        return isinstance(messages, list) and any(
            isinstance(message, (list, tuple))
            and message
            and message[0] in {"execution_error", "execution_interrupted"}
            for message in messages
        )

    def _poll_prompt(self, state: dict[str, Any]) -> dict[str, Any]:
        prompt_id = state["promptId"]
        if not isinstance(prompt_id, str) or not _PROMPT_ID_RE.fullmatch(prompt_id):
            return self._fail(state, ERROR_GRAPH_INVALID)
        try:
            response = self.http.get(f"/history/{quote(prompt_id, safe='')}")
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError):
            state["status"] = "RUNNING"
            state["lastErrorCode"] = "COMFYUI_POLL_UNAVAILABLE"
            return self._save(state)
        if not isinstance(body, dict):
            state["status"] = "RUNNING"
            state["lastErrorCode"] = "COMFYUI_POLL_UNAVAILABLE"
            return self._save(state)

        entry = body.get(prompt_id)
        if entry is None and not body:
            state["status"] = "RUNNING"
            state.pop("lastErrorCode", None)
            return self._save(state)
        if not isinstance(entry, dict):
            state["status"] = "RUNNING"
            state.pop("lastErrorCode", None)
            return self._save(state)

        state["status"] = "RUNNING"
        state.pop("lastErrorCode", None)
        if self._execution_failed(entry):
            return self._fail(state, ERROR_EXECUTION_FAILED)

        outputs = entry.get("outputs")
        node_output = (
            outputs.get(self.spec.output_node) if isinstance(outputs, dict) else None
        )
        status = entry.get("status")
        finished = (
            (isinstance(status, dict) and status.get("completed") is True)
            or (isinstance(status, dict) and status.get("status_str") == "success")
            or (status is None and isinstance(outputs, dict) and bool(outputs))
            or node_output is not None
        )
        if not finished:
            return self._save(state)

        candidates = self._video_candidates(node_output)
        if not candidates:
            return self._fail(state, ERROR_VIDEO_MISSING)
        if len(candidates) != 1:
            return self._fail(state, ERROR_VIDEO_AMBIGUOUS)

        candidate = candidates[0]
        try:
            download = self.http.get("/view", params=candidate)
            download.raise_for_status()
            content = download.content
            if not content:
                raise httpx.HTTPError("empty output")
        except httpx.HTTPError:
            state["lastErrorCode"] = "OUTPUT_DOWNLOAD_UNAVAILABLE"
            return self._save(state)

        output_path = self.spec.attempt_dir / "output.mp4"
        part_path = output_path.with_suffix(".mp4.part")
        try:
            part_path.write_bytes(content)
            os.replace(part_path, output_path)
        except OSError:
            return self._fail(state, "OUTPUT_WRITE_FAILED")
        finally:
            part_path.unlink(missing_ok=True)

        self._clear_errors(state)
        state["status"] = "SUCCEEDED"
        state["outputPath"] = str(output_path.resolve())
        state["sha256"] = hashlib.sha256(content).hexdigest()
        return self._save(state)

    def advance(self) -> dict[str, Any]:
        lock_path = self.spec.state_directory / f"{self.spec.attempt_id}.lock"
        with _attempt_lock(lock_path):
            state = self._load_or_init_state()
            status = state["status"]
            if status in TERMINAL_STATUSES:
                return state
            if state.get("promptId"):
                return self._poll_prompt(state)
            if state.get("submissionStarted") or status == "SUBMISSION_UNKNOWN":
                state["status"] = "SUBMISSION_UNKNOWN"
                state["errorCode"] = ERROR_SUBMISSION_UNKNOWN
                state["error"] = ERROR_SUBMISSION_UNKNOWN
                return self._reconcile(state)
            return self._submit(state)

    def cancel(self) -> dict[str, Any]:
        lock_path = self.spec.state_directory / f"{self.spec.attempt_id}.lock"
        with _attempt_lock(lock_path):
            state = self._load_or_init_state()
            if state["status"] in TERMINAL_STATUSES:
                return state
            prompt_id = state.get("promptId")
            try:
                if isinstance(prompt_id, str) and _PROMPT_ID_RE.fullmatch(prompt_id):
                    self.http.post("/queue", json={"delete": [prompt_id]})
                self.http.post("/interrupt")
            except httpx.HTTPError:
                pass
            return self._fail(state, "CANCELLED")

    def run(self, *, max_wait_seconds: float | None = None) -> dict[str, Any]:
        deadline = (
            time.monotonic() + max_wait_seconds
            if max_wait_seconds is not None
            else None
        )
        while True:
            state = self.advance()
            if state["status"] not in {"QUEUED", "RUNNING"}:
                return state
            if deadline is not None and time.monotonic() >= deadline:
                return state
            self._sleeper(self.poll_interval)


def run_spec(
    spec: RunnerSpec | Mapping[str, Any] | str | bytes | Path,
    *,
    base_url: str | None = None,
    transport: httpx.BaseTransport | None = None,
    wait: bool = True,
    poll_interval: float = 5.0,
    max_wait_seconds: float | None = None,
) -> dict[str, Any]:
    with InstanceRunner(
        spec,
        base_url=base_url,
        transport=transport,
        poll_interval=poll_interval,
    ) as runner:
        return (
            runner.run(max_wait_seconds=max_wait_seconds) if wait else runner.advance()
        )


def _default_remote_work_dir(attempt_id: str) -> str:
    safe_attempt = _validate_attempt_id(attempt_id)
    digest = hashlib.sha256(safe_attempt.encode("utf-8")).hexdigest()[:12]
    safe_short = safe_attempt[:80]
    return f"/tmp/tts-video-generation/{safe_short}-{digest}"


def _checked_work_dir(work_dir: str | None, attempt_id: str) -> str:
    value = work_dir or _default_remote_work_dir(attempt_id)
    if not isinstance(value, str) or not value.startswith("/") or "\x00" in value:
        raise ValueError("INVALID_REMOTE_WORK_DIR")
    return posixpath.normpath(value)


def _remote_python() -> str:
    candidate = os.environ.get("TTS_INSTANCE_RUNNER_PYTHON", "python3")
    return candidate if re.fullmatch(r"[A-Za-z0-9_./-]+", candidate) else "python3"


def _remote_runner_command(*args: str) -> str:
    tokens = [
        _remote_python(),
        "-m",
        "tts_erp_v2.video_generation.instance_runner",
        *args,
    ]
    return " ".join(shlex.quote(token) for token in tokens)


def _ssh_run(ssh: Any, command: str, timeout: float) -> tuple[int, str, str]:
    raw = ssh.run(command, timeout=timeout)
    if isinstance(raw, int):
        return raw, "", ""
    if isinstance(raw, Mapping):
        code = raw.get("exit_code", raw.get("exitCode", raw.get("returncode", 0)))
        out = raw.get("stdout", "")
        err = raw.get("stderr", "")
        return int(code), str(out or ""), str(err or "")
    if isinstance(raw, (tuple, list)) and len(raw) >= 3:
        return int(raw[0]), str(raw[1] or ""), str(raw[2] or "")
    code = getattr(raw, "exit_code", getattr(raw, "returncode", 0))
    return (
        int(code),
        str(getattr(raw, "stdout", "") or ""),
        str(getattr(raw, "stderr", "") or ""),
    )


def _state_from_output(stdout: str) -> dict[str, Any] | None:
    text = stdout.strip()
    if not text:
        return None
    candidates = [text, *reversed(text.splitlines())]
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(value, dict) and value.get("status") in STATUSES:
            return value
    return None


def _raise_unknown_from_state(state: dict[str, Any]) -> None:
    if state.get("status") == "SUBMISSION_UNKNOWN":
        code = state.get("errorCode") or ERROR_SUBMISSION_UNKNOWN
        raise ProviderError(
            str(code),
            kind="SUBMISSION_UNKNOWN",
            receipt={
                "attemptId": state.get("attemptId"),
                "runnerStatus": "SUBMISSION_UNKNOWN",
            },
        )


def submit(
    ssh: Any,
    spec: Mapping[str, Any],
    work_dir: str | None = None,
) -> dict[str, Any]:
    """ERP-side SSH bridge used by AigateAdapter; idempotent by attemptId."""
    if not isinstance(spec, Mapping):
        raise ProviderError("INSTANCE_RUNNER_SPEC_INVALID", kind="CONFIGURATION")
    attempt_id = _validate_attempt_id(spec.get("attemptId"))
    remote_work_dir = _checked_work_dir(work_dir, attempt_id)
    staged = (
        spec.get("stagedInputs")
        if isinstance(spec.get("stagedInputs"), Mapping)
        else {}
    )
    graph = spec.get("graph", spec.get("workflow"))
    image = spec.get("image") or staged.get("image")
    video = spec.get("video") or staged.get("video")
    output_node = spec.get("outputNode", OUTPUT_NODE)
    if output_node not in {150, OUTPUT_NODE} or not isinstance(graph, dict):
        raise ProviderError("INSTANCE_RUNNER_SPEC_INVALID", kind="CONFIGURATION")
    if (
        not isinstance(image, str)
        or not image
        or not isinstance(video, str)
        or not video
    ):
        raise ProviderError("INSTANCE_RUNNER_INPUT_INVALID", kind="CONFIGURATION")
    remote_spec: dict[str, Any] = {
        "attemptId": attempt_id,
        "graph": graph,
        "image": image,
        "video": video,
        "seed": spec.get("seed"),
        "outputNode": 150,
        "stateDirectory": remote_work_dir,
    }
    if spec.get("seedNodes") is not None:
        remote_spec["seedNodes"] = spec["seedNodes"]
    if spec.get("comfyuiUrl") is not None:
        remote_spec["comfyuiUrl"] = spec["comfyuiUrl"]

    spec_path = posixpath.join(remote_work_dir, "spec.json")
    try:
        ssh.write_text(spec_path, json.dumps(remote_spec, ensure_ascii=False))
    except Exception as exc:
        raise ProviderError(
            "INSTANCE_RUNNER_SPEC_UPLOAD_FAILED", kind="READ_UNAVAILABLE"
        ) from exc
    command = _remote_runner_command("--spec", spec_path, "--once")
    try:
        exit_code, stdout, _ = _ssh_run(ssh, command, timeout=120)
    except Exception as exc:
        raise ProviderError(
            "INSTANCE_RUNNER_SUBMISSION_UNKNOWN", kind="SUBMISSION_UNKNOWN"
        ) from exc
    state = _state_from_output(stdout)
    if state is None:
        raise ProviderError(
            "INSTANCE_RUNNER_SUBMISSION_UNKNOWN",
            kind="SUBMISSION_UNKNOWN",
            receipt={"exitCode": exit_code},
        )
    _raise_unknown_from_state(state)
    return state


def status(
    ssh: Any,
    attempt_id: str,
    work_dir: str | None = None,
    spec: Mapping[str, Any] | None = None,
    spec_path: str | None = None,
) -> dict[str, Any]:
    """Advance the remote runner once and return its persisted state."""
    _validate_attempt_id(attempt_id)
    remote_work_dir = _checked_work_dir(work_dir, attempt_id)
    remote_spec_path = spec_path or posixpath.join(remote_work_dir, "spec.json")
    command = _remote_runner_command("--spec", remote_spec_path, "--once")
    try:
        exit_code, stdout, _ = _ssh_run(ssh, command, timeout=60)
    except Exception as exc:
        raise ProviderError(
            "INSTANCE_RUNNER_READ_UNAVAILABLE", kind="READ_UNAVAILABLE"
        ) from exc
    state = _state_from_output(stdout)
    if state is None:
        raise ProviderError(
            "INSTANCE_RUNNER_READ_UNAVAILABLE",
            kind="READ_UNAVAILABLE",
            receipt={"exitCode": exit_code},
        )
    _raise_unknown_from_state(state)
    return state


def cancel(
    ssh: Any,
    attempt_id: str,
    work_dir: str | None = None,
) -> dict[str, Any] | None:
    _validate_attempt_id(attempt_id)
    remote_work_dir = _checked_work_dir(work_dir, attempt_id)
    spec_path = posixpath.join(remote_work_dir, "spec.json")
    command = _remote_runner_command("--spec", spec_path, "--cancel")
    try:
        _, stdout, _ = _ssh_run(ssh, command, timeout=30)
    except Exception as exc:
        raise ProviderError(
            "INSTANCE_RUNNER_CANCEL_UNKNOWN", kind="READ_UNAVAILABLE"
        ) from exc
    return _state_from_output(stdout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fixed local ComfyUI attempt runner")
    parser.add_argument("--spec", help="Frozen spec JSON path, or - for stdin")
    parser.add_argument(
        "--once", action="store_true", help="Advance state once and exit"
    )
    parser.add_argument(
        "--status", action="store_true", help="Read persisted state only"
    )
    parser.add_argument(
        "--cancel", action="store_true", help="Cancel local ComfyUI job"
    )
    parser.add_argument("--attempt-id")
    parser.add_argument("--state-directory")
    parser.add_argument("--max-wait-seconds", type=float)
    args = parser.parse_args(argv)

    try:
        if args.status:
            if not args.attempt_id or not args.state_directory:
                raise SpecError()
            value = read_state(args.state_directory, args.attempt_id)
            if value is None:
                value = {"attemptId": args.attempt_id, "found": False}
            print(json.dumps(value, ensure_ascii=False))
            return 0
        if args.spec == "-":
            raw: str | Path | None = sys.stdin.read()
        elif args.spec:
            raw = Path(args.spec)
        else:
            raise SpecError()
        spec = parse_spec(raw)
        with InstanceRunner(spec) as runner:
            if args.cancel:
                result = runner.cancel()
            else:
                result = (
                    runner.advance()
                    if args.once
                    else runner.run(max_wait_seconds=args.max_wait_seconds)
                )
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except SpecError as exc:
        print(
            json.dumps(
                {
                    "status": "FAILED",
                    "errorCode": exc.code,
                    "error": exc.code,
                }
            )
        )
        return 2
    except StateError as exc:
        print(
            json.dumps(
                {
                    "status": "FAILED",
                    "errorCode": str(exc),
                    "error": str(exc),
                }
            )
        )
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
