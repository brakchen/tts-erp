"""媒体库测试：资源列表、关键词 / 标签候选、元数据更新与软删除锁定 — 由 test_media_api.py 无损拆分而来。"""


from __future__ import annotations

import base64
import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from tests.api._media_harness import _upload_one, wait_for_covers

# ---------------------------------------------------------------------------
# GET /v2/media/assets
# ---------------------------------------------------------------------------


def test_asset_keyword_matches_literal_substrings(api_client_focused, readwrite_key):
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    exact = _upload_one(
        api_client_focused,
        readwrite_key,
        filename="TEST_100%.jpg",
        tags=[r"TEST rack\path / blue"],
    )
    decoy = _upload_one(
        api_client_focused,
        readwrite_key,
        filename="TEST_100X.jpg",
        tags=["TEST rackpath X blue"],
    )
    for asset_id, description in [(exact, "TEST preset_blue"), (decoy, "TEST presetXblue")]:
        saved = api_client_focused.patch(
            f"/v2/media/assets/{asset_id}",
            headers=headers,
            json={"description": description},
        )
        assert saved.status_code == 200

    for keyword in ("100%", "PRESET_BLUE", r"rack\path", "/ blue"):
        result = api_client_focused.get(
            "/v2/media/assets",
            headers=headers,
            params={"keyword": keyword, "cursor": ""},
        )
        assert result.status_code == 200
        assert result.json()["total"] == 1
        assert [item["asset_id"] for item in result.json()["items"]] == [exact], keyword


