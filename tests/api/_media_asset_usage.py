"""媒体库测试：无对象存储时的元数据读取、资源候选排除、引用顺序、卡片游标、人像生命周期与批量解绑 — 由 test_media_api.py 无损拆分而来。"""


from __future__ import annotations

from sqlalchemy import text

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
    human_id = api_client_focused.post(
        "/v2/media/digital-humans", headers=headers, json={"name": "TEST_storage_down"}
    ).json()["digital_human_id"]
    assert (
        api_client_focused.post(
            f"/v2/media/digital-humans/{human_id}/assets",
            headers=headers,
            json={"assetId": asset_id},
        ).status_code
        == 200
    )

    def unavailable():
        raise MinioConfigError("TEST storage not configured")

    monkeypatch.setattr(_helpers, "get_store", unavailable)
    monkeypatch.setattr(_asset_routes, "get_store", unavailable)
    listing = api_client_focused.get("/v2/media/assets", headers=headers)
    assert listing.status_code == 200
    row = next(row for row in listing.json()["items"] if row["asset_id"] == asset_id)
    assert row["url"] is None and row["status"] == "ready"
    detail = api_client_focused.get(
        f"/v2/media/digital-humans/{human_id}", headers=headers
    )
    assert detail.status_code == 200
    assert detail.json()["assets"][0]["asset_id"] == asset_id
    assert detail.json()["assets"][0]["url"] is None
    changed = api_client_focused.patch(
        f"/v2/media/assets/{asset_id}",
        headers=headers,
        json={"filename": "TEST_renamed.png"},
    )
    assert (
        changed.status_code == 200 and changed.json()["filename"] == "TEST_renamed.png"
    )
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


def test_asset_candidates_exclude_only_the_selected_personas_links(
    api_client_focused, readwrite_key
):
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    linked_id = _upload_one(
        api_client_focused, readwrite_key, filename="TEST_candidate_linked.jpg"
    )
    other_id = _upload_one(
        api_client_focused, readwrite_key, filename="TEST_candidate_other.jpg"
    )
    for asset_id in (linked_id, other_id):
        assert (
            api_client_focused.post(
                f"/v2/media/assets/{asset_id}/confirm", headers=headers
            ).status_code
            == 200
        )
    human_ids = [
        api_client_focused.post(
            "/v2/media/digital-humans",
            headers=headers,
            json={"name": f"TEST_candidate_{index}"},
        ).json()["digital_human_id"]
        for index in (1, 2)
    ]
    for human_id, asset_id in zip(human_ids, (linked_id, other_id), strict=True):
        assert (
            api_client_focused.post(
                f"/v2/media/digital-humans/{human_id}/assets",
                headers=headers,
                json={"assetId": asset_id},
            ).status_code
            == 200
        )

    candidates = api_client_focused.get(
        "/v2/media/assets",
        headers=headers,
        params={
            "excludeDigitalHumanId": human_ids[0],
            "keyword": "TEST_candidate",
            "limit": 1,
        },
    )
    assert candidates.status_code == 200
    assert candidates.json()["total"] == 1
    assert [row["asset_id"] for row in candidates.json()["items"]] == [other_id]
    assert candidates.json()["items"][0]["usageCount"] == 1
    linked = api_client_focused.get(
        "/v2/media/assets", headers=headers, params={"digitalHumanId": human_ids[0]}
    )
    assert [row["asset_id"] for row in linked.json()["items"]] == [linked_id]


def test_deleted_asset_is_not_counted_as_a_persona_attachment(
    api_client_focused, readwrite_key, db_engine
):
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    asset_id = _upload_one(api_client_focused, readwrite_key)
    assert (
        api_client_focused.post(
            f"/v2/media/assets/{asset_id}/confirm", headers=headers
        ).status_code
        == 200
    )
    human_id = api_client_focused.post(
        "/v2/media/digital-humans",
        headers=headers,
        json={"name": "TEST_deleted_asset_count"},
    ).json()["digital_human_id"]
    path = f"/v2/media/digital-humans/{human_id}"
    assert (
        api_client_focused.post(
            f"{path}/assets", headers=headers, json={"assetId": asset_id}
        ).status_code
        == 200
    )
    # Preserve support for historical soft-deleted rows. The public DELETE
    # endpoint now prevents creating this state while a live reference exists.
    with db_engine.begin() as conn:
        conn.execute(
            text("UPDATE media.media_assets SET deleted_at = now() WHERE id = :id"),
            {"id": asset_id},
        )
    detail = api_client_focused.get(path, headers=headers).json()
    listing = api_client_focused.get("/v2/media/digital-humans", headers=headers).json()
    row = next(item for item in listing if item["digital_human_id"] == human_id)
    assert detail["assets"] == []
    assert (detail["asset_ids"], row["asset_ids"]) == ([], [])


