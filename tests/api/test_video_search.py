from __future__ import annotations

import importlib

import pytest

from tests.video_search.conftest import make_snapshot


def _vectors(count: int = 250):
    np = importlib.import_module("numpy")
    rng = np.random.default_rng(7625)
    values = rng.normal(size=(count, 768)).astype(np.float32)
    values /= np.linalg.norm(values, axis=1, keepdims=True)
    return values


def _import_dataset(tmp_path, db_url: str, dataset: str, count: int = 250, vectors=None) -> None:
    destination, _ = make_snapshot(tmp_path, _vectors(count) if vectors is None else vectors, dataset_id=dataset)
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


def test_upload_video_searches_the_whole_dataset(tmp_path, db_url: str, api_client, readonly_key: str, monkeypatch) -> None:
    dataset = "TEST_api_upload_video"
    vectors = _vectors()
    _import_dataset(tmp_path, db_url, dataset, vectors=vectors)
    module = importlib.import_module("tts_erp_v2.api.v2.video_search")
    calls = []

    def encode(data, media_kind):
        calls.append((data, media_kind))
        return vectors[0]

    monkeypatch.setattr(module, "encode_media", encode, raising=False)
    response = api_client.post(
        f"/v2/video-search/upload?datasetId={dataset}",
        files={"file": ("query.mp4", b"TEST video bytes", "video/mp4")},
        headers={"X-API-Key": readonly_key},
    )
    assert response.status_code == 200
    payload = response.json()
    assert calls == [(b"TEST video bytes", "video")]
    assert payload["datasetId"] == dataset
    assert payload["mediaKind"] == "video"
    assert payload["throughPk"] == 249
    assert payload["totalWorks"] == 250
    assert payload["distinctFiles"] == 250
    assert payload["candidateCount"] == 250
    assert len(payload["items"]) == 100
    first = payload["items"][0]
    assert first["similarity"] == pytest.approx(1.0, abs=1e-6)
    assert first == {
        "rank": 1,
        "awemeId": "100000",
        "videoPk": 0,
        "author": "TEST_author",
        "similarity": first["similarity"],
        "confirmedAllowed": False,
        "replacedByFeedback": False,
    }


def test_upload_image_uses_the_same_vector_space(tmp_path, db_url: str, api_client, readonly_key: str, monkeypatch) -> None:
    dataset = "TEST_api_upload_image"
    vectors = _vectors()
    _import_dataset(tmp_path, db_url, dataset, vectors=vectors)
    module = importlib.import_module("tts_erp_v2.api.v2.video_search")
    monkeypatch.setattr(module, "encode_media", lambda data, kind: vectors[10], raising=False)
    response = api_client.post(
        f"/v2/video-search/upload?datasetId={dataset}",
        files={"file": ("query.png", b"TEST image bytes", "image/png")},
        headers={"X-API-Key": readonly_key},
    )
    assert response.status_code == 200
    assert response.json()["mediaKind"] == "image"
    assert response.json()["items"][0]["awemeId"] == "100010"


def test_upload_rejects_unsupported_empty_and_oversize_files(api_client, readonly_key: str, monkeypatch) -> None:
    module = importlib.import_module("tts_erp_v2.api.v2.video_search")
    monkeypatch.setattr(module, "MAX_UPLOAD_BYTES", 8, raising=False)
    monkeypatch.setattr(module, "encode_media", lambda data, kind: (_ for _ in ()).throw(AssertionError("must not encode")), raising=False)
    headers = {"X-API-Key": readonly_key}
    unsupported = api_client.post(
        "/v2/video-search/upload",
        files={"file": ("query.txt", b"TEXT", "text/plain")}, headers=headers,
    )
    empty = api_client.post(
        "/v2/video-search/upload",
        files={"file": ("query.mp4", b"", "video/mp4")}, headers=headers,
    )
    oversize = api_client.post(
        "/v2/video-search/upload",
        files={"file": ("query.mp4", b"123456789", "video/mp4")}, headers=headers,
    )
    assert unsupported.status_code == 415
    assert empty.status_code == 422
    assert oversize.status_code == 413


