from __future__ import annotations

import pytest

from tts_erp_v2.video_generation.contracts import (
    ContractError,
    JobSnapshot,
    OutputRef,
    main_output,
)

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_unit]


def snapshot() -> JobSnapshot:
    return JobSnapshot(
        id="TEST_job",
        batch_id="TEST_batch",
        mode="dry-run",
        workflow_id="motion-sol16",
        workflow_version=1,
        inputs={
            "image": {
                "assetId": "1",
                "bucket": "TEST_bucket",
                "objectKey": "TEST_image.png",
                "filename": "TEST_image.png",
                "contentType": "image/png",
                "sizeBytes": 10,
            },
            "video": {
                "assetId": "2",
                "bucket": "TEST_bucket",
                "objectKey": "TEST_video.mp4",
                "filename": "TEST_video.mp4",
                "contentType": "video/mp4",
                "sizeBytes": 20,
            },
        },
        seed=123,
        identity={"requestId": "TEST_request"},
        config={"provider": "aigate"},
    )


def test_fixed_job_snapshot_accepts_image_video_and_seed() -> None:
    value = snapshot()
    value.validate()
    assert value.workflow_id == "motion-sol16"
    assert value.inputs["image"]["contentType"] == "image/png"


@pytest.mark.parametrize("seed", [True, -1, 2**53])
def test_fixed_job_snapshot_rejects_unsafe_seed(seed: object) -> None:
    value = snapshot()
    value.seed = seed  # type: ignore[assignment]
    with pytest.raises(ContractError, match="UNSAFE_SEED"):
        value.validate()


def test_fixed_job_snapshot_requires_frozen_assets() -> None:
    value = snapshot()
    value.inputs["image"]["objectKey"] = ""
    with pytest.raises(ContractError, match="FROZEN_IMAGE_REQUIRED"):
        value.validate()


def test_main_output_selects_only_the_contract_node() -> None:
    expected = OutputRef(
        kind="http", value="https://example.com/TEST.mp4", node_id="150"
    )
    other = OutputRef(
        kind="http", value="https://example.com/TEST_other.mp4", node_id="188"
    )
    assert main_output([other, expected], output_node="150") == expected


def test_main_output_rejects_missing_or_ambiguous_results() -> None:
    with pytest.raises(ContractError, match="MAIN_VIDEO_CANDIDATES_INVALID"):
        main_output([], output_node="150")
    duplicate = OutputRef(
        kind="http", value="https://example.com/TEST.mp4", node_id="150"
    )
    with pytest.raises(ContractError, match="MAIN_VIDEO_AMBIGUOUS"):
        main_output([duplicate, duplicate], output_node="150")
