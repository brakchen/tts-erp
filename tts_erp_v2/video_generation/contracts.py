from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

JsonValue = Any
RemoteStatus = Literal[
    "ACCEPTED", "QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"
]
ProviderAction = Literal["submit", "refresh", "cancel"]
MAX_SEED = 2**53 - 1 - 100000


class ContractError(ValueError):
    pass


@dataclass
class JobSnapshot:
    id: str
    batch_id: str
    mode: str
    workflow_id: str
    workflow_version: int
    inputs: dict[str, Any]
    seed: int
    identity: dict[str, Any]
    config: dict[str, Any]

    def validate(self) -> None:
        if type(self.seed) is not int or not 0 <= self.seed <= MAX_SEED:
            raise ContractError("UNSAFE_SEED")
        for name, content_type in (("image", "image/"), ("video", "video/")):
            source = self.inputs.get(name)
            if (
                not isinstance(source, dict)
                or not source.get("bucket")
                or not source.get("objectKey")
                or not isinstance(source.get("contentType"), str)
                or not source["contentType"].startswith(content_type)
            ):
                raise ContractError(f"FROZEN_{name.upper()}_REQUIRED")


@dataclass(frozen=True)
class AttemptSnapshot:
    id: str
    number: int
    task_id: str | None = None
    resource_id: str | None = None
    provider_state: dict[str, JsonValue] = field(default_factory=dict)


@dataclass(frozen=True)
class ResourceSnapshot:
    id: str
    batch_id: str
    provider_profile_id: str
    remote_id: str | None
    sku_name: str | None
    status: str
    provider_state: dict[str, JsonValue] = field(default_factory=dict)


@dataclass(frozen=True)
class OutputRef:
    kind: Literal["http", "sftp"]
    value: str
    node_id: str
    filename: str = "video.mp4"
    content_type: str = "video/mp4"


@dataclass(frozen=True)
class ResourceUpdate:
    remote_id: str | None = None
    status: str | None = None
    provider_state: dict[str, JsonValue] = field(default_factory=dict)
    receipt: dict[str, JsonValue] = field(default_factory=dict)
    error: str | None = None


@dataclass(frozen=True)
class ProviderUpdate:
    remote_id: str | None = None
    status: RemoteStatus | None = None
    provider_state: dict[str, JsonValue] = field(default_factory=dict)
    output: OutputRef | None = None
    usage: dict[str, JsonValue] | None = None
    receipt: dict[str, JsonValue] = field(default_factory=dict)
    error: str | None = None


@dataclass(frozen=True)
class ProviderCommand:
    action: ProviderAction
    job: JobSnapshot
    attempt: AttemptSnapshot
    workflow: Any
    resource: ResourceSnapshot | None = None


class ProviderError(RuntimeError):
    def __init__(
        self,
        code: str,
        *,
        kind: Literal[
            "DEFINITE_REJECTION",
            "READ_UNAVAILABLE",
            "SUBMISSION_UNKNOWN",
            "CONFIGURATION",
            "REMOTE_FAILED",
            "OUTPUT_INVALID",
        ],
        receipt: dict[str, JsonValue] | None = None,
    ) -> None:
        super().__init__(code)
        self.kind = kind
        self.receipt = receipt or {}


class ProviderAdapter(Protocol):
    def advance(self, command: ProviderCommand) -> ProviderUpdate: ...

    def download(self, output: OutputRef, destination: Path) -> None: ...

    def list_skus(self, area_name: str) -> list[dict[str, JsonValue]]: ...

    def provision(
        self, resource: ResourceSnapshot, config: dict[str, JsonValue]
    ) -> ResourceUpdate: ...

    def release(self, resource: ResourceSnapshot) -> ResourceUpdate: ...


def main_output(outputs: list[OutputRef], *, output_node: str) -> OutputRef:
    candidates = [
        output
        for output in outputs
        if output.node_id == output_node
        and output.content_type.lower() in {"mp4", "video", "video/mp4"}
    ]
    if not candidates:
        raise ContractError("MAIN_VIDEO_CANDIDATES_INVALID")
    if len(candidates) != 1:
        raise ContractError("MAIN_VIDEO_AMBIGUOUS")
    return candidates[0]
