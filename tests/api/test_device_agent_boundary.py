from __future__ import annotations

import secrets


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
