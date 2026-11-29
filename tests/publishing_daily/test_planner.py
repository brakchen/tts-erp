from __future__ import annotations

from copy import deepcopy
from uuid import uuid4

import pytest

from tts_erp_v2.publishing.daily.domain import DailyError
from tts_erp_v2.publishing.daily.planner import allocate_products, normalize_manifest

pytestmark = [pytest.mark.domain_publishing]


def _manifest():
    return {"businessDate": "2026-11-29", "storePlans": [{"shopPk": 4,
        "accountsSnapshot": [{"accountId": "TEST_account", "accountName": "TEST_name", "deviceSerial": "TEST_phone"}],
        "videos": [{"publicationKey": str(uuid4()), "sourceId": "TEST_source", "relativePath": "TEST/video.mp4", "sha256": "a" * 64, "sizeBytes": 20, "productId": "TEST_product", "videoIndex": 1, "caption": "TEST_caption", "accountId": "TEST_account", "deviceSerial": "TEST_phone"}]}]}


@pytest.mark.parametrize("path", ["C:/video.mp4", "../video.mp4", "TEST/readme.txt", "/tmp/video.mp4"])
def test_manifest_rejects_non_video_and_escaping_paths(path):
    manifest = _manifest()
    manifest["storePlans"][0]["videos"][0]["relativePath"] = path
    with pytest.raises(DailyError):
        normalize_manifest(manifest)


def test_manifest_never_converts_missing_material_to_zero_plan():
    manifest = _manifest()
    manifest["storePlans"][0]["videos"] = []
    with pytest.raises(DailyError, match="VIDEOS_REQUIRED_NOT_UNKNOWN_ZERO"):
        normalize_manifest(manifest)


def test_entire_product_stays_with_one_account():
    manifest = _manifest()
    store = manifest["storePlans"][0]
    store["accountsSnapshot"].append({"accountId": "TEST_second", "deviceSerial": "TEST_phone"})
    second = deepcopy(store["videos"][0])
    second.update(publicationKey=str(uuid4()), accountId="TEST_second")
    store["videos"].append(second)
    with pytest.raises(DailyError, match="PRODUCT_SPLIT_ACROSS_ACCOUNTS"):
        normalize_manifest(manifest)


def test_freeze_rejects_account_device_mismatch():
    manifest = _manifest()
    manifest["storePlans"][0]["videos"][0]["deviceSerial"] = "TEST_wrong"
    with pytest.raises(DailyError, match="VIDEO_ACCOUNT_NOT_IN_FROZEN_ROSTER"):
        normalize_manifest(manifest)


def test_manifest_hash_is_recomputed_and_allocation_is_deterministic():
    manifest = _manifest()
    assert normalize_manifest(manifest)["manifestHash"] == normalize_manifest(deepcopy(manifest))["manifestHash"]
    manifest["manifestHash"] = "0" * 64
    with pytest.raises(DailyError, match="MANIFEST_HASH_MISMATCH"):
        normalize_manifest(manifest)
    assert allocate_products(["TEST_1", "TEST_2", "TEST_3"], ["TEST_a", "TEST_b"]) == {"TEST_1": "TEST_a", "TEST_2": "TEST_a", "TEST_3": "TEST_b"}


def test_publication_marker_is_frozen_and_media_cannot_be_rekeyed_twice():
    manifest = _manifest()
    frozen = normalize_manifest(manifest)
    video = frozen["storePlans"][0]["videos"][0]
    assert video["publicationMarker"] in video["caption"].split()
    assert normalize_manifest(frozen)["manifestHash"] == frozen["manifestHash"]
    second = deepcopy(manifest["storePlans"][0]["videos"][0])
    second["publicationKey"] = str(uuid4())
    manifest["storePlans"][0]["videos"].append(second)
    with pytest.raises(DailyError, match="DUPLICATE_MEDIA_INTENT"):
        normalize_manifest(manifest)
