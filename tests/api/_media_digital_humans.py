"""媒体库测试：数字人 CRUD、角色门禁与资源关联 / 解绑 — 由 test_media_api.py 无损拆分而来。"""


from __future__ import annotations

import pytest
from sqlalchemy import text

from tests.api._media_harness import _upload_one

# ---------------------------------------------------------------------------
# digital humans
# ---------------------------------------------------------------------------


def test_create_and_read_digital_human(api_client_focused, readwrite_key):
    r = api_client_focused.post(
        "/v2/media/digital-humans",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={"name": "TEST_digital_human_a", "description": "TEST 人设档案"},
    )
    assert r.status_code == 201, r.text
    human_id = int(r.json()["digital_human_id"])
    assert r.json()["status"] == "active"
    assert r.json()["asset_ids"] == []

    detail = api_client_focused.get(
        f"/v2/media/digital-humans/{human_id}",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["name"] == "TEST_digital_human_a"
    assert detail.json()["assets"] == []


@pytest.mark.usefixtures("production_delete_policy")
def test_update_and_delete_digital_human(
    api_client_focused, readwrite_key, readonly_key
):
    created = api_client_focused.post(
        "/v2/media/digital-humans",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={"name": "TEST_digital_human_b"},
    )
    human_id = int(created.json()["digital_human_id"])

    patched = api_client_focused.patch(
        f"/v2/media/digital-humans/{human_id}",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={"name": "TEST_digital_human_b2", "status": "archived"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["name"] == "TEST_digital_human_b2"
    assert patched.json()["status"] == "archived"

    denied = api_client_focused.delete(
        f"/v2/media/digital-humans/{human_id}",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert denied.status_code == 403, denied.text

    deleted = api_client_focused.delete(
        f"/v2/media/digital-humans/{human_id}",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert deleted.status_code == 204, deleted.text

    gone = api_client_focused.get(
        f"/v2/media/digital-humans/{human_id}",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert gone.status_code == 404, gone.text


def test_link_and_unlink_asset(api_client_focused, readwrite_key):
    asset_id = _upload_one(api_client_focused, readwrite_key)
    confirmed = api_client_focused.post(
        f"/v2/media/assets/{asset_id}/confirm",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert (
        api_client_focused.get(
            f"/v2/media/assets/{asset_id}",
            headers={"Authorization": f"Bearer {readwrite_key}"},
        ).json()["usageCount"]
        == 0
    )
    created = api_client_focused.post(
        "/v2/media/digital-humans",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={"name": "TEST_digital_human_c"},
    )
    human_id = int(created.json()["digital_human_id"])

    linked = api_client_focused.post(
        f"/v2/media/digital-humans/{human_id}/assets",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={"assetId": asset_id},
    )
    assert linked.status_code == 200, linked.text
    assert linked.json()["asset_ids"] == [asset_id]
    detail = api_client_focused.get(
        f"/v2/media/digital-humans/{human_id}",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert detail.json()["assets"][0]["usageCount"] == 1

    # Linking twice is idempotent.
    again = api_client_focused.post(
        f"/v2/media/digital-humans/{human_id}/assets",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={"assetId": asset_id},
    )
    assert again.status_code == 200, again.text
    assert again.json()["asset_ids"] == [asset_id]

    unlinked = api_client_focused.delete(
        f"/v2/media/digital-humans/{human_id}/assets/{asset_id}",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert unlinked.status_code == 204, unlinked.text

    after = api_client_focused.get(
        f"/v2/media/digital-humans/{human_id}",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert after.json()["asset_ids"] == []
    assert after.json()["assets"] == []
    assert (
        api_client_focused.get(
            f"/v2/media/assets/{asset_id}",
            headers={"Authorization": f"Bearer {readwrite_key}"},
        ).json()["usageCount"]
        == 0
    )


def test_ready_filter_and_association_reject_new_pending_link(
    api_client_focused, readwrite_key
):
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    prefix = "TEST_link_readiness"
    ready_id = _upload_one(
        api_client_focused, readwrite_key, filename=f"{prefix}_ready.jpg"
    )
    confirmed = api_client_focused.post(
        f"/v2/media/assets/{ready_id}/confirm", headers=headers
    )
    assert confirmed.status_code == 200
    pending_id = _upload_one(
        api_client_focused, readwrite_key, filename=f"{prefix}_pending.jpg"
    )
    created = api_client_focused.post(
        "/v2/media/digital-humans", headers=headers, json={"name": prefix}
    )
    human_path = f"/v2/media/digital-humans/{created.json()['digital_human_id']}"

    candidate_params = {"keyword": prefix, "limit": 1}
    default_page = api_client_focused.get(
        "/v2/media/assets", headers=headers, params=candidate_params
    )
    assert default_page.json()["total"] == 2
    assert [asset["asset_id"] for asset in default_page.json()["items"]] == [pending_id]
    ready_page = api_client_focused.get(
        "/v2/media/assets",
        headers=headers,
        params={**candidate_params, "status": "ready"},
    )
    assert ready_page.json()["total"] == 1
    assert [asset["asset_id"] for asset in ready_page.json()["items"]] == [ready_id]

    rejected = api_client_focused.post(
        f"{human_path}/assets", headers=headers, json={"assetId": pending_id}
    )
    assert rejected.status_code == 409
    assert rejected.json()["detail"] == "ASSET_NOT_READY"
    assert api_client_focused.get(human_path, headers=headers).json()["asset_ids"] == []


def test_pending_legacy_link_can_be_replayed_and_removed(
    api_client_focused, readwrite_key, db_engine
):
    headers = {"Authorization": f"Bearer {readwrite_key}"}
    asset_id = _upload_one(api_client_focused, readwrite_key)
    human_id = api_client_focused.post(
        "/v2/media/digital-humans",
        headers=headers,
        json={"name": "TEST_legacy_pending_link"},
    ).json()["digital_human_id"]
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO media.digital_human_assets (digital_human_id, asset_id) "
                "VALUES (:human_id, :asset_id)"
            ),
            {"human_id": human_id, "asset_id": asset_id},
        )

    human_path = f"/v2/media/digital-humans/{human_id}"
    replayed = api_client_focused.post(
        f"{human_path}/assets", headers=headers, json={"assetId": asset_id}
    )
    assert replayed.status_code == 200
    assert replayed.json()["asset_ids"] == [asset_id]
    assert (
        api_client_focused.delete(
            f"{human_path}/assets/{asset_id}", headers=headers
        ).status_code
        == 204
    )
    assert api_client_focused.get(human_path, headers=headers).json()["asset_ids"] == []


def test_link_unknown_asset_is_404(api_client_focused, readwrite_key):
    created = api_client_focused.post(
        "/v2/media/digital-humans",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={"name": "TEST_digital_human_d"},
    )
    human_id = int(created.json()["digital_human_id"])
    r = api_client_focused.post(
        f"/v2/media/digital-humans/{human_id}/assets",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={"assetId": 99999999},
    )
    assert r.status_code == 404, r.text


def test_list_digital_humans(api_client_focused, readwrite_key):
    api_client_focused.post(
        "/v2/media/digital-humans",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={"name": "TEST_digital_human_e"},
    )
    r = api_client_focused.get(
        "/v2/media/digital-humans",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert r.status_code == 200, r.text
    assert any(item["name"] == "TEST_digital_human_e" for item in r.json())


def test_digital_human_create_requires_readwrite(api_client_focused, readonly_key):
    r = api_client_focused.post(
        "/v2/media/digital-humans",
        headers={"Authorization": f"Bearer {readonly_key}"},
        json={"name": "TEST_nope"},
    )
    assert r.status_code == 403, r.text