def test_shared_asset_usage_tracks_archive_restore_and_removal(
    api_client_focused, readwrite_key
):
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    humans_url = "/v2/media/digital-humans"
    prefix = "TEST_shared_reference"
    asset_id = _upload_one(api_client_focused, readwrite_key, filename=f"{prefix}.jpg")
    asset_path = f"/v2/media/assets/{asset_id}"
    assert (
        api_client_focused.post(f"{asset_path}/confirm", headers=headers).status_code
        == 200
    )
    first_id, second_id = [
        api_client_focused.post(
            humans_url, headers=headers, json={"name": f"{prefix}_{suffix}"}
        ).json()["digital_human_id"]
        for suffix in ("a", "b")
    ]
    first_path, second_path = f"{humans_url}/{first_id}", f"{humans_url}/{second_id}"
    for human_path in (first_path, second_path):
        linked = api_client_focused.post(
            f"{human_path}/assets", headers=headers, json={"assetId": asset_id}
        )
        assert linked.status_code == 200

    def human_ids_by_status(status: str) -> list[int]:
        listing = api_client_focused.get(
            humans_url, headers=headers, params={"keyword": prefix, "status": status}
        )
        assert listing.status_code == 200
        return [human["digital_human_id"] for human in listing.json()]

    archived = api_client_focused.patch(
        second_path, headers=headers, json={"status": "archived"}
    )
    assert archived.json()["asset_ids"] == [asset_id]
    assert human_ids_by_status("active") == [first_id]
    assert human_ids_by_status("archived") == [second_id]
    asset_detail = api_client_focused.get(asset_path, headers=headers).json()
    assert asset_detail["usageCount"] == 2
    usage = asset_detail["used_by"]
    assert usage == [
        {"digital_human_id": second_id, "name": f"{prefix}_b", "status": "archived"},
        {"digital_human_id": first_id, "name": f"{prefix}_a", "status": "active"},
    ]
    listing = api_client_focused.get(
        "/v2/media/assets", headers=headers, params={"keyword": prefix}
    ).json()
    assert listing["items"][0]["usageCount"] == 2

    new_name = f"{prefix}_renamed.jpg"
    edited = api_client_focused.patch(
        asset_path, headers=headers, json={"filename": new_name}
    )
    assert edited.status_code == 200
    for human_path in (first_path, second_path):
        embedded = api_client_focused.get(human_path, headers=headers).json()["assets"]
        assert len(embedded) == 1
        assert embedded[0]["filename"] == new_name
        assert embedded[0]["usageCount"] == 2

    restored = api_client_focused.patch(
        second_path, headers=headers, json={"status": "active"}
    )
    assert restored.json()["asset_ids"] == [asset_id]
    assert human_ids_by_status("archived") == []
    assert human_ids_by_status("active") == [second_id, first_id]

    assert (
        api_client_focused.delete(
            f"{first_path}/assets/{asset_id}", headers=headers
        ).status_code
        == 204
    )
    first_detail = api_client_focused.get(first_path, headers=headers).json()
    assert first_detail["asset_ids"] == []
    assert first_detail["assets"] == []
    asset_detail = api_client_focused.get(asset_path, headers=headers).json()
    assert asset_detail["usageCount"] == 1
    usage = asset_detail["used_by"]
    assert usage == [
        {"digital_human_id": second_id, "name": f"{prefix}_b", "status": "active"}
    ]
    second_detail = api_client_focused.get(second_path, headers=headers).json()
    assert second_detail["asset_ids"] == [asset_id]
    assert second_detail["assets"][0]["usageCount"] == 1

    assert api_client_focused.delete(second_path, headers=headers).status_code == 204
    retained = api_client_focused.get(asset_path, headers=headers)
    assert retained.status_code == 200
    assert retained.json()["used_by"] == []
    assert retained.json()["usageCount"] == 0


def test_reference_order_appends_new_links_and_preserves_replayed_positions(
    api_client_focused, readwrite_key
):
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    assets = [
        _upload_one(
            api_client_focused,
            readwrite_key,
            filename=f"TEST_reference_order_{name}.jpg",
        )
        for name in ("first", "second")
    ]
    for asset_id in assets:
        confirmed = api_client_focused.post(
            f"/v2/media/assets/{asset_id}/confirm", headers=headers
        )
        assert confirmed.status_code == 200
    created = api_client_focused.post(
        "/v2/media/digital-humans",
        headers=headers,
        json={"name": "TEST_reference_order_persona"},
    )
    assert created.status_code == 201
    path = f"/v2/media/digital-humans/{created.json()['digital_human_id']}"
    for index, asset_id in enumerate(assets):
        linked = api_client_focused.post(
            f"{path}/assets", headers=headers, json={"assetId": asset_id}
        )
        assert linked.status_code == 200
        assert linked.json()["asset_ids"] == assets[: index + 1]
    replayed = api_client_focused.post(
        f"{path}/assets", headers=headers, json={"assetId": assets[0]}
    )
    assert replayed.status_code == 200
    assert replayed.json()["asset_ids"] == assets
    detail = api_client_focused.get(path, headers=headers).json()
    assert [asset["asset_id"] for asset in detail["assets"]] == assets
    detached = api_client_focused.delete(f"{path}/assets/{assets[0]}", headers=headers)
    assert detached.status_code == 204
    reattached = api_client_focused.post(
        f"{path}/assets", headers=headers, json={"assetId": assets[0]}
    )
    assert reattached.status_code == 200
    assert reattached.json()["asset_ids"] == [assets[1], assets[0]]


