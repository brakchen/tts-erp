"""媒体库测试：上传签名、字幕、视频包、上传票据与确认（upload-url / confirm / caption / packs）— 由 test_media_api.py 无损拆分而来。"""


from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import text

from tests.api._media_harness import (
    FAKE_COVER_JPEG,
    _ready_video,
    _upload_one,
    wait_for_covers,
)

# ---------------------------------------------------------------------------
# POST /v2/media/assets/upload-url
# ---------------------------------------------------------------------------


def test_upload_url_requires_readwrite(api_client_focused, readonly_key):
    r = api_client_focused.post(
        "/v2/media/assets/upload-url",
        headers={"Authorization": f"Bearer {readonly_key}"},
        json={
            "filename": "TEST_a.jpg",
            "contentType": "image/jpeg",
            "sizeBytes": 1024,
        },
    )
    assert r.status_code == 403, r.text


def test_upload_url_happy_path(api_client_focused, readwrite_key):
    r = api_client_focused.post(
        "/v2/media/assets/upload-url",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={
            "filename": "TEST_Packing-Slip-Front.JPG",
            "contentType": "image/jpeg",
            "sizeBytes": 184320,
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert isinstance(body["asset_id"], int)
    assert body["object_key"].startswith("assets/")
    assert body["object_key"].endswith("-test-packing-slip-front.jpg")
    assert body["upload_url"].startswith("http://127.0.0.1:9000/")
    assert body["required_headers"] == {"Content-Type": "image/jpeg"}
    assert "upload_expires_at" in body


def test_upload_url_rejects_unknown_content_type(api_client_focused, readwrite_key):
    r = api_client_focused.post(
        "/v2/media/assets/upload-url",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={
            "filename": "TEST_payload.html",
            "contentType": "text/html",
            "sizeBytes": 1024,
        },
    )
    assert r.status_code == 400, r.text


def test_upload_url_rejects_oversize_image(api_client_focused, readwrite_key):
    r = api_client_focused.post(
        "/v2/media/assets/upload-url",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={
            "filename": "TEST_huge.jpg",
            "contentType": "image/jpeg",
            "sizeBytes": 20 * 1024 * 1024 + 1,
        },
    )
    assert r.status_code == 400, r.text


def test_upload_url_accepts_video(api_client_focused, readwrite_key):
    r = api_client_focused.post(
        "/v2/media/assets/upload-url",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={
            "filename": "TEST_clip.mp4",
            "contentType": "video/mp4",
            "sizeBytes": 50 * 1024 * 1024,
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["object_key"].endswith(".mp4")


def test_upload_url_rejects_oversize_video(api_client_focused, readwrite_key):
    r = api_client_focused.post(
        "/v2/media/assets/upload-url",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={
            "filename": "TEST_huge.mp4",
            "contentType": "video/mp4",
            "sizeBytes": 200 * 1024 * 1024 + 1,
        },
    )
    assert r.status_code == 400, r.text


def test_caption_upload_confirm_and_readback(api_client_focused, readwrite_key, readonly_key, fake_store):
    asset_id = _ready_video(api_client_focused, readwrite_key)
    write = {"Authorization": f"Bearer {readwrite_key}"}
    content = b"WEBVTT\n\n00:00.000 --> 00:01.000\nTEST caption"
    fake_store.stat.return_value["size"] = len(content)
    body = {"sizeBytes": len(content), "language": "zh-CN"}
    ticket = api_client_focused.post(
        f"/v2/media/assets/{asset_id}/caption/upload-url", headers=write, json=body
    )
    assert ticket.status_code == 201, ticket.text
    assert ticket.json()["object_key"].endswith(".captions.vtt")
    assert ticket.json()["required_headers"] == {"Content-Type": "text/vtt"}
    fake_store.get_bytes.return_value = content
    confirmed = api_client_focused.post(
        f"/v2/media/assets/{asset_id}/caption/confirm", headers=write, json=body
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["captionLanguage"] == "zh-CN"
    assert confirmed.json()["captionUrl"].startswith("http://127.0.0.1:9000/")
    detail = api_client_focused.get(
        f"/v2/media/assets/{asset_id}", headers={"Authorization": f"Bearer {readonly_key}"}
    )
    assert detail.status_code == 200
    assert detail.json()["captionLanguage"] == "zh-CN"
    assert detail.json()["captionUrl"]


def test_caption_confirm_rejects_invalid_webvtt(api_client_focused, readwrite_key, fake_store):
    asset_id = _ready_video(api_client_focused, readwrite_key)
    write = {"Authorization": f"Bearer {readwrite_key}"}
    content = b"not a caption"
    fake_store.stat.return_value["size"] = len(content)
    body = {"sizeBytes": len(content), "language": "zh-CN"}
    assert api_client_focused.post(
        f"/v2/media/assets/{asset_id}/caption/upload-url", headers=write, json=body
    ).status_code == 201
    fake_store.get_bytes.return_value = content
    response = api_client_focused.post(
        f"/v2/media/assets/{asset_id}/caption/confirm", headers=write, json=body
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "INVALID_WEBVTT"
    detail = api_client_focused.get(f"/v2/media/assets/{asset_id}", headers=write)
    assert detail.json()["captionUrl"] is None


def test_caption_upload_requires_readwrite(api_client_focused, readwrite_key, readonly_key):
    asset_id = _ready_video(api_client_focused, readwrite_key)
    response = api_client_focused.post(
        f"/v2/media/assets/{asset_id}/caption/upload-url",
        headers={"Authorization": f"Bearer {readonly_key}"},
        json={"sizeBytes": 1024, "language": "zh-CN"},
    )
    assert response.status_code == 403


def test_video_packs_share_assets_and_preserve_originals(
    api_client_focused, readwrite_key, readonly_key, fake_store
):
    client = api_client_focused
    root = "/v2/media"
    write = {"Authorization": f"Bearer {readwrite_key}"}
    read = {"Authorization": f"Bearer {readonly_key}"}
    video = _upload_one(client, readwrite_key, filename="TEST_pack.webm", contentType="video/webm")
    pending = _upload_one(client, readwrite_key, filename="TEST_pending.webm", contentType="video/webm")
    image = _upload_one(client, readwrite_key, filename="TEST_pack.jpg")
    for asset_id in (video, image):
        assert client.post(f"{root}/assets/{asset_id}/confirm", headers=write).status_code == 200
    packs_path = f"{root}/packs"
    body = {"name": "TEST_indoor", "creationToken": str(uuid4()), "assetIds": [video]}
    assert client.post(packs_path, headers=read, json=body).status_code == 403
    for invalid_id in (pending, image):
        rejected = client.post(packs_path, headers=write, json={**body, "assetIds": [video, invalid_id]})
        assert (rejected.status_code, rejected.json()["detail"]) == (422, "PACK_REQUIRES_READY_VIDEOS")
    assert client.get(packs_path, headers=read).json()["total"] == 0

    created = client.post(packs_path, headers=write, json=body)
    assert created.status_code == 201, created.text
    pack = created.json()
    assert pack["videoCount"] == 1
    assert client.post(packs_path, headers=write, json=body).json() == pack
    pack_id = pack["packId"]
    path = f"{packs_path}/{pack_id}"
    assert client.get(packs_path, headers=read).json()["items"] == [pack]

    assert client.post(f"{root}/assets/{pending}/confirm", headers=write).status_code == 200
    for _ in range(2):
        added = client.post(f"{path}/videos", headers=write, json={"assetIds": [video, pending]})
        assert added.status_code == 200 and added.json()["videoCount"] == 2
    members = client.get(f"{root}/assets", headers=read, params={"packId": pack_id}).json()
    assert {item["asset_id"] for item in members["items"]} == {video, pending}
    assert client.get(path, headers=read).json()["videoCount"] == 2
    references = client.get(f"{root}/assets/{pending}", headers=read).json()
    assert references["usedByPacks"] == [{"packId": pack_id, "name": body["name"], "position": 2}]
    assert client.delete(f"{root}/assets/{pending}", headers=write).status_code == 409
    fake_store.remove.assert_not_called()
    for _ in range(2):
        assert client.delete(f"{path}/videos/{pending}", headers=write).status_code == 204
    assert client.get(f"{root}/assets/{pending}", headers=read).status_code == 200
    fake_store.remove.assert_not_called()


def test_pack_videos_preserve_append_remove_and_reorder_positions(
    api_client_focused, readwrite_key, readonly_key
):
    client = api_client_focused
    root = "/v2/media"
    write = {"Authorization": f"Bearer {readwrite_key}"}
    read = {"Authorization": f"Bearer {readonly_key}"}
    first, second, third, fourth = [_ready_video(client, readwrite_key) for _ in range(4)]
    created = client.post(
        f"{root}/packs",
        headers=write,
        json={
            "name": "TEST_ordered_pack",
            "creationToken": str(uuid4()),
            "assetIds": [second, first, third],
        },
    )
    assert created.status_code == 201, created.text
    pack_id = created.json()["packId"]
    path = f"{root}/packs/{pack_id}/videos"

    def ordered_ids(response=None):
        result = response or client.get(path, headers=read)
        assert result.status_code == 200, result.text
        body = result.json()
        assert body["total"] == len(body["items"])
        assert [row["position"] for row in body["items"]] == list(range(1, len(body["items"]) + 1))
        return [row["asset"]["asset_id"] for row in body["items"]]

    assert client.get(path).status_code == 401
    assert ordered_ids() == [second, first, third]
    assert client.put(f"{path}/order", headers=read, json={"assetIds": [third, first, second]}).status_code == 403
    for invalid in ([second, first], [second, first, third, third], [second, first, fourth]):
        rejected = client.put(f"{path}/order", headers=write, json={"assetIds": invalid})
        assert rejected.status_code == 422, rejected.text
        assert rejected.json()["detail"] == "PACK_ORDER_MEMBERS_REQUIRED"
        assert ordered_ids() == [second, first, third]

    reordered = client.put(f"{path}/order", headers=write, json={"assetIds": [third, first, second]})
    assert ordered_ids(reordered) == [third, first, second]
    appended = client.post(path, headers=write, json={"assetIds": [fourth, second]})
    assert appended.status_code == 200, appended.text
    assert ordered_ids() == [third, first, second, fourth]

    assert client.delete(f"{path}/{second}", headers=write).status_code == 204
    assert ordered_ids() == [third, first, fourth]


def test_pack_rejects_appending_beyond_two_hundred_videos(
    api_client_focused, readwrite_key, db_engine
):
    client = api_client_focused
    write = {"Authorization": f"Bearer {readwrite_key}"}
    with db_engine.begin() as conn:
        ids = list(conn.execute(text("""
            INSERT INTO media.media_assets
                (kind, filename, content_type, size_bytes, bucket, object_key, status)
            SELECT 'video', 'TEST_bulk_' || g || '.mp4', 'video/mp4', 1024,
                   'tts-erp-media', 'TEST_bulk_' || g || '.mp4', 'ready'
            FROM generate_series(1, 200) AS g
            RETURNING id
        """)).scalars())
    created = client.post(
        "/v2/media/packs",
        headers=write,
        json={"name": "TEST_full_pack", "creationToken": str(uuid4()), "assetIds": ids},
    )
    assert created.status_code == 201, created.text
    pack_id = created.json()["packId"]
    extra = _ready_video(client, readwrite_key)
    rejected = client.post(
        f"/v2/media/packs/{pack_id}/videos", headers=write, json={"assetIds": [extra]}
    )
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["detail"] == "PACK_VIDEO_LIMIT_EXCEEDED"
    assert client.get(f"/v2/media/packs/{pack_id}", headers=write).json()["videoCount"] == 200


def test_pack_catalog_sorts_filters_and_exposes_clip_sources(
    api_client_focused, readwrite_key, readonly_key
):
    client = api_client_focused
    root = "/v2/media"
    write = {"Authorization": f"Bearer {readwrite_key}"}
    read = {"Authorization": f"Bearer {readonly_key}"}
    clips = [_ready_video(client, readwrite_key) for _ in range(4)]
    names = [
        "TEST_短袖模板 / 模板10",
        "TEST_短袖模板 / 模板2",
        "TEST_厚毛衣视频模板 / 模板1",
        "TEST_舞蹈动作视频模板 / 模板1",
    ]
    pack_ids = []
    for name, clip in zip(names, clips, strict=True):
        created = client.post(
            f"{root}/packs",
            headers=write,
            json={"name": name, "creationToken": str(uuid4()), "assetIds": [clip]},
        )
        assert created.status_code == 201, created.text
        pack_ids.append(created.json()["packId"])

    first = client.get(f"{root}/packs", headers=read, params={"limit": 2})
    assert first.status_code == 200, first.text
    assert [row["name"] for row in first.json()["items"]] == [
        "TEST_厚毛衣视频模板 / 模板1", "TEST_短袖模板 / 模板2"
    ]
    cursor = first.json()["nextCursor"]
    assert cursor
    second = client.get(f"{root}/packs", headers=read, params={"limit": 2, "cursor": cursor})
    assert [row["name"] for row in second.json()["items"]] == [
        "TEST_短袖模板 / 模板10", "TEST_舞蹈动作视频模板 / 模板1"
    ]
    filtered = client.get(f"{root}/packs", headers=read, params={"category": "TEST_短袖模板"})
    assert [row["name"] for row in filtered.json()["items"]] == [
        "TEST_短袖模板 / 模板2", "TEST_短袖模板 / 模板10"
    ]
    keyword = client.get(f"{root}/packs", headers=read, params={"keyword": "厚毛衣"})
    assert [row["name"] for row in keyword.json()["items"]] == ["TEST_厚毛衣视频模板 / 模板1"]

    categories = client.get(f"{root}/packs/categories", headers=read)
    assert categories.status_code == 200, categories.text
    assert categories.json() == ["TEST_厚毛衣视频模板", "TEST_短袖模板", "TEST_舞蹈动作视频模板"]

    detail = client.get(f"{root}/assets/{clips[0]}", headers=read)
    sources = detail.json()["usedByPacks"]
    assert {(row["packId"], row["name"], row["position"]) for row in sources} == {
        (pack_ids[0], names[0], 1)
    }
    ordered = client.get(f"{root}/packs/{pack_ids[0]}/videos", headers=read)
    assert ordered.json()["items"][0]["asset"]["usedByPacks"] == [
        {"packId": pack_ids[0], "name": names[0], "position": 1}
    ]


def test_pack_cursor_handles_long_names_and_template_number_edges(
    api_client_focused, readwrite_key, readonly_key
):
    client = api_client_focused
    root = "/v2/media"
    write = {"Authorization": f"Bearer {readwrite_key}"}
    read = {"Authorization": f"Bearer {readonly_key}"}
    clip = _ready_video(client, readwrite_key)
    names = [
        "TEST_长游标_分类" + "长" * 50 + " / 模板10",
        "TEST_长游标_分类" + "长" * 50 + " / 模板2",
        "TEST_A / 模板2 / 模板10",
        "TEST_模板99999999999",
    ]
    for name in names:
        created = client.post(
            f"{root}/packs",
            headers=write,
            json={"name": name, "creationToken": str(uuid4()), "assetIds": [clip]},
        )
        assert created.status_code == 201, created.text

    first = client.get(f"{root}/packs", headers=read, params={"keyword": "长游标", "limit": 1})
    assert first.status_code == 200, first.text
    assert len(first.json()["nextCursor"]) > 256
    assert first.json()["items"][0]["name"].endswith(" / 模板2")
    first_id = first.json()["items"][0]["packId"]
    second = client.get(
        f"{root}/packs", headers=read,
        params={"keyword": "长游标", "limit": 1, "cursor": first.json()["nextCursor"]},
    )
    assert second.status_code == 200, second.text
    assert len(second.json()["items"]) == 1
    assert second.json()["items"][0]["packId"] != first_id
    assert second.json()["items"][0]["name"].endswith(" / 模板10")
    grouped = client.get(f"{root}/packs", headers=read, params={"keyword": "A /"})
    assert grouped.json()["items"][0]["templateNumber"] == 2
    large = client.get(f"{root}/packs", headers=read, params={"keyword": "99999999999"})
    assert large.status_code == 200, large.text
    assert large.json()["items"][0]["templateNumber"] == 99999999999


def test_failed_ticket_signing_does_not_leave_an_asset(
    api_client_focused, readwrite_key, fake_store
):
    fake_store.presign_put.side_effect = RuntimeError("TEST upload signing unavailable")
    filename = "TEST_ticket_signing_failure.jpg"
    with pytest.raises(RuntimeError, match="TEST upload signing unavailable"):
        _upload_one(
            api_client_focused,
            readwrite_key,
            filename=filename,
            tags=["TEST_ticket_orphan"],
        )

    listing = api_client_focused.get(
        "/v2/media/assets",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        params={"keyword": filename},
    )
    assert listing.status_code == 200
    assert listing.json()["total"] == 0


def test_upload_ticket_saves_normalized_tags_before_confirmation(
    api_client_focused, readwrite_key, db_engine
):
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    asset_id = _upload_one(
        api_client_focused,
        readwrite_key,
        tags=["  TEST_upload  tag ", "TEST_upload\ttag", "", "  ", "TEST_second"],
    )
    expected = ["TEST_upload tag", "TEST_second"]
    with db_engine.connect() as conn:
        assert (
            conn.scalar(
                text("SELECT tags FROM media.media_assets WHERE id = :id"),
                {"id": asset_id},
            )
            == expected
        )
    path = f"/v2/media/assets/{asset_id}"
    pending = api_client_focused.get(path, headers=headers)
    assert pending.json()["tags"] == expected
    assert pending.json()["status"] == "awaiting_upload"
    assert (
        api_client_focused.post(f"{path}/confirm", headers=headers).status_code == 200
    )
    confirmed = api_client_focused.get(path, headers=headers).json()
    assert confirmed["status"] == "ready"
    assert confirmed["tags"] == expected


def test_confirm_marks_ready(api_client_focused, readwrite_key):
    asset_id = _upload_one(api_client_focused, readwrite_key)
    r = api_client_focused.post(
        f"/v2/media/assets/{asset_id}/confirm",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ready"


def test_confirm_retry_survives_storage_and_preview_failures(
    api_client_focused, readwrite_key, fake_store
):
    from tts_erp_v2.media.object_store import ObjectNotFound

    headers = {"Authorization": f"Bearer {readwrite_key}"}
    asset_id = _upload_one(api_client_focused, readwrite_key)
    path = f"/v2/media/assets/{asset_id}"
    fake_store.stat.side_effect = ObjectNotFound("TEST_upload_pending")
    missing = api_client_focused.post(f"{path}/confirm", headers=headers)
    assert missing.status_code == 409
    assert missing.json()["detail"] == "UPLOAD_NOT_FOUND"

    fake_store.stat.side_effect = None
    fake_store.presign_get.side_effect = RuntimeError(
        "TEST preview signing unavailable"
    )
    confirmed = api_client_focused.post(f"{path}/confirm", headers=headers)
    assert confirmed.status_code == 200
    assert confirmed.json()["asset_id"] == asset_id
    assert confirmed.json()["status"] == "ready"
    assert confirmed.json()["url"] is None
    before = api_client_focused.get(path, headers=headers).json()
    assert before["uploaded_at"] is not None
    assert before["failure_reason"] is None

    fake_store.stat.side_effect = ObjectNotFound("TEST replay must not HEAD")
    replayed = api_client_focused.post(f"{path}/confirm", headers=headers)
    assert replayed.status_code == 200
    assert replayed.json()["status"] == "ready"
    assert fake_store.stat.call_count == 2
    after = api_client_focused.get(path, headers=headers).json()
    assert after["uploaded_at"] == before["uploaded_at"]


def test_concurrent_missing_result_does_not_downgrade_confirmed_asset(
    api_client_focused, readwrite_key, fake_store
):
    from tts_erp_v2.media.object_store import ObjectNotFound

    headers = {"Authorization": f"Bearer {readwrite_key}"}
    asset_id = _upload_one(api_client_focused, readwrite_key)
    path = f"/v2/media/assets/{asset_id}/confirm"
    started = Event()
    release = Event()

    def stat(_object_key: str) -> dict[str, int]:
        if started.is_set():
            return {"size": 1024}
        started.set()
        assert release.wait(timeout=10), "TEST concurrent confirmation did not finish"
        raise ObjectNotFound("TEST stale missing result")

    fake_store.stat.side_effect = stat
    with ThreadPoolExecutor(max_workers=1) as executor:
        stale = executor.submit(api_client_focused.post, path, headers=headers)
        try:
            assert started.wait(timeout=10), "TEST first confirmation did not start"
            confirmed = api_client_focused.post(path, headers=headers)
            assert confirmed.status_code == 200
        finally:
            release.set()
        replayed = stale.result(timeout=10)

    assert replayed.status_code == 200
    assert replayed.json()["status"] == "ready"


def test_confirm_rejects_size_mismatch(api_client_focused, readwrite_key, fake_store):
    asset_id = _upload_one(api_client_focused, readwrite_key)
    fake_store.stat.return_value = {
        "size": 999999,
        "content_type": "image/jpeg",
        "etag": "abc",
    }
    r = api_client_focused.post(
        f"/v2/media/assets/{asset_id}/confirm",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert r.status_code == 409, r.text


def test_confirm_unknown_asset_is_404(api_client_focused, readwrite_key):
    r = api_client_focused.post(
        "/v2/media/assets/99999999/confirm",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert r.status_code == 404, r.text


# ---------------------------------------------------------------------------
# POST /v2/media/assets/{id}/confirm — cover frames
# ---------------------------------------------------------------------------


def test_confirm_generates_cover_metadata_in_background(
    api_client_focused, readwrite_key, fake_store, fake_cover_generator
):
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    fake_store.get_bytes.return_value = b"TEST video payload"
    asset_id = _upload_one(
        api_client_focused,
        readwrite_key,
        filename="TEST_cover_clip.mp4",
        contentType="video/mp4",
    )
    confirmed = api_client_focused.post(
        f"/v2/media/assets/{asset_id}/confirm", headers=headers
    )
    assert confirmed.status_code == 200, confirmed.text
    # The cover is written off the request path: wait for the queue instead of
    # asserting that confirm already returned it.
    wait_for_covers()

    object_key = confirmed.json()["object_key"]
    assert fake_cover_generator.calls == [
        {"object_key": object_key, "data": b"TEST video payload"}
    ]
    fake_store.put_bytes.assert_called_once_with(
        f"{object_key}.cover.jpg", FAKE_COVER_JPEG, "image/jpeg"
    )

    detail = api_client_focused.get(
        f"/v2/media/assets/{asset_id}", headers=headers
    ).json()
    assert detail["status"] == "ready"
    assert detail["width"] == 1080
    assert detail["height"] == 1920
    assert detail["duration_seconds"] == 12.5
    assert detail["cover_url"].startswith("http://127.0.0.1:9000/")
    assert detail["cover_url_expires_at"]

    listing = api_client_focused.get(
        "/v2/media/assets", headers=headers, params={"keyword": "TEST_cover_clip.mp4"}
    ).json()
    row = next(item for item in listing["items"] if item["asset_id"] == asset_id)
    assert row["cover_url"] == detail["cover_url"]
    assert row["cover_url_expires_at"] == detail["cover_url_expires_at"]
    assert row["duration_seconds"] == 12.5
    assert (row["width"], row["height"]) == (1080, 1920)


def test_failed_cover_generation_keeps_asset_ready(
    api_client_focused, readwrite_key, fake_store, fake_cover_generator
):
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    fake_store.get_bytes.return_value = b"TEST undecodable payload"
    fake_cover_generator.fail = True
    asset_id = _upload_one(
        api_client_focused,
        readwrite_key,
        filename="TEST_cover_failure.mp4",
        contentType="video/mp4",
    )
    confirmed = api_client_focused.post(
        f"/v2/media/assets/{asset_id}/confirm", headers=headers
    )
    assert confirmed.status_code == 200, confirmed.text
    wait_for_covers()

    assert fake_cover_generator.calls
    fake_store.put_bytes.assert_not_called()
    detail = api_client_focused.get(
        f"/v2/media/assets/{asset_id}", headers=headers
    ).json()
    assert detail["status"] == "ready"
    assert detail["cover_url"] is None
    assert detail["cover_url_expires_at"] is None
    assert detail["duration_seconds"] is None
    assert detail["width"] is None and detail["height"] is None
    assert detail["url"].startswith("http://127.0.0.1:9000/")


def test_cover_url_requires_ready_status(
    api_client_focused, readwrite_key, fake_store, fake_cover_generator, db_engine
):
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    asset_id = _upload_one(
        api_client_focused,
        readwrite_key,
        filename="TEST_cover_pending.mp4",
        contentType="video/mp4",
    )
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE media.media_assets "
                "SET cover_object_key = object_key || '.cover.jpg' "
                "WHERE id = :id"
            ),
            {"id": asset_id},
        )
    pending = api_client_focused.get(
        f"/v2/media/assets/{asset_id}", headers=headers
    ).json()
    assert pending["status"] == "awaiting_upload"
    assert pending["cover_url"] is None
    assert fake_store.presign_get.call_args_list == []

    confirmed = api_client_focused.post(
        f"/v2/media/assets/{asset_id}/confirm", headers=headers
    )
    assert confirmed.status_code == 200, confirmed.text
    wait_for_covers()
    ready = api_client_focused.get(
        f"/v2/media/assets/{asset_id}", headers=headers
    ).json()
    assert ready["status"] == "ready"
    assert ready["cover_url"].startswith("http://127.0.0.1:9000/")
    # The cover already exists, so the background job must not overwrite it.
    assert fake_cover_generator.calls == []
    fake_store.put_bytes.assert_not_called()


def test_cover_signing_failure_keeps_asset_metadata(
    api_client_focused, readwrite_key, fake_store, fake_cover_generator
):
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    fake_store.get_bytes.return_value = b"TEST video payload"
    asset_id = _upload_one(
        api_client_focused,
        readwrite_key,
        filename="TEST_cover_unsigned.mp4",
        contentType="video/mp4",
    )
    assert (
        api_client_focused.post(
            f"/v2/media/assets/{asset_id}/confirm", headers=headers
        ).status_code
        == 200
    )
    wait_for_covers()

    fake_store.presign_get.side_effect = RuntimeError(
        "TEST preview signing unavailable"
    )
    detail = api_client_focused.get(
        f"/v2/media/assets/{asset_id}", headers=headers
    ).json()
    assert detail["status"] == "ready"
    assert detail["cover_url"] is None
    assert detail["cover_url_expires_at"] is None
    assert detail["url"] is None
    assert detail["filename"] == "TEST_cover_unsigned.mp4"
    assert detail["width"] == 1080
    assert detail["height"] == 1920
    assert detail["duration_seconds"] == 12.5


def _jpeg_size(data: bytes) -> tuple[int, int]:
    """Read ``(width, height)`` from the JPEG frame header."""
    index = 2  # skip the start-of-image marker
    while index + 9 <= len(data):
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker in (0xC0, 0xC1, 0xC2):
            height = int.from_bytes(data[index + 5 : index + 7], "big")
            width = int.from_bytes(data[index + 7 : index + 9], "big")
            return width, height
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:
            index += 2
            continue
        index += 2 + int.from_bytes(data[index + 2 : index + 4], "big")
    raise AssertionError("TEST cover is not a JPEG with a frame header")


def test_real_cover_extraction_writes_a_jpeg_matching_the_source(
    api_client_focused, readwrite_key, fake_store
):
    """Run the real PyAV generator: the fake one cannot catch encode breakage."""
    # A declared dependency; without it covers disable themselves and this
    # test would pass for the wrong reason.
    import av  # noqa: F401

    headers = {"Authorization": f"Bearer {readwrite_key}"}
    source = (
        Path(__file__).resolve().parents[1] / "fixtures" / "media" / "TEST_preview.webm"
    ).read_bytes()
    fake_store.get_bytes.return_value = source
    fake_store.stat.return_value = {
        "size": len(source),
        "content_type": "video/webm",
        "etag": "abc",
    }
    wait_for_covers()  # no earlier job may write into this asset

    asset_id = _upload_one(
        api_client_focused,
        readwrite_key,
        filename="TEST_real_cover.webm",
        contentType="video/webm",
        sizeBytes=len(source),
    )
    confirmed = api_client_focused.post(
        f"/v2/media/assets/{asset_id}/confirm", headers=headers
    )
    assert confirmed.status_code == 200, confirmed.text
    wait_for_covers()

    object_key = confirmed.json()["object_key"]
    fake_store.put_bytes.assert_called_once()
    cover_key, cover_bytes, cover_type = fake_store.put_bytes.call_args.args
    assert cover_key == f"{object_key}.cover.jpg"
    assert cover_type == "image/jpeg"
    assert cover_bytes.startswith(b"\xff\xd8")
    assert cover_bytes.endswith(b"\xff\xd9")
    assert _jpeg_size(cover_bytes) == (320, 180)

    detail = api_client_focused.get(
        f"/v2/media/assets/{asset_id}", headers=headers
    ).json()
    assert detail["status"] == "ready"
    assert (detail["width"], detail["height"]) == (320, 180)
    assert detail["duration_seconds"] is not None
    assert 0.5 <= detail["duration_seconds"] <= 1.5
    assert detail["cover_url"].startswith("http://127.0.0.1:9000/")
