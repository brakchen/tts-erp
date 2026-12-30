from __future__ import annotations

from decimal import Decimal

import pytest

from tts_erp_v2.video_generation.registry import (
    RegistryError,
    bind_workflow,
    estimate_duration,
    workflow_contract,
)

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_unit]


def graph() -> dict:
    return {
        "137": {"class_type": "LoadImage", "inputs": {"image": "TEST.png"}},
        "155": {"class_type": "VHS_LoadVideo", "inputs": {"video": "TEST.mp4"}},
        "129": {"class_type": "KSampler", "inputs": {"noise_seed": 1}},
        "180": {"class_type": "KSampler", "inputs": {"seed": 2}},
        "150": {"class_type": "VHS_VideoCombine", "inputs": {}},
    }


def test_workflow_id_and_version_select_benchmark() -> None:
    contract = workflow_contract("motion-sol16", 1)
    assert contract.benchmark_seconds == Decimal("233.53")
    assert contract.output_spec["frames"] == 360
    assert estimate_duration("motion-sol16", 1, job_count=10, gpu_count=2) == Decimal(
        "1167.65"
    )
    assert estimate_duration("motion-sol", 1, job_count=5, gpu_count=2) == Decimal(
        "814.50"
    )


def test_estimate_rejects_unknown_workflow_or_card_count() -> None:
    with pytest.raises(RegistryError, match="WORKFLOW_VERSION_NOT_FOUND"):
        workflow_contract("motion-sol16", 2)
    with pytest.raises(RegistryError, match="INVALID_GPU_COUNT"):
        estimate_duration("motion-sol16", 1, job_count=1, gpu_count=0)


def test_binding_freezes_graph_and_provider_mapping() -> None:
    original = graph()
    binding = bind_workflow(
        "motion-sol16",
        1,
        provider="aigate",
        graph=original,
        validation={
            "seedNodes": [
                {"nodeId": "129", "fieldName": "noise_seed", "offset": 0},
                {"nodeId": "180", "fieldName": "seed", "offset": 100000},
            ]
        },
    )
    prepared = binding.prepare("openapi/TEST.png", "openapi/TEST.mp4", 123)
    assert prepared.graph["137"]["inputs"]["image"] == "openapi/TEST.png"
    assert prepared.graph["155"]["inputs"]["video"] == "openapi/TEST.mp4"
    assert prepared.graph["129"]["inputs"]["noise_seed"] == 123
    assert prepared.graph["180"]["inputs"]["seed"] == 100123
    assert prepared.output_node == "150"
    assert original["137"]["inputs"]["image"] == "TEST.png"


def test_binding_requires_explicit_seed_mapping_and_supported_provider() -> None:
    with pytest.raises(RegistryError, match="WORKFLOW_MAPPING_REQUIRED"):
        bind_workflow(
            "motion-sol16", 1, provider="aigate", graph=graph(), validation={}
        )
    with pytest.raises(RegistryError, match="PROVIDER_WORKFLOW_UNSUPPORTED"):
        bind_workflow(
            "motion-sol16", 1, provider="runninghub", graph=graph(), validation={}
        )
