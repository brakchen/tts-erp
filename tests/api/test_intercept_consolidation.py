"""Combined navigation preserves original section grants and legacy bookmarks."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest

from tests.api.test_frontend_pages import _bootstrap
from tts_erp_v2.accounts.pages import ALL_PERMISSION_CODES

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]


@pytest.mark.parametrize(
    "permission,page_id,capability,tier",
    [
        ("intercept-stats", "intercept-stats", "interceptStats", "readonly"),
        ("intercept-requests", "intercept-stats", "interceptRequests", "readwrite"),
        ("runtime-configs", "runtime-configs", "runtimeConfigs", "readwrite"),
        ("intercept-configs", "runtime-configs", "interceptConfigs", "readwrite"),
    ],
)
def test_single_original_permission_only_exposes_its_section(
    api_client, release, ua_role_factory, ua_user_factory,
    permission, page_id, capability, tier,
):
    role = ua_role_factory("test_ua_combined_section", api_tier=tier, permissions=(f"page:{permission}",))
    user = ua_user_factory("test_ua_combined_section", roles=(role,))
    login = api_client.post("/v2/auth/login", json={"username": user.username, "password": user.password})
    assert login.status_code == 200
    response = api_client.get(f"/v2/pages/{page_id}")
    assert response.status_code == 200, response.text
    bootstrap = _bootstrap(response.text)
    assert [item["id"] for item in bootstrap["navigation"]] == [page_id]
    assert {name for name, allowed in bootstrap["pageCapabilities"].items() if allowed} == {capability}
    for other in ("intercept-configs", "intercept-requests"):
        if other != permission:
            assert api_client.get(f"/v2/pages/{other}", follow_redirects=False).status_code == 403
    # Consolidation never renames or deletes persisted permission identities.
    assert all(f"page:{item}" in ALL_PERMISSION_CODES for item in (
        "intercept-stats", "intercept-requests", "runtime-configs", "intercept-configs",
    ))


def test_unrelated_permission_cannot_enter_combined_pages(api_client, release, ua_user_factory):
    user = ua_user_factory("test_ua_combined_denied", roles=("viewer",))
    api_client.post("/v2/auth/login", json={"username": user.username, "password": user.password})
    assert api_client.get("/v2/pages/runtime-configs").status_code == 403
    data = _bootstrap(api_client.get("/v2/pages/intercept-stats").text)
    assert data["pageCapabilities"]["interceptStats"] is True
    assert data["pageCapabilities"]["interceptRequests"] is False


@pytest.mark.parametrize("old,new,anchor", [
    ("intercept-configs", "runtime-configs", ""),
    ("intercept-requests", "intercept-stats", "records"),
])
@pytest.mark.parametrize("prefixed", [False, True])
def test_legacy_links_redirect_once_preserving_prefix_and_allowed_query(
    api_client, prefixed_client, readwrite_key, release, old, new, anchor, prefixed,
):
    client = prefixed_client if prefixed else api_client
    response = client.get(
        f"/v2/pages/{old}?domain=TEST.example&endpoint_host=TEST.example&offset=100&next=https://invalid.example&section=wrong",
        headers={"X-API-Key": readwrite_key}, follow_redirects=False,
    )
    assert response.status_code == 302
    location = urlsplit(response.headers["location"])
    assert location.path == ("/tts" if prefixed else "") + f"/v2/pages/{new}"
    assert location.fragment == anchor
    params = parse_qs(location.query)
    assert params["offset"] == ["100"]
    assert "next" not in params
    if old == "intercept-configs":
        assert params["section"] == ["intercept"]
    else:
        assert params["allTime"] == ["true"]
    assert response.headers["cache-control"] == "private, no-store"
