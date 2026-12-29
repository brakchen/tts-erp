from __future__ import annotations

import importlib

from tests.video_search.conftest import make_snapshot


def _vectors(count: int = 250):
    np = importlib.import_module("numpy")
    rng = np.random.default_rng(7625)
    values = rng.normal(size=(count, 768)).astype(np.float32)
    values /= np.linalg.norm(values, axis=1, keepdims=True)
    return values


def _import_dataset(tmp_path, db_url: str, dataset: str, count: int = 250) -> None:
    destination, _ = make_snapshot(tmp_path, _vectors(count), dataset_id=dataset)
    importer = importlib.import_module("tts_erp_v2.video_search.importer")
    importer.import_snapshot(destination, db_url, confirm=True)


def _get(client, key: str, path: str):
    return client.get(path, headers={"X-API-Key": key})


def _post(client, key: str, path: str, body: dict):
    return client.post(path, headers={"X-API-Key": key}, json=body)


def test_seed_and_frozen_rank_contract(tmp_path, db_url: str, api_client, readonly_key: str) -> None:
    dataset = "TEST_api_frozen"
    _import_dataset(tmp_path, db_url, dataset)
    initial = _get(api_client, readonly_key, f"/v2/video-search/seed?awemeId=100000&near=false&datasetId={dataset}")
    assert initial.status_code == 200
    payload = initial.json()
    assert payload["datasetId"] == dataset
    assert payload["author"] == "TEST_author"
    assert payload["throughPk"] == 249
    assert payload["totalWorks"] == 250
    assert payload["distinctFiles"] == 250
    assert payload["candidateCount"] == 249
    assert payload["nearThreshold"] is None
    assert payload["rankerVersion"] == "1.0.0"
    assert payload["driveIndexUrl"].startswith("https://drive.google.com/")
    assert len(payload["items"]) == 100
    assert [item["confirmedAllowed"] for item in payload["items"][:20]] == [True] * 20
    assert all(not item["confirmedAllowed"] for item in payload["items"][20:])
    assert all(not item["replacedByFeedback"] for item in payload["items"])

    confirmed = [item["awemeId"] for item in payload["items"][:8]]
    response = _post(api_client, readonly_key, "/v2/video-search/rank", {
        "datasetId": dataset, "awemeId": "100000", "throughPk": 249, "near": False,
        "confirmed": confirmed,
    })
    assert response.status_code == 200
    ranked = response.json()
    assert ranked["confirmedCount"] == 8
    assert [item["awemeId"] for item in ranked["items"][:20]] == [
        item["awemeId"] for item in payload["items"][:20]
    ]
    base_ids = {item["awemeId"] for item in payload["items"]}
    for item in ranked["items"]:
        assert item["replacedByFeedback"] == (item["awemeId"] not in base_ids)
        assert isinstance(item["similarity"], float)


def test_duplicate_files_do_not_inflate_candidate_count(tmp_path, db_url: str, api_client, readonly_key: str) -> None:
    dataset = "TEST_api_duplicate_count"
    shared = "a" * 64
    destination, _ = make_snapshot(
        tmp_path,
        _vectors(5),
        dataset_id=dataset,
        hash_by_row={0: shared, 1: shared},
    )
    importer = importlib.import_module("tts_erp_v2.video_search.importer")
    importer.import_snapshot(destination, db_url, confirm=True)
    response = _get(api_client, readonly_key, f"/v2/video-search/seed?awemeId=100000&near=false&datasetId={dataset}")
    assert response.status_code == 200
    payload = response.json()
    assert payload["distinctFiles"] == 4
    assert payload["candidateCount"] == 3
    assert len(payload["items"]) == 3


def test_near_filter_and_small_pool_fallback(tmp_path, db_url: str, api_client, readonly_key: str) -> None:
    dataset = "TEST_api_near"
    _import_dataset(tmp_path, db_url, dataset, count=8)
    response = _get(api_client, readonly_key, f"/v2/video-search/seed?awemeId=100000&near=true&datasetId={dataset}")
    assert response.status_code == 200
    payload = response.json()
    assert payload["nearThreshold"] == 0.99
    assert payload["candidateCount"] < 101
    assert len(payload["items"]) == payload["candidateCount"]
    assert payload["ranking"] == "base-small-pool"
    assert all(not item["confirmedAllowed"] for item in payload["items"])


def test_search_errors_are_explicit(tmp_path, db_url: str, api_client, readonly_key: str) -> None:
    dataset = "TEST_api_errors"
    _import_dataset(tmp_path, db_url, dataset)
    assert _get(api_client, readonly_key, "/v2/video-search/seed?awemeId=999999999").status_code == 404
    stale = _post(api_client, readonly_key, "/v2/video-search/rank", {
        "datasetId": dataset, "awemeId": "100001", "throughPk": 0, "near": False, "confirmed": [],
    })
    assert stale.status_code == 409
    initial = _get(api_client, readonly_key, f"/v2/video-search/seed?awemeId=100000&near=false&datasetId={dataset}").json()
    invalid = _post(api_client, readonly_key, "/v2/video-search/rank", {
        "datasetId": dataset, "awemeId": "100000", "throughPk": 249, "near": False,
        "confirmed": [initial["items"][20]["awemeId"]],
    })
    assert invalid.status_code == 422
    assert "首屏前 20 条" in invalid.json()["detail"]
    assert api_client.get("/v2/video-search/seed?awemeId=100000").status_code == 401


def test_async_handlers_offload_vector_and_database_work() -> None:
    import inspect

    module = importlib.import_module("tts_erp_v2.api.v2.video_search")
    assert module.run_in_threadpool is not None
    assert inspect.iscoroutinefunction(module.search_seed)
    assert inspect.iscoroutinefunction(module.rank_seed)
