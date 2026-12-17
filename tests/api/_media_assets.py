"""媒体库测试：资源列表、关键词 / 标签候选、元数据更新与软删除锁定 — 由 test_media_api.py 无损拆分而来。"""


from __future__ import annotations

from unittest.mock import patch

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from tests.api._media_harness import _upload_one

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
    assert body["usageCount"] is None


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
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    asset_id = _upload_one(api_client_focused, readwrite_key)
    asset_path = f"/v2/media/assets/{asset_id}"
    confirmed = api_client_focused.post(f"{asset_path}/confirm", headers=headers)
    object_key = confirmed.json()["object_key"]
    stored_bytes = {object_key: b"TEST_original_object_bytes"}
    fake_store.remove.side_effect = stored_bytes.pop
    human_ids = [
        api_client_focused.post(
            "/v2/media/digital-humans",
            headers=headers,
            json={"name": f"TEST_delete_reference_{index}"},
        ).json()["digital_human_id"]
        for index in (1, 2)
    ]
    human_paths = [f"/v2/media/digital-humans/{human_id}" for human_id in human_ids]
    for path in human_paths:
        assert (
            api_client_focused.post(
                f"{path}/assets", headers=headers, json={"assetId": asset_id}
            ).status_code
            == 200
        )
    assert (
        api_client_focused.patch(
            human_paths[1], headers=headers, json={"status": "archived"}
        ).status_code
        == 200
    )

    for remaining in (2, 1):
        rejected = api_client_focused.delete(asset_path, headers=headers)
        assert rejected.status_code == 409, rejected.text
        assert rejected.json()["detail"] == "ASSET_IN_USE"
        assert fake_store.remove.call_count == 0
        assert stored_bytes == {object_key: b"TEST_original_object_bytes"}
        with db_engine.connect() as conn:
            assert (
                conn.scalar(
                    text("SELECT deleted_at FROM media.media_assets WHERE id = :id"),
                    {"id": asset_id},
                )
                is None
            )
        detail = api_client_focused.get(asset_path, headers=headers).json()
        assert detail["usageCount"] == remaining
        assert len(detail["used_by"]) == remaining
        assert api_client_focused.get(human_paths[1], headers=headers).json()[
            "asset_ids"
        ] == [asset_id]
        assert (
            api_client_focused.delete(
                f"{human_paths[2 - remaining]}/assets/{asset_id}", headers=headers
            ).status_code
            == 204
        )

    assert api_client_focused.get(asset_path, headers=headers).json()["usageCount"] == 0
    assert api_client_focused.delete(asset_path, headers=headers).status_code == 204
    assert stored_bytes == {}
    assert fake_store.remove.call_count == 1


def test_asset_link_and_delete_lock_each_other_in_both_directions(
    api_client_focused, readwrite_key, db_engine
):
    """Real repository operations must contend on the same asset row."""
    from tts_erp_v2.media import repository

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
        json={"name": "TEST_link_delete_locks"},
    ).json()["digital_human_id"]

    # Holding commit leaves the actual operation's lock open. A bounded DB
    # timeout proves contention, without timing-dependent thread sleeps.
    for holder_operation, waiting_operation, expected_after_commit in (
        (
            lambda session: repository.link_asset_to_digital_human(
                session, human_id, asset_id
            ),
            lambda session: repository.soft_delete_asset(session, asset_id),
            repository.DeleteAssetError.ASSET_IN_USE,
        ),
        (
            lambda session: repository.soft_delete_asset(session, asset_id),
            lambda session: repository.link_asset_to_digital_human(
                session, human_id, asset_id
            ),
            repository.LinkAssetError.ASSET_NOT_FOUND,
        ),
    ):
        with Session(db_engine) as holder, Session(db_engine) as waiter:
            with patch.object(holder, "commit"):
                result = holder_operation(holder)
            assert result is not None
            assert not isinstance(
                result, (repository.LinkAssetError, repository.DeleteAssetError)
            )
            waiter.execute(text("SET LOCAL lock_timeout = '250ms'"))
            with pytest.raises(OperationalError) as blocked:
                waiting_operation(waiter)
            assert getattr(blocked.value.orig, "sqlstate", None) == "55P03"
            waiter.rollback()
            holder.commit()

        # A fresh transaction after the winning commit must observe its result,
        # rather than deleting a newly referenced asset or linking a deleted one.
        with Session(db_engine) as resumed:
            assert waiting_operation(resumed) is expected_after_commit
        with db_engine.connect() as conn:
            deleted_at = conn.scalar(
                text("SELECT deleted_at FROM media.media_assets WHERE id = :id"),
                {"id": asset_id},
            )
            links = conn.scalar(
                text(
                    "SELECT count(*) FROM media.digital_human_assets WHERE asset_id = :id"
                ),
                {"id": asset_id},
            )
        if expected_after_commit is repository.DeleteAssetError.ASSET_IN_USE:
            assert deleted_at is None
            assert links == 1
            # Clear the first winner's reference before exercising delete-first.
            with Session(db_engine) as cleanup:
                assert repository.unlink_asset_from_digital_human(
                    cleanup, human_id, asset_id
                )
        else:
            assert deleted_at is not None
            assert links == 0


def test_deleted_persona_legacy_reference_is_not_counted_or_a_delete_blocker(
    api_client_focused, readwrite_key, db_engine
):
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    asset_id = _upload_one(api_client_focused, readwrite_key)
    asset_path = f"/v2/media/assets/{asset_id}"
    assert (
        api_client_focused.post(f"{asset_path}/confirm", headers=headers).status_code
        == 200
    )
    human_id = api_client_focused.post(
        "/v2/media/digital-humans",
        headers=headers,
        json={"name": "TEST_deleted_persona_link"},
    ).json()["digital_human_id"]
    assert (
        api_client_focused.post(
            f"/v2/media/digital-humans/{human_id}/assets",
            headers=headers,
            json={"assetId": asset_id},
        ).status_code
        == 200
    )
    with db_engine.begin() as conn:
        conn.execute(
            text("UPDATE media.digital_humans SET deleted_at = now() WHERE id = :id"),
            {"id": human_id},
        )
    detail = api_client_focused.get(asset_path, headers=headers).json()
    assert detail["used_by"] == []
    assert detail["usageCount"] == 0
    listing = api_client_focused.get("/v2/media/assets", headers=headers).json()
    assert (
        next(row for row in listing["items"] if row["asset_id"] == asset_id)[
            "usageCount"
        ]
        == 0
    )
    assert api_client_focused.delete(asset_path, headers=headers).status_code == 204