def test_card_cursors_follow_edit_order_and_preserve_legacy_list(
    api_client_focused, readwrite_key
):
    client = api_client_focused
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    assets = [
        _upload_one(client, readwrite_key, filename=f"TEST_cursor_{index}.jpg")
        for index in range(3)
    ]
    humans = [
        client.post(
            "/v2/media/digital-humans",
            headers=headers,
            json={"name": f"TEST_cursor_{index}"},
        ).json()["digital_human_id"]
        for index in range(3)
    ]
    for path, ids, field, edit in (
        ("assets", assets, "asset_id", {"description": "recent"}),
        ("digital-humans", humans, "digital_human_id", {"description": "recent"}),
    ):
        url = "/v2/media/" + path
        assert (
            client.patch(f"{url}/{ids[0]}", headers=headers, json=edit).status_code
            == 200
        )
        params = {"keyword": "TEST_cursor_", "limit": 1, "cursor": ""}
        result = []
        for _ in ids:
            response = client.get(url, headers=headers, params=params)
            assert response.status_code == 200, response.text
            page = response.json()
            result.extend(row[field] for row in page["items"])
            params["cursor"] = page["nextCursor"]
        assert result == [ids[0], ids[2], ids[1]]
        assert params["cursor"] is None
        assert (
            client.get(url, headers=headers, params={"cursor": "invalid"}).status_code
            == 400
        )
    assert isinstance(
        client.get("/v2/media/digital-humans", headers=headers).json(), list
    )


def test_portrait_lifecycle_is_separate_from_library_and_links(
    api_client_focused, readwrite_key
):
    client = api_client_focused
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    path = "/v2/media/digital-humans"
    first, replacement = [
        _upload_one(
            client,
            readwrite_key,
            filename=f"TEST_portrait_{index}.jpg",
            isPortrait=True,
        )
        for index in range(2)
    ]
    body = {"name": "TEST_portrait", "portraitAssetId": first}
    assert (
        client.post(path, headers=headers, json=body).json()["detail"]
        == "PORTRAIT_NOT_READY"
    )
    for asset_id in (first, replacement):
        assert (
            client.post(
                f"/v2/media/assets/{asset_id}/confirm", headers=headers
            ).status_code
            == 200
        )
    created = client.post(path, headers=headers, json=body)
    assert created.status_code == 201, created.text
    assert created.json()["portraitUrl"]
    assert created.json()["asset_ids"] == []
    human_path = f"{path}/{created.json()['digital_human_id']}"
    assert (
        client.get(
            "/v2/media/assets", headers=headers, params={"keyword": "TEST_portrait_"}
        ).json()["items"]
        == []
    )
    assert (
        client.post(
            f"{human_path}/assets", headers=headers, json={"assetId": first}
        ).status_code
        == 404
    )
    assert (
        client.delete(f"/v2/media/assets/{first}", headers=headers).status_code == 409
    )
    changed = client.patch(
        human_path, headers=headers, json={"portraitAssetId": replacement}
    )
    assert changed.status_code == 200, changed.text
    assert (
        client.get(human_path, headers=headers).json()["portraitUrl"]
        == changed.json()["portraitUrl"]
    )
    assert (
        client.delete(f"/v2/media/assets/{first}", headers=headers).status_code == 204
    )


def test_batch_unlink_preserves_shared_assets_and_is_idempotent(
    api_client_focused, readwrite_key, readonly_key
):
    client = api_client_focused
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    assets = [
        _upload_one(client, readwrite_key, filename=f"TEST_unlink_{index}.jpg")
        for index in range(2)
    ]
    for asset_id in assets:
        assert (
            client.post(
                f"/v2/media/assets/{asset_id}/confirm", headers=headers
            ).status_code
            == 200
        )
    paths = []
    for name in ("TEST_unlink_a", "TEST_unlink_b"):
        created = client.post(
            "/v2/media/digital-humans", headers=headers, json={"name": name}
        ).json()
        path = f"/v2/media/digital-humans/{created['digital_human_id']}"
        paths.append(path)
        for asset_id in assets:
            assert (
                client.post(
                    f"{path}/assets", headers=headers, json={"assetId": asset_id}
                ).status_code
                == 200
            )
    endpoint = paths[0] + "/assets/batch-remove"
    body = {"assetIds": assets}
    denied = client.post(
        endpoint, headers={"Authorization": f"Bearer {readonly_key}"}, json=body
    )
    assert denied.status_code == 403
    for _ in range(2):
        assert client.post(endpoint, headers=headers, json=body).status_code == 204
    assert client.get(paths[0], headers=headers).json()["asset_ids"] == []
    assert client.get(paths[1], headers=headers).json()["asset_ids"] == assets
    for asset_id in assets:
        assert (
            client.get(f"/v2/media/assets/{asset_id}", headers=headers).status_code
            == 200
        )
