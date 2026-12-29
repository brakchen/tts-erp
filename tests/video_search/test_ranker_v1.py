from __future__ import annotations

import hashlib

from .conftest import feature_module, normalized


def test_frozen_package_self_check_and_model_hash() -> None:
    ranker = feature_module("tts_erp_v2.video_search.ranker_v1.ranker")
    assert ranker.VERSION == "1.0.0"
    assert ranker.WEIGHTS_SHA256 == "89bebbd793c84985234ce9b203cd448a933727b707385001474db6d97aa47b65"
    raw = feature_module("tts_erp_v2.video_search.ranker_v1").MODEL_PATH.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == ranker.WEIGHTS_SHA256
    ranker._check()


def test_near_subset_is_seed_first_hash_distinct_and_thresholded() -> None:
    vectors = normalized([[1, 0], [1, 0], [0.98, 0.198997], [0, 1], [0.98, 0.198997]])
    duplicate = "a" * 64
    hashes = [duplicate, duplicate, "b" * 64, "c" * 64, "d" * 64]
    subset = feature_module("tts_erp_v2.video_search.ranker_v1.subset")
    selected = subset.near_subset(vectors, hashes, 0)
    assert selected.tolist() == [0, 2, 3, 4]
