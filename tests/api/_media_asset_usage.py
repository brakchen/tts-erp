"""Media metadata fallback and cursor integration tests."""

from __future__ import annotations

from tests.api._media_harness import _upload_one


def test_metadata_is_available_without_configured_object_storage(
    api_client_focused, readwrite_key, monkeypatch
):
    from tts_erp_v2.api.v2.media import _asset_routes, _helpers
    from tts_erp_v2.storage.minio_client import MinioConfigError

    headers = {"Authorization": f"Bearer {readwrite_key}"}
    asset_id = _upload_one(api_client_focused, readwrite_key)
    confirmed = api_client_focused.post(
        f"/v2/media/assets/{asset_id}/confirm", headers=headers
    )
    assert confirmed.status_code == 200

    def unavailable():
        raise MinioConfigError("TEST storage not configured")

    monkeypatch.setattr(_helpers, "get_store", unavailable)
    monkeypatch.setattr(_asset_routes, "get_store", unavailable)
    listing = api_client_focused.get("/v2/media/assets", headers=headers)
    assert listing.status_code == 200
    row = next(row for row in listing.json()["items"] if row["asset_id"] == asset_id)
    assert row["url"] is None and row["status"] == "ready"
    detail = api_client_focused.get(f"/v2/media/assets/{asset_id}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["asset_id"] == asset_id
    assert detail.json()["url"] is None
    changed = api_client_focused.patch(
        f"/v2/media/assets/{asset_id}",
        headers=headers,
        json={"filename": "TEST_renamed.png"},
    )
    assert changed.status_code == 200 and changed.json()["filename"] == "TEST_renamed.png"
    upload = api_client_focused.post(
        "/v2/media/assets/upload-url",
        headers=headers,
        json={
            "filename": "TEST_unavailable.jpg",
            "contentType": "image/jpeg",
            "sizeBytes": 1024,
        },
    )
    assert upload.status_code == 503


def test_card_cursors_follow_created_order_not_edit_order(
    api_client_focused, readwrite_key
):
    """Cursors page the requested sort; editing metadata no longer reorders them."""
    client = api_client_focused
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    assets = [
        _upload_one(client, readwrite_key, filename=f"TEST_cursor_{index}.jpg")
        for index in range(3)
    ]
    edited = client.patch(
        f"/v2/media/assets/{assets[0]}", headers=headers, json={"description": "recent"}
    )
    assert edited.status_code == 200
    params = {"keyword": "TEST_cursor_", "limit": 1, "cursor": ""}
    result = []
    for _ in assets:
        response = client.get("/v2/media/assets", headers=headers, params=params)
        assert response.status_code == 200, response.text
        page = response.json()
        result.extend(row["asset_id"] for row in page["items"])
        params["cursor"] = page["nextCursor"]
    assert result == [assets[2], assets[1], assets[0]]
    assert params["cursor"] is None
    assert client.get(
        "/v2/media/assets", headers=headers, params={"cursor": "invalid"}
    ).status_code == 400


def test_media_router_exposes_only_assets_and_packs(api_client_focused):
    from tts_erp_v2.app import _walk_v2_routes

    paths = {
        item["path"]
        for item in _walk_v2_routes(api_client_focused.app.routes)
        if item["path"].startswith("/v2/media")
    }
    assert paths
    assert all(
        path in {"/v2/media/assets", "/v2/media/packs"}
        or path.startswith(("/v2/media/assets/", "/v2/media/packs/"))
        for path in paths
    )
