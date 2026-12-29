from __future__ import annotations

import hashlib

from .conftest import feature_module, make_snapshot, normalized


def test_base_candidates_match_snapshot_scope_dedup_and_stable_order(
    tmp_path, db_url: str
) -> None:
    dataset = "TEST_query_base"
    shared_hash = hashlib.sha256(b"TEST_shared").hexdigest()
    vectors = normalized(
        [
            [1, 0],
            [1, 0],
            [0.6, 0.8],
            [0.6, 0.8],
            [0, 1],
            [1, 0],
            [0.6, 0.8],
        ]
    )
    destination, _ = make_snapshot(
        tmp_path,
        vectors,
        dataset_id=dataset,
        author_by_row={6: "TEST_other_author"},
        hash_by_row={0: shared_hash, 1: shared_hash},
    )
    importer = feature_module("tts_erp_v2.video_search.importer")
    importer.import_snapshot(destination, db_url, confirm=True)
    repository = feature_module("tts_erp_v2.video_search.repository")

    result = repository.base_candidates(
        db_url, dataset_id=dataset, aweme_id="100000", limit=100
    )
    assert [row.aweme_id for row in result] == ["100005", "100002", "100003", "100004"]
    assert [row.video_pk for row in result[1:3]] == [2, 3]
    assert result[1].similarity == result[2].similarity
    assert all(row.author_name == "TEST_author" for row in result)

    earlier = repository.base_candidates(
        db_url,
        dataset_id=dataset,
        aweme_id="100000",
        through_pk=3,
        limit=100,
    )
    assert [row.aweme_id for row in earlier] == ["100002", "100003"]


def test_base_candidates_rejects_seed_outside_snapshot(tmp_path, db_url: str) -> None:
    dataset = "TEST_query_missing_seed"
    destination, _ = make_snapshot(
        tmp_path, normalized([[1, 0], [0, 1]]), dataset_id=dataset
    )
    importer = feature_module("tts_erp_v2.video_search.importer")
    importer.import_snapshot(destination, db_url, confirm=True)
    repository = feature_module("tts_erp_v2.video_search.repository")

    import pytest

    with pytest.raises(ValueError, match="snapshot"):
        repository.base_candidates(
            db_url,
            dataset_id=dataset,
            aweme_id="100001",
            through_pk=0,
            limit=100,
        )
