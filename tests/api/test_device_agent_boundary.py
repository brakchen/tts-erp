from __future__ import annotations

import secrets


def test_registration_minimum_role(api_client, readonly_key, readwrite_key, admin_key):
    url = "/v2/device-agents/register"
    for key in (readwrite_key, admin_key):
        headers = {"Authorization": "Bearer " + key}
        assert api_client.get(url + "/shops", headers=headers).status_code == 200
        # Reaching payload validation verifies the role gate without creating a node.
        assert api_client.post(url, headers=headers, json={}).status_code == 422
        assert api_client.get("/v2/device-agents", headers=headers).status_code == 403
    headers = {"Authorization": "Bearer " + readonly_key}
    assert api_client.get(url + "/shops", headers=headers).status_code == 403
    assert api_client.post(url, headers=headers, json={}).status_code == 403


def test_node_token_is_not_erp_key(api_client, readwrite_key):
    url = "/v2/daily-video/device-bindings"
    assert (
        api_client.get(
            url, headers={"Authorization": "Bearer " + readwrite_key}
        ).status_code
        == 200
    )
    assert (
        api_client.get(
            url, headers={"Authorization": "Bearer " + secrets.token_urlsafe(32)}
        ).status_code
        == 401
    )