def test_list_assets_requires_readonly(api_client_focused, readwrite_key):
    # readwrite satisfies readonly, so a readwrite key must still succeed.
    r = api_client_focused.get(
        "/v2/media/assets",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["items"] == []
    assert body["total"] == 0


def test_list_assets_returns_seeded_asset(api_client_focused, readwrite_key):
    asset_id = _upload_one(api_client_focused, readwrite_key)
    api_client_focused.post(
        f"/v2/media/assets/{asset_id}/confirm",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    r = api_client_focused.get(
        "/v2/media/assets",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] >= 1
    assert any(item["asset_id"] == asset_id for item in body["items"])


def test_list_assets_rejects_unknown_kind(api_client_focused, readwrite_key):
    r = api_client_focused.get(
        "/v2/media/assets",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        params={"kind": "audio"},
    )
    assert r.status_code == 400, r.text


def test_tag_candidates_are_readonly_deduplicated_and_ready_only(
    api_client_focused, readwrite_key, readonly_key, fake_store, db_engine
):
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    long_tag = "TEST_" + "long_label_" * 15
    ready_ids = [
        _upload_one(
            api_client_focused,
            readwrite_key,
            filename=f"TEST_tag_candidate_{index}.jpg",
            tags=tags,
        )
        for index, tags in enumerate(
            ([" TEST_shared ", "TEST_shared", "TEST_multi\t line", ""], [long_tag])
        )
    ]
    for asset_id in ready_ids:
        assert (
            api_client_focused.post(
                f"/v2/media/assets/{asset_id}/confirm", headers=headers
            ).status_code
            == 200
        )
    # Historical tags are normalized for reading/filtering without a migration.
    with db_engine.begin() as conn:
        conn.execute(
            text("UPDATE media.media_assets SET tags = :tags WHERE id = :id"),
            {
                "tags": [long_tag, "  TEST_legacy\t tag ", "TEST_shared", " "],
                "id": ready_ids[1],
            },
        )
    _upload_one(api_client_focused, readwrite_key, tags=["TEST_pending_only"])
    failed_id = _upload_one(
        api_client_focused, readwrite_key, tags=["TEST_failed_only"]
    )
    fake_store.stat.return_value = {"size": 999}
    assert (
        api_client_focused.post(
            f"/v2/media/assets/{failed_id}/confirm", headers=headers
        ).status_code
        == 409
    )
    fake_store.stat.return_value = {"size": 1024}
    deleted_id = _upload_one(
        api_client_focused, readwrite_key, tags=["TEST_deleted_only"]
    )
    assert (
        api_client_focused.post(
            f"/v2/media/assets/{deleted_id}/confirm", headers=headers
        ).status_code
        == 200
    )
    assert (
        api_client_focused.delete(
            f"/v2/media/assets/{deleted_id}", headers=headers
        ).status_code
        == 204
    )

    def saved_rows():
        with db_engine.connect() as conn:
            return conn.execute(
                text(
                    "SELECT id, tags, status, deleted_at FROM media.media_assets ORDER BY id"
                )
            ).all()

    before = saved_rows()
    fake_store.reset_mock()
    readonly_headers = {"Authorization": f"Bearer {readonly_key}"}
    for _ in range(2):
        candidates = api_client_focused.get(
            "/v2/media/assets/tags", headers=readonly_headers
        )
        assert candidates.status_code == 200, candidates.text
        assert candidates.json() == sorted(
            [long_tag, "TEST_shared", "TEST_multi line", "TEST_legacy tag"]
        )
    assert saved_rows() == before
    assert fake_store.mock_calls == []

    exact = api_client_focused.get(
        "/v2/media/assets", headers=readonly_headers, params={"tag": long_tag}
    )
    assert exact.status_code == 200, exact.text
    assert exact.json()["total"] == 1
    assert [row["asset_id"] for row in exact.json()["items"]] == [ready_ids[1]]
    legacy = api_client_focused.get(
        "/v2/media/assets", headers=readonly_headers, params={"tag": "TEST_legacy tag"}
    )
    assert legacy.json()["total"] == 1
    assert legacy.json()["items"][0]["tags"] == [
        long_tag,
        "TEST_legacy tag",
        "TEST_shared",
    ]
    keyword = api_client_focused.get(
        "/v2/media/assets", headers=readonly_headers, params={"keyword": "legacy"}
    )
    assert keyword.status_code == 200, keyword.text
    assert keyword.json()["total"] == 1
    assert [row["asset_id"] for row in keyword.json()["items"]] == [ready_ids[1]]


def test_legacy_unicode_tag_whitespace_has_matching_candidates_and_filters(
    api_client_focused, readwrite_key, readonly_key, db_engine
):
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    asset_id = _upload_one(
        api_client_focused, readwrite_key, filename="TEST_unicode_whitespace.jpg"
    )
    asset_path = f"/v2/media/assets/{asset_id}"
    assert (
        api_client_focused.post(f"{asset_path}/confirm", headers=headers).status_code
        == 200
    )
    raw_tags = [
        "\x1c TEST_legacy\x1ccontrol \x1c",
        "\u00a0TEST_legacy\u00a0nbsp\u00a0",
        "\tTEST_legacy\t tab\t",
        "\u00a0TEST_legacy\x1ccontrol\t",
        "\x1c\u00a0\t",
    ]
    # Bypass write normalization to exercise labels stored by older versions.
    with db_engine.begin() as conn:
        conn.execute(
            text("UPDATE media.media_assets SET tags = :tags WHERE id = :id"),
            {"tags": raw_tags, "id": asset_id},
        )

    expected = ["TEST_legacy control", "TEST_legacy nbsp", "TEST_legacy tab"]
    readonly_headers = {"Authorization": f"Bearer {readonly_key}"}
    candidates = api_client_focused.get(
        "/v2/media/assets/tags", headers=readonly_headers
    )
    assert candidates.status_code == 200, candidates.text
    assert candidates.json() == expected
    assert (
        api_client_focused.get(asset_path, headers=readonly_headers).json()["tags"]
        == expected
    )
    for normalized, raw in zip(expected, raw_tags[:3], strict=True):
        for name, value in (("tag", normalized), ("tag", raw), ("keyword", normalized)):
            filtered = api_client_focused.get(
                "/v2/media/assets", headers=readonly_headers, params={name: value}
            )
            assert filtered.status_code == 200, filtered.text
            assert filtered.json()["total"] == 1, (name, value, filtered.json())
            assert [row["asset_id"] for row in filtered.json()["items"]] == [asset_id]
    with db_engine.connect() as conn:
        assert (
            conn.scalar(
                text("SELECT tags FROM media.media_assets WHERE id = :id"),
                {"id": asset_id},
            )
            == raw_tags
        )


# ---------------------------------------------------------------------------
# PATCH / DELETE /v2/media/assets/{id}
# ---------------------------------------------------------------------------


def test_update_asset_metadata(api_client_focused, readwrite_key):
    asset_id = _upload_one(api_client_focused, readwrite_key)
    r = api_client_focused.patch(
        f"/v2/media/assets/{asset_id}",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={
            "filename": "TEST_renamed.jpg",
            "description": "TEST 说明",
            "tags": [" a ", "b\t c", "a", "", "  "],
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["filename"] == "TEST_renamed.jpg"
    assert body["description"] == "TEST 说明"
    assert body["tags"] == ["a", "b c"]


def test_update_unknown_asset_is_404(api_client_focused, readwrite_key):
    r = api_client_focused.patch(
        "/v2/media/assets/99999999",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={"filename": "TEST_x.jpg"},
    )
    assert r.status_code == 404, r.text


@pytest.mark.usefixtures("production_delete_policy")
def test_delete_asset_is_soft_and_removes_object(
    api_client_focused, readwrite_key, readonly_key, fake_store
):
    asset_id = _upload_one(api_client_focused, readwrite_key)
    denied = api_client_focused.delete(
        f"/v2/media/assets/{asset_id}",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert denied.status_code == 403, denied.text
    fake_store.remove.assert_not_called()

    r = api_client_focused.delete(
        f"/v2/media/assets/{asset_id}",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert r.status_code == 204, r.text
    assert fake_store.remove.called

    listed = api_client_focused.get(
        "/v2/media/assets",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert all(item["asset_id"] != asset_id for item in listed.json()["items"])
    assert (
        api_client_focused.delete(
            f"/v2/media/assets/{asset_id}",
            headers={"Authorization": f"Bearer {readwrite_key}"},
        ).status_code
        == 204
    )
    assert fake_store.remove.call_count == 1


@pytest.mark.usefixtures("production_delete_policy")
def test_referenced_asset_cannot_be_deleted_until_the_last_reference_is_removed(
    api_client_focused, readwrite_key, fake_store, db_engine
):
    from uuid import uuid4

    headers = {"Authorization": f"Bearer {readwrite_key}"}
    asset_id = _upload_one(
        api_client_focused, readwrite_key, filename="TEST_reference.webm", contentType="video/webm"
    )
    asset_path = f"/v2/media/assets/{asset_id}"
    confirmed = api_client_focused.post(f"{asset_path}/confirm", headers=headers)
    object_key = confirmed.json()["object_key"]
    stored_bytes = {object_key: b"TEST_original_object_bytes"}
    fake_store.remove.side_effect = stored_bytes.pop
    created = api_client_focused.post(
        "/v2/media/packs",
        headers=headers,
        json={"name": "TEST_delete_reference", "creationToken": str(uuid4()), "assetIds": [asset_id]},
    )
    assert created.status_code == 201, created.text
    pack_id = created.json()["packId"]

    rejected = api_client_focused.delete(asset_path, headers=headers)
    assert rejected.status_code == 409, rejected.text
    assert rejected.json()["detail"] == "ASSET_IN_USE"
    assert fake_store.remove.call_count == 0
    assert stored_bytes == {object_key: b"TEST_original_object_bytes"}
    with db_engine.connect() as conn:
        assert conn.scalar(
            text("SELECT deleted_at FROM media.media_assets WHERE id = :id"),
            {"id": asset_id},
        ) is None
    detail = api_client_focused.get(asset_path, headers=headers).json()
    assert detail["usedByPacks"] == [
        {"packId": pack_id, "name": "TEST_delete_reference", "position": 1}
    ]

    removed = api_client_focused.delete(
        f"/v2/media/packs/{pack_id}/videos/{asset_id}", headers=headers
    )
    assert removed.status_code == 204
    assert api_client_focused.get(asset_path, headers=headers).json()["usedByPacks"] == []
    assert api_client_focused.delete(asset_path, headers=headers).status_code == 204
    assert stored_bytes == {}
    assert fake_store.remove.call_count == 1


# ---------------------------------------------------------------------------
# GET /v2/media/assets — sort order and keyset cursors
# ---------------------------------------------------------------------------

_SORT_FILENAMES = ("TEST_sort_b.jpg", "TEST_sort_a.jpg", "TEST_sort_c.jpg")
_SORT_CREATED = {
    "TEST_sort_b.jpg": datetime(2026, 1, 1, tzinfo=UTC),
    "TEST_sort_a.jpg": datetime(2026, 1, 2, tzinfo=UTC),
    "TEST_sort_c.jpg": datetime(2026, 1, 3, tzinfo=UTC),
}


def _seed_sortable_assets(client, key: str, db_engine) -> dict[str, int]:
    """Create three assets whose creation order differs from their filenames."""
    ids = {
        name: _upload_one(client, key, filename=name) for name in _SORT_FILENAMES
    }
    with db_engine.begin() as conn:
        for name, stamp in _SORT_CREATED.items():
            conn.execute(
                text("UPDATE media.media_assets SET created_at = :stamp WHERE id = :id"),
                {"stamp": stamp, "id": ids[name]},
            )
    return ids


def _cursor_payload(payload: object) -> str:
    encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
    return encoded.rstrip("=")


def test_asset_list_sorts_by_created_and_filename(
    api_client_focused, readwrite_key, db_engine
):
    client = api_client_focused
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    ids = _seed_sortable_assets(client, readwrite_key, db_engine)
    created_desc = [ids["TEST_sort_c.jpg"], ids["TEST_sort_a.jpg"], ids["TEST_sort_b.jpg"]]
    created_asc = [ids["TEST_sort_b.jpg"], ids["TEST_sort_a.jpg"], ids["TEST_sort_c.jpg"]]
    filename_asc = [ids["TEST_sort_a.jpg"], ids["TEST_sort_b.jpg"], ids["TEST_sort_c.jpg"]]
    filename_desc = [ids["TEST_sort_c.jpg"], ids["TEST_sort_b.jpg"], ids["TEST_sort_a.jpg"]]

    def listed(**params):
        response = client.get(
            "/v2/media/assets",
            headers=headers,
            params={"keyword": "TEST_sort_", **params},
        )
        assert response.status_code == 200, response.text
        return [row["asset_id"] for row in response.json()["items"]]

    assert listed() == created_desc
    assert listed(sort="created_desc") == created_desc
    assert listed(sort="created_asc") == created_asc
    assert listed(sort="filename_asc") == filename_asc
    assert listed(sort="filename_desc") == filename_desc

    rejected = client.get(
        "/v2/media/assets", headers=headers, params={"sort": "updated_desc"}
    )
    assert rejected.status_code == 400, rejected.text
    assert rejected.json()["detail"] == "INVALID_SORT"


@pytest.mark.parametrize(
    ("sort", "expected_names"),
    [
        ("created_desc", ["TEST_sort_c.jpg", "TEST_sort_a.jpg", "TEST_sort_b.jpg"]),
        ("created_asc", ["TEST_sort_b.jpg", "TEST_sort_a.jpg", "TEST_sort_c.jpg"]),
        ("filename_asc", ["TEST_sort_a.jpg", "TEST_sort_b.jpg", "TEST_sort_c.jpg"]),
        ("filename_desc", ["TEST_sort_c.jpg", "TEST_sort_b.jpg", "TEST_sort_a.jpg"]),
    ],
)
def test_asset_cursor_paging_follows_the_requested_sort(
    api_client_focused, readwrite_key, db_engine, sort, expected_names
):
    client = api_client_focused
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    ids = _seed_sortable_assets(client, readwrite_key, db_engine)
    expected = [ids[name] for name in expected_names]

    # An empty cursor starts the keyset path, which is what hands back nextCursor.
    params = {"keyword": "TEST_sort_", "sort": sort, "limit": 1, "cursor": ""}
    paged: list[int] = []
    for _ in expected:
        response = client.get("/v2/media/assets", headers=headers, params=params)
        assert response.status_code == 200, response.text
        page = response.json()
        assert page["total"] == len(expected)
        paged.extend(row["asset_id"] for row in page["items"])
        params["cursor"] = page["nextCursor"]
    assert paged == expected
    assert params["cursor"] is None

    offset_order = []
    for index in range(len(expected)):
        response = client.get(
            "/v2/media/assets",
            headers=headers,
            params={"keyword": "TEST_sort_", "sort": sort, "limit": 1, "offset": index},
        )
        assert response.status_code == 200, response.text
        offset_order.append(response.json()["items"][0]["asset_id"])
    assert offset_order == expected


def test_asset_cursor_rejects_sort_mismatch_and_legacy_payloads(
    api_client_focused, readwrite_key, db_engine
):
    client = api_client_focused
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    _seed_sortable_assets(client, readwrite_key, db_engine)
    first = client.get(
        "/v2/media/assets",
        headers=headers,
        params={"keyword": "TEST_sort_", "sort": "filename_asc", "limit": 1, "cursor": ""},
    )
    cursor = first.json()["nextCursor"]
    assert cursor

    def rejected(params):
        response = client.get("/v2/media/assets", headers=headers, params=params)
        assert response.status_code == 400, response.text
        return response.json()["detail"]

    assert rejected({"sort": "created_desc", "cursor": cursor}) == "INVALID_CURSOR"
    assert rejected({"sort": "created_asc", "cursor": cursor}) == "INVALID_CURSOR"
    assert rejected({"sort": "filename_desc", "cursor": cursor}) == "INVALID_CURSOR"
    # Cursor produced before the payload carried a sort discriminator.
    legacy = _cursor_payload({"updatedAt": datetime.now(UTC).isoformat(), "id": 1})
    assert rejected({"cursor": legacy}) == "INVALID_CURSOR"
    # Key types must match the requested sort.
    assert (
        rejected(
            {
                "sort": "created_desc",
                "cursor": _cursor_payload(
                    {"sort": "created_desc", "key": "TEST_sort_a.jpg", "id": 1}
                ),
            }
        )
        == "INVALID_CURSOR"
    )
    assert (
        rejected(
            {
                "sort": "filename_asc",
                "cursor": _cursor_payload({"sort": "filename_asc", "key": 5, "id": 1}),
            }
        )
        == "INVALID_CURSOR"
    )
    assert (
        rejected(
            {
                "sort": "created_desc",
                "cursor": _cursor_payload(
                    {"sort": "created_desc", "key": _SORT_CREATED["TEST_sort_a.jpg"].isoformat(), "id": 0}
                ),
            }
        )
        == "INVALID_CURSOR"
    )
    assert rejected({"sort": "filename_asc", "cursor": cursor, "offset": 1}) == "OFFSET_WITH_CURSOR"


def test_asset_list_used_by_packs_matches_detail(
    api_client_focused, readwrite_key, fake_cover_generator
):
    from uuid import uuid4

    client = api_client_focused
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    asset_id = _upload_one(
        client,
        readwrite_key,
        filename="TEST_list_pack.mp4",
        contentType="video/mp4",
    )
    assert (
        client.post(f"/v2/media/assets/{asset_id}/confirm", headers=headers).status_code
        == 200
    )
    created = client.post(
        "/v2/media/packs",
        headers=headers,
        json={
            "name": "TEST_list_pack_reference",
            "creationToken": str(uuid4()),
            "assetIds": [asset_id],
        },
    )
    assert created.status_code == 201, created.text
    expected = [
        {"packId": created.json()["packId"], "name": "TEST_list_pack_reference", "position": 1}
    ]

    detail = client.get(f"/v2/media/assets/{asset_id}", headers=headers).json()
    assert detail["usedByPacks"] == expected
    listing = client.get(
        "/v2/media/assets", headers=headers, params={"keyword": "TEST_list_pack.mp4"}
    )
    assert listing.status_code == 200, listing.text
    row = next(item for item in listing.json()["items"] if item["asset_id"] == asset_id)
    assert row["usedByPacks"] == expected
    wait_for_covers()


def test_delete_asset_removes_generated_cover_object(
    api_client_focused, readwrite_key, fake_store, fake_cover_generator
):
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    fake_store.get_bytes.return_value = b"TEST video payload"
    asset_id = _upload_one(
        api_client_focused,
        readwrite_key,
        filename="TEST_cover_delete.mp4",
        contentType="video/mp4",
    )
    confirmed = api_client_focused.post(
        f"/v2/media/assets/{asset_id}/confirm", headers=headers
    )
    assert confirmed.status_code == 200, confirmed.text
    wait_for_covers()
    object_key = confirmed.json()["object_key"]
    cover_object_key = f"{object_key}.cover.jpg"
    detail = api_client_focused.get(
        f"/v2/media/assets/{asset_id}", headers=headers
    ).json()
    assert detail["cover_url"]

    fake_store.remove.reset_mock()
    deleted = api_client_focused.delete(
        f"/v2/media/assets/{asset_id}", headers=headers
    )
    assert deleted.status_code == 204, deleted.text
    removed = [call.args[0] for call in fake_store.remove.call_args_list]
    assert cover_object_key in removed
    assert object_key in removed

