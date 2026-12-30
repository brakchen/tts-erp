"""RunningHub adapter for the provider-neutral video generation contracts."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tts_erp_v2.runninghub import client as rh_client
from tts_erp_v2.runninghub.client import (
    DEFINITE_REJECTION_CODES,
    FATAL_CONFIGURATION_CODES,
    RemoteError,
    RunningHubClient,
    sanitize,
)
from tts_erp_v2.video_generation.contracts import (
    OutputRef,
    ProviderCommand,
    ProviderError,
    ProviderUpdate,
    ResourceSnapshot,
    ResourceUpdate,
)
from tts_erp_v2.video_generation.registry import PreparedWorkflow

VIDEO_OUTPUT_TYPES = {"mp4", "video", "video/mp4"}


class RunningHubAdapter:
    """Wrap RunningHubClient without owning its lifecycle or retry policy.

    Uploads stay in the worker so AssetUpload caching and quota scoping keep
    their existing single owner; ``command.workflow`` receives the prepared
    graph and nodeInfoList built from those uploaded names.
    """

    def __init__(
        self,
        client: RunningHubClient | Any | None = None,
        *,
        downloader: Callable[[str, Path], None] | None = None,
    ) -> None:
        self.client = client
        self._downloader = downloader

    def _secrets(self) -> tuple[str, ...]:
        key = getattr(self.client, "key", None)
        return (key,) if isinstance(key, str) and key else ()

    def build_create_body(self, workflow: Any, job: Any) -> dict[str, Any]:
        config = getattr(job, "config", None) or {}
        workflow_id = (
            config.get("upstreamWorkflowId")
            or config.get("providerWorkflowId")
            or config.get("workflowId")
            or getattr(job, "workflow_id", None)
        )
        if isinstance(workflow, PreparedWorkflow) or (
            hasattr(workflow, "graph") and hasattr(workflow, "node_info_list")
        ):
            graph, nodes = workflow.graph, workflow.node_info_list
        elif isinstance(workflow, dict) and "graph" in workflow:
            graph = workflow["graph"]
            nodes = workflow.get("nodeInfoList") or []
        else:
            raise ProviderError("WORKFLOW_PREPARATION_REQUIRED", kind="CONFIGURATION")
        return {
            "workflowId": workflow_id,
            "instanceType": config.get("instanceType"),
            "workflow": json.dumps(graph, ensure_ascii=False),
            "nodeInfoList": nodes,
        }

    def advance(self, command: ProviderCommand) -> ProviderUpdate:
        if command.action == "submit":
            return self._submit(command)
        if command.action == "refresh":
            return self._refresh(command)
        if command.action == "cancel":
            return self._cancel(command)
        raise ProviderError("UNSUPPORTED_PROVIDER_ACTION", kind="CONFIGURATION")

    def _submit(self, command: ProviderCommand) -> ProviderUpdate:
        body = self.build_create_body(command.workflow, command.job)
        if self.client is None:
            receipt: dict[str, Any] = {
                "code": 0,
                "data": {
                    "taskId": "dry-" + command.attempt.id,
                    "taskStatus": "QUEUED",
                    "promptTips": {"result": True},
                },
            }
            return self._submit_update(receipt)
        try:
            receipt = self.client.create(body)
        except RemoteError as error:
            raise ProviderError(
                "CREATE_OUTCOME_REQUIRES_RECONCILIATION",
                kind="SUBMISSION_UNKNOWN",
                receipt=sanitize(error.receipt, self._secrets()),
            ) from None
        return self._submit_update(receipt)

    def _submit_update(self, receipt: dict[str, Any]) -> ProviderUpdate:
        clean = sanitize(receipt, self._secrets())
        data = receipt.get("data") if isinstance(receipt.get("data"), dict) else {}
        task_id = data.get("taskId")
        code = receipt.get("code") if type(receipt.get("code")) is int else None
        task_status = str(data.get("taskStatus") or "QUEUED")
        provider_state: dict[str, Any] = {"taskStatus": task_status, "code": code}
        if code in FATAL_CONFIGURATION_CODES:
            provider_state["fatalConfiguration"] = True
        valid_task_id = (
            isinstance(task_id, (str, int))
            and not isinstance(task_id, bool)
            and bool(str(task_id))
        )
        if valid_task_id:
            error: str | None = None
            tips = data.get("promptTips")
            try:
                tips = json.loads(tips) if isinstance(tips, str) else tips
            except ValueError:
                tips = {"result": False}
            if isinstance(tips, dict) and (
                tips.get("result") is False or tips.get("node_errors")
            ):
                error = "WORKFLOW_VALIDATION_REPORTED_ERRORS"
            if code not in {0, 804, 813}:
                error = "UPSTREAM_REPORTED_ERROR_WITH_TASK_ID"
            return ProviderUpdate(
                remote_id=str(task_id),
                status="QUEUED",
                provider_state=provider_state,
                error=error,
                receipt=clean,
            )
        if code in DEFINITE_REJECTION_CODES:
            raise ProviderError(
                "CREATE_REJECTED", kind="DEFINITE_REJECTION", receipt=clean
            )
        raise ProviderError(
            "CREATE_RESPONSE_MISSING_TASK_ID", kind="SUBMISSION_UNKNOWN", receipt=clean
        )

    def _refresh(self, command: ProviderCommand) -> ProviderUpdate:
        task_id = command.attempt.task_id
        if not task_id:
            raise ProviderError("TASK_ID_REQUIRED", kind="CONFIGURATION")
        if self.client is None:
            result: dict[str, Any] = {"status": "SUCCESS", "results": []}
        else:
            try:
                result = self.client.query(task_id)
            except RemoteError as error:
                raise ProviderError(
                    str(error),
                    kind="READ_UNAVAILABLE",
                    receipt=sanitize(error.receipt, self._secrets()),
                ) from None
        raw_status = result.get("status")
        mapped: Any = {
            "SUCCESS": "SUCCEEDED",
            "FAILED": "FAILED",
            "QUEUED": "QUEUED",
            "RUNNING": "RUNNING",
        }.get(raw_status)
        workflow = command.workflow
        output_node = (
            getattr(workflow, "output_node", None)
            or command.job.config.get("outputNode")
            or "150"
        )
        output_node = str(output_node)
        output: OutputRef | None = None
        provider_state: dict[str, Any] = {"cloudStatus": raw_status}
        if raw_status == "SUCCESS":
            results = result.get("results")
            if not isinstance(results, list):
                provider_state["outputError"] = "SUCCESS_RESULTS_UNAVAILABLE"
            else:
                videos = [
                    item
                    for item in results
                    if isinstance(item, dict)
                    and str(item.get("outputType", item.get("fileType", ""))).lower()
                    in VIDEO_OUTPUT_TYPES
                ]
                explicit = [
                    item
                    for item in videos
                    if str(item.get("nodeId", "")) == output_node
                ]
                candidates = explicit or [
                    item for item in videos if not item.get("nodeId")
                ]
                if not candidates:
                    provider_state["outputError"] = "MAIN_VIDEO_CANDIDATES_INVALID"
                elif len(candidates) != 1:
                    provider_state["outputError"] = "MAIN_VIDEO_AMBIGUOUS"
                else:
                    url = candidates[0].get("url") or candidates[0].get("fileUrl")
                    if not isinstance(url, str) or not url:
                        provider_state["outputError"] = "RESULT_URL_MISSING"
                    else:
                        output = OutputRef(
                            kind="http",
                            value=url,
                            node_id=str(candidates[0].get("nodeId") or output_node),
                            filename="raw.mp4",
                            content_type="video/mp4",
                        )
        usage = (
            sanitize(result["usage"], self._secrets())
            if isinstance(result.get("usage"), dict)
            else None
        )
        return ProviderUpdate(
            remote_id=task_id,
            status=mapped,
            provider_state=provider_state,
            output=output,
            usage=usage,
            receipt=sanitize(result, self._secrets()),
            error="CLOUD_TASK_FAILED" if raw_status == "FAILED" else None,
        )

    def _cancel(self, command: ProviderCommand) -> ProviderUpdate:
        task_id = command.attempt.task_id or ""
        if self.client is None:
            return ProviderUpdate(
                remote_id=task_id or None,
                status="CANCELLED",
                receipt={"simulated": True},
            )
        try:
            receipt = self.client.cancel(task_id)
        except RemoteError as error:
            raise ProviderError(
                str(error),
                kind="READ_UNAVAILABLE",
                receipt=sanitize(error.receipt, self._secrets()),
            ) from None
        return ProviderUpdate(
            remote_id=task_id,
            status="CANCELLED",
            receipt=sanitize(receipt, self._secrets()),
        )

    def download(self, output: OutputRef, destination: Path) -> None:
        if output.kind != "http":
            raise ProviderError("UNSUPPORTED_OUTPUT_KIND", kind="OUTPUT_INVALID")
        try:
            if self._downloader is not None:
                self._downloader(output.value, destination)
            else:
                rh_client.download(output.value, destination)
        except RemoteError as error:
            raise ProviderError(
                str(error), kind="OUTPUT_INVALID", receipt=error.receipt
            ) from None

    def list_skus(self, area_name: str) -> list[dict[str, Any]]:
        return []

    def provision(
        self, resource: ResourceSnapshot, config: dict[str, Any]
    ) -> ResourceUpdate:
        return ResourceUpdate(
            remote_id=resource.remote_id,
            status="READY",
            provider_state=dict(resource.provider_state),
        )

    def release(self, resource: ResourceSnapshot) -> ResourceUpdate:
        return ResourceUpdate(
            remote_id=resource.remote_id,
            status="RELEASED",
            provider_state=dict(resource.provider_state),
        )