def test_upload_collapses_identical_files(tmp_path, db_url: str, api_client, readonly_key: str, monkeypatch) -> None:
    dataset = "TEST_api_upload_duplicates"
    vectors = _vectors(5)
    destination, _ = make_snapshot(
        tmp_path, vectors, dataset_id=dataset,
        hash_by_row={0: "a" * 64, 1: "a" * 64},
    )
    importer = importlib.import_module("tts_erp_v2.video_search.importer")
    importer.import_snapshot(destination, db_url, confirm=True)
    module = importlib.import_module("tts_erp_v2.api.v2.video_search")
    monkeypatch.setattr(module, "encode_media", lambda data, kind: vectors[0], raising=False)
    response = api_client.post(
        f"/v2/video-search/upload?datasetId={dataset}",
        files={"file": ("query.mp4", b"TEST video", "video/mp4")},
        headers={"X-API-Key": readonly_key},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["totalWorks"] == 5
    assert payload["distinctFiles"] == 4
    assert len(payload["items"]) == 4
    assert payload["items"][0]["awemeId"] == "100000"


def test_upload_maps_encoder_failures(api_client, readonly_key: str, monkeypatch) -> None:
    module = importlib.import_module("tts_erp_v2.api.v2.video_search")
    headers = {"X-API-Key": readonly_key}
    errors = importlib.import_module("tts_erp_v2.video_search.encoder_client")
    monkeypatch.setattr(module, "encode_media", lambda data, kind: (_ for _ in ()).throw(errors.MediaEncodingError()), raising=False)
    invalid = api_client.post(
        "/v2/video-search/upload",
        files={"file": ("bad.mp4", b"BAD", "video/mp4")}, headers={"X-API-Key": readonly_key},
    )
    monkeypatch.setattr(module, "encode_media", lambda data, kind: (_ for _ in ()).throw(errors.EncoderUnavailableError()), raising=False)
    unavailable = api_client.post(
        "/v2/video-search/upload",
        files={"file": ("query.mp4", b"TEST", "video/mp4")}, headers={"X-API-Key": readonly_key},
    )
    assert invalid.status_code == 422
    assert invalid.json()["detail"] == "无法解码该图片或视频"
    assert unavailable.status_code == 503
    assert unavailable.json()["detail"] == "向量化服务暂时不可用，请稍后重试"
    for error, expected in [(errors.EncoderBusyError, 429), (errors.UploadTooLargeError, 413)]:
        monkeypatch.setattr(module, "encode_media", lambda data, kind, exc=error: (_ for _ in ()).throw(exc()), raising=False)
        response = api_client.post(
            "/v2/video-search/upload",
            files={"file": ("query.mp4", b"TEST", "video/mp4")}, headers=headers,
        )
        assert response.status_code == expected


def test_upload_expands_candidates_when_duplicates_dominate_the_first_batch(tmp_path, db_url: str, api_client, readonly_key: str, monkeypatch) -> None:
    dataset = "TEST_api_upload_expansion"
    vectors = _vectors(1100)
    destination, _ = make_snapshot(
        tmp_path, vectors, dataset_id=dataset,
        hash_by_row={index: "a" * 64 for index in range(1000)},
    )
    importer = importlib.import_module("tts_erp_v2.video_search.importer")
    importer.import_snapshot(destination, db_url, confirm=True)
    module = importlib.import_module("tts_erp_v2.api.v2.video_search")
    monkeypatch.setattr(module, "encode_media", lambda data, kind: vectors[0], raising=False)
    response = api_client.post(
        f"/v2/video-search/upload?datasetId={dataset}",
        files={"file": ("query.mp4", b"TEST video", "video/mp4")},
        headers={"X-API-Key": readonly_key},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["distinctFiles"] == 101
    assert len(payload["items"]) == 100
    assert payload["items"][0]["awemeId"] == "100000"
    assert len({item["awemeId"] for item in payload["items"]}) == 100


def test_drive_link_uses_the_backend_file_id(api_client, readwrite_key: str, monkeypatch) -> None:
    module = importlib.import_module("tts_erp_v2.api.v2.video_search")
    monkeypatch.setattr(module, "video_drive_reference", lambda *args, **kwargs: ("TEST_author", "TEST_file_id"), raising=False)

    class Client:
        def create_share_link(self, aweme_id, file_id):
            assert (aweme_id, file_id) == ("100000", "TEST_file_id")
            return {
                "awemeId": aweme_id,
                "driveUrl": "https://drive.google.com/file/d/TEST_file/view",
                "permissionCreated": True,
            }

    monkeypatch.setattr(module, "DriveClient", Client, raising=False)
    response = api_client.post(
        "/v2/video-search/drive-link",
        json={"awemeId": "100000"}, headers={"X-API-Key": readwrite_key},
    )
    assert response.status_code == 200
    assert response.json() == {
        "awemeId": "100000",
        "driveUrl": "https://drive.google.com/file/d/TEST_file/view",
        "permissionCreated": True,
    }


def test_thumbnail_proxy_returns_image_bytes(api_client, readonly_key: str, monkeypatch) -> None:
    module = importlib.import_module("tts_erp_v2.api.v2.video_search")
    monkeypatch.setattr(module, "video_drive_reference", lambda *args, **kwargs: ("TEST_author", "TEST_file_id"), raising=False)

    class Client:
        def thumbnail(self, file_id):
            assert file_id == "TEST_file_id"
            return b"\xff\xd8TEST", "image/jpeg"

    monkeypatch.setattr(module, "DriveClient", Client, raising=False)
    response = api_client.get(
        "/v2/video-search/thumbnail?awemeId=100000",
        headers={"X-API-Key": readonly_key},
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["cache-control"] == "private, max-age=300"
    assert response.content == b"\xff\xd8TEST"


def test_thumbnail_missing_returns_404(api_client, readonly_key: str, monkeypatch) -> None:
    module = importlib.import_module("tts_erp_v2.api.v2.video_search")
    monkeypatch.setattr(module, "video_drive_reference", lambda *args, **kwargs: ("TEST_author", "TEST_file_id"), raising=False)
    errors = importlib.import_module("tts_erp_v2.video_search.drive_client")

    class Client:
        def thumbnail(self, file_id):
            raise errors.DriveNotFoundError(file_id)

    monkeypatch.setattr(module, "DriveClient", Client, raising=False)
    response = api_client.get(
        "/v2/video-search/thumbnail?awemeId=100000",
        headers={"X-API-Key": readonly_key},
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "原片预览尚未生成"


@pytest.mark.parametrize(("error_name", "status"), [
    ("DriveAuthorizationError", 403),
    ("DriveConflictError", 409),
    ("DriveUnavailableError", 503),
])
def test_thumbnail_maps_drive_failures(api_client, readonly_key: str, monkeypatch, error_name, status) -> None:
    module = importlib.import_module("tts_erp_v2.api.v2.video_search")
    errors = importlib.import_module("tts_erp_v2.video_search.drive_client")
    monkeypatch.setattr(module, "video_drive_reference", lambda *args, **kwargs: ("TEST_author", "TEST_file_id"), raising=False)

    class Client:
        def thumbnail(self, file_id):
            raise getattr(errors, error_name)(file_id)

    monkeypatch.setattr(module, "DriveClient", Client, raising=False)
    response = api_client.get(
        "/v2/video-search/thumbnail?awemeId=100000",
        headers={"X-API-Key": readonly_key},
    )
    assert response.status_code == status


def test_video_search_routes_publish_response_schemas(api_client) -> None:
    response = api_client.get("/openapi.json")
    assert response.status_code == 200
    document = response.json()
    routes = {
        "/v2/video-search/seed": ("get", "SearchResponse"),
        "/v2/video-search/rank": ("post", "SearchResponse"),
        "/v2/video-search/upload": ("post", "UploadSearchResponse"),
        "/v2/video-search/drive-link": ("post", "DriveLinkResponse"),
    }
    for path, (method, model_name) in routes.items():
        schema = document["paths"][path][method]["responses"]["200"]["content"]["application/json"]["schema"]
        assert schema == {"$ref": f"#/components/schemas/{model_name}"}

    models = document["components"]["schemas"]
    assert set(models["SearchResponse"]["required"]) == {
        "datasetId", "author", "throughPk", "totalWorks", "distinctFiles", "candidateCount",
        "nearThreshold", "rankerVersion", "ranking", "confirmedCount", "driveIndexUrl", "items",
    }
    assert set(models["UploadSearchResponse"]["required"]) == {
        "datasetId", "mediaKind", "throughPk", "totalWorks", "distinctFiles", "candidateCount",
        "driveIndexUrl", "items",
    }
    assert models["UploadSearchResponse"]["properties"]["mediaKind"]["enum"] == ["video", "image"]
    assert set(models["DriveLinkResponse"]["required"]) == {"awemeId", "driveUrl", "permissionCreated"}


def test_async_handlers_offload_vector_and_database_work() -> None:
    import inspect

    module = importlib.import_module("tts_erp_v2.api.v2.video_search")
    assert module.run_in_threadpool is not None
    assert inspect.iscoroutinefunction(module.search_seed)
    assert inspect.iscoroutinefunction(module.rank_seed)
    assert inspect.iscoroutinefunction(getattr(module, "search_upload", None))
    assert inspect.iscoroutinefunction(getattr(module, "create_drive_link", None))
    assert inspect.iscoroutinefunction(getattr(module, "get_thumbnail", None))
