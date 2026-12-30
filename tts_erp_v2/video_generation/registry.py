from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from tts_erp_v2.runninghub.workflow import MAX_SEED
from tts_erp_v2.runninghub.workflow import prepare as prepare_runninghub
from tts_erp_v2.runninghub.workflow import validate_graph as validate_runninghub


class RegistryError(ValueError):
    pass


@dataclass(frozen=True)
class WorkflowContract:
    workflow_id: str
    version: int
    providers: tuple[str, ...]
    output_node: str
    output_spec: dict[str, Any]
    benchmark_seconds: Decimal | None


@dataclass(frozen=True)
class PreparedWorkflow:
    graph: dict[str, Any]
    node_info_list: list[dict[str, Any]]
    output_node: str
    output_spec: dict[str, Any]


@dataclass(frozen=True)
class WorkflowBinding:
    contract: WorkflowContract
    provider: str
    graph: dict[str, Any]
    validation: dict[str, Any]

    def prepare(self, image: str, video: str, seed: int) -> PreparedWorkflow:
        if type(seed) is not int or not 0 <= seed <= MAX_SEED:
            raise RegistryError("UNSAFE_SEED")
        if self.provider == "runninghub":
            graph, nodes = prepare_runninghub(
                self.graph,
                image,
                video,
                seed,
                self.validation.get("instructions", {}),
            )
            return PreparedWorkflow(
                graph, nodes, self.contract.output_node, self.contract.output_spec
            )
        graph = copy.deepcopy(self.graph)
        graph["137"]["inputs"]["image"] = image
        graph["155"]["inputs"]["video"] = video
        nodes = [
            {"nodeId": "137", "fieldName": "image", "fieldValue": image},
            {"nodeId": "155", "fieldName": "video", "fieldValue": video},
        ]
        for item in self.validation["seedNodes"]:
            value = seed + item["offset"]
            graph[item["nodeId"]]["inputs"][item["fieldName"]] = value
            nodes.append(
                {
                    "nodeId": item["nodeId"],
                    "fieldName": item["fieldName"],
                    "fieldValue": value,
                }
            )
        return PreparedWorkflow(
            graph, nodes, self.contract.output_node, self.contract.output_spec
        )


CONTRACTS = {
    ("outfit-h3", 1): WorkflowContract(
        "outfit-h3",
        1,
        ("runninghub",),
        "150",
        {"width": 576, "height": 1024, "fps": 24, "frames": 120, "seconds": 5.0},
        None,
    ),
    ("motion-sol16", 1): WorkflowContract(
        "motion-sol16",
        1,
        ("aigate",),
        "150",
        {
            "width": 720,
            "height": 1280,
            "fps": 24,
            "frames": 360,
            "seconds": 15.0,
            "codec": "h264",
            "audio": "silent",
        },
        Decimal("233.53"),
    ),
    ("motion-sol", 1): WorkflowContract(
        "motion-sol",
        1,
        ("aigate",),
        "150",
        {
            "width": 720,
            "height": 1280,
            "fps": 24,
            "frames": 360,
            "seconds": 15.0,
            "codec": "h264",
            "audio": "silent",
        },
        Decimal("271.50"),
    ),
}


def workflow_contract(workflow_id: str, version: int) -> WorkflowContract:
    try:
        return CONTRACTS[(workflow_id, version)]
    except KeyError:
        raise RegistryError("WORKFLOW_VERSION_NOT_FOUND") from None


def bind_workflow(
    workflow_id: str,
    version: int,
    *,
    provider: str,
    graph: dict[str, Any],
    validation: dict[str, Any],
) -> WorkflowBinding:
    contract = workflow_contract(workflow_id, version)
    if provider not in contract.providers:
        raise RegistryError("PROVIDER_WORKFLOW_UNSUPPORTED")
    if provider == "runninghub":
        graph = validate_runninghub(graph)
        return WorkflowBinding(contract, provider, graph, validation)
    if not isinstance(graph, dict) or any(
        not isinstance(node, dict)
        or not isinstance(node.get("class_type"), str)
        or not isinstance(node.get("inputs"), dict)
        for node in graph.values()
    ):
        raise RegistryError("API_GRAPH_REQUIRED")
    expected = {
        "137": ("LoadImage", "image"),
        "155": ("VHS_LoadVideo", "video"),
        "150": ("VHS_VideoCombine", None),
    }
    for node_id, (class_type, field) in expected.items():
        node = graph.get(node_id, {})
        if node.get("class_type") != class_type:
            raise RegistryError(f"WORKFLOW_MAPPING_REQUIRED: node {node_id}")
        if field and not isinstance(node["inputs"].get(field), str):
            raise RegistryError(f"WORKFLOW_MAPPING_REQUIRED: {node_id}.{field}")
    seed_nodes = validation.get("seedNodes")
    if not isinstance(seed_nodes, list) or not seed_nodes:
        raise RegistryError("WORKFLOW_MAPPING_REQUIRED: seedNodes")
    for item in seed_nodes:
        if (
            not isinstance(item, dict)
            or set(item) != {"nodeId", "fieldName", "offset"}
            or type(item["offset"]) is not int
            or item["offset"] < 0
            or not isinstance(
                graph.get(item["nodeId"], {}).get("inputs", {}).get(item["fieldName"]),
                int,
            )
        ):
            raise RegistryError("WORKFLOW_MAPPING_REQUIRED: seedNodes")
    return WorkflowBinding(contract, provider, copy.deepcopy(graph), validation)


def estimate_duration(
    workflow_id: str, version: int, *, job_count: int, gpu_count: int
) -> Decimal:
    if type(job_count) is not int or job_count < 1:
        raise RegistryError("INVALID_JOB_COUNT")
    if type(gpu_count) is not int or not 1 <= gpu_count <= 8:
        raise RegistryError("INVALID_GPU_COUNT")
    benchmark = workflow_contract(workflow_id, version).benchmark_seconds
    if benchmark is None:
        raise RegistryError("ESTIMATE_UNAVAILABLE")
    return Decimal(math.ceil(job_count / gpu_count)) * benchmark
