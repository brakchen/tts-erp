"""Contracts for the manifest-backed frontend document, not business APIs."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import delete
from sqlalchemy.orm import Session
from starlette.requests import Request

from tests.support.retired_frontend_assets import RETIRED_PAGE_SCRIPTS
from tts_erp_v2.access import AccessGrant, Role
from tts_erp_v2.access._context import user_pages_var
from tts_erp_v2.accounts.models import Permission, RolePermission
from tts_erp_v2.accounts.pages import navigation_pages
from tts_erp_v2.api.v2 import frontend_pages

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]


def _request(root_path: str = "") -> Request:
    return Request(
        {"type": "http", "root_path": root_path, "path": "/v2/pages/dashboard"}
    )


def _bootstrap(body: str) -> dict:
    match = re.search(
        r'<script id="frontend-bootstrap" type="application/json">(.*?)</script>',
        body,
        re.DOTALL,
    )
    assert match is not None
    return json.loads(match[1])


@pytest.mark.parametrize("prefix", ["", "/tts"])
def test_document_bootstrap_and_recursive_assets(release, prefix):
    response = frontend_pages.render_frontend_page(_request(prefix), "dashboard")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    body = bytes(response.body).decode()
    bootstrap = _bootstrap(body)
    assert set(bootstrap) == {"rootPath", "pageId", "navigation", "releaseId", "roleCapabilities", "pageCapabilities"}
    assert bootstrap["roleCapabilities"] == {"readwrite": False, "admin": False}
    assert bootstrap["rootPath"] == prefix
    assert bootstrap["pageId"] == "dashboard"
    assert bootstrap["releaseId"] == "TEST_release"
    assert bootstrap["navigation"] == [
        {
            "id": p.page_id,
            "label": p.label,
            "group": p.group,
            "href": f"{prefix}/v2/pages/{p.page_id}",
        }
        for p in navigation_pages(None)
    ]
    assert 'id="frontend-root"' in body
    # The startup placeholder ships inline critical styles: the pre-React toast must
    # render styled before the external CSS arrives (or without it, when the
    # entry bundle is broken and the watchdog failure copy takes over).
    assert re.search(r'<style nonce="[^"]+">', body)
    assert "position:fixed" in body.split("#frontend-startup{", 1)[1].split("}", 1)[0]
    assert "正在加载页面" in body
    for name in ("main.js", "shared.js", "main.css", "shared.css"):
        assert f"{prefix}/static/frontend/TEST_release/assets/{name}" in body
    assert 'rel="modulepreload"' in body
    for legacy in (
        "bootstrap.min",
        "sidebar-toggle",
        "static/js/",
        "static/css/",
        "dashboard.js",
    ):
        assert legacy not in body
    # P6: no served document may reference a retired per-page script.
    for retired in RETIRED_PAGE_SCRIPTS:
        assert retired not in body


def test_document_enforces_browser_security_with_fresh_nonces(release):
    first = frontend_pages.render_frontend_page(_request("/tts"), "dashboard")
    second = frontend_pages.render_frontend_page(_request("/tts"), "dashboard")
    csp = first.headers["content-security-policy"]
    assert "script-src 'nonce-" in csp
    assert "'strict-dynamic'" in csp
    assert "object-src 'none'" in csp
    assert "base-uri 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "form-action 'self'" in csp
    assert "script-src 'unsafe-inline'" not in csp
    assert first.headers["x-frame-options"] == "DENY"
    assert "camera=()" in first.headers["permissions-policy"]
    assert "/tts/v2/browser-security/reports" in first.headers["reporting-endpoints"]
    assert "require-trusted-types-for 'script'" in first.headers["content-security-policy-report-only"]
    first_nonce = re.search(r"script-src 'nonce-([^']+)'", csp).group(1)
    second_nonce = re.search(r"script-src 'nonce-([^']+)'", second.headers["content-security-policy"]).group(1)
    assert first_nonce != second_nonce
    body = bytes(first.body).decode()
    assert f'<style nonce="{first_nonce}">' in body
    assert re.search(fr'<script nonce="{first_nonce}"[^>]*>\s*\(function \(\)', body)
    assert re.search(fr'<script\b[^>]*\btype="module"[^>]*\bnonce="{first_nonce}"', body)


def _page_chunks_path(release) -> Path:
    """The packaged page chunk map inside the current release directory."""
    return release[0] / "TEST_release" / "pages.json"


def _write_page_chunks(release, pages: dict[str, list[str]]) -> None:
    """Write the page chunk map the frontend packaging step publishes."""
    _page_chunks_path(release).write_text(json.dumps({"pages": pages}))


def test_page_chunk_closure_is_preloaded_for_the_current_page_only(release):
    (release[0] / "TEST_release" / "assets" / "bi-cockpit.js").write_text(
        "/* TEST_asset */"
    )
    _write_page_chunks(release, {
        "dashboard": ["assets/dashboard.js", "assets/shared.js"],
        "bi-cockpit": ["assets/bi-cockpit.js"],
    })
    body = bytes(
        frontend_pages.render_frontend_page(_request(), "dashboard").body
    ).decode()
    # The lazy page chunk is linked by the server instead of being discovered
    # by the browser only after the entry bundle has executed.
    assert (
        'rel="modulepreload" href="/static/frontend/TEST_release/assets/dashboard.js"'
        in body
    )
    # A chunk the entry already preloads eagerly must not be linked twice.
    assert body.count(
        'href="/static/frontend/TEST_release/assets/shared.js"'
    ) == 1
    # Another page's chunk belongs to that page's own document.
    assert "assets/bi-cockpit.js" not in body


def test_release_without_page_chunk_map_still_renders_without_page_preload(release):
    assert not _page_chunks_path(release).exists()
    response = frontend_pages.render_frontend_page(_request(), "dashboard")
    assert response.status_code == 200
    body = bytes(response.body).decode()
    assert 'rel="modulepreload"' in body
    # A release published before the packaging step wrote pages.json stays usable.
    assert "assets/dashboard.js" not in body


def test_page_without_a_chunk_entry_gets_no_extra_preload(release):
    _write_page_chunks(release, {"dashboard": ["assets/dashboard.js"]})
    body = bytes(
        frontend_pages.render_frontend_page(_request(), "bi-cockpit").body
    ).decode()
    assert "assets/dashboard.js" not in body


@pytest.mark.parametrize(
    "document",
    [
        "[]",
        "{",
        '{"pages": []}',
        '{"pages": {"dashboard": "assets/dashboard.js"}}',
        '{"pages": {"dashboard": ["../outside.js"]}}',
        '{"pages": {"dashboard": ["assets/dashboard.css"]}}',
        '{"pages": {"dashboard": ["assets/missing.js"]}}',
    ],
)
def test_broken_page_chunk_map_fails_closed(release, document):
    _page_chunks_path(release).write_text(document)
    before = (release[0] / "release.json").read_text()
    with pytest.raises(HTTPException) as error:
        frontend_pages.render_frontend_page(_request(), "dashboard")
    assert error.value.status_code == 503
    assert error.value.headers is not None
    assert error.value.headers["Cache-Control"] == "private, no-store"
    # A broken package never replaces the active release pointer.
    assert (release[0] / "release.json").read_text() == before
    assert json.loads(before)["releaseId"] == "TEST_release"


def test_auxiliary_result_document_never_preloads_a_page_chunk(release):
    _write_page_chunks(release, {"dashboard": ["assets/dashboard.js"]})
    response = frontend_pages.render_message_page(
        "", title="TEST_result", message="TEST_done", tone="default", status_code=403
    )
    body = bytes(response.body).decode()
    assert response.status_code == 403
    # The message page has no chunk of its own.
    assert "assets/dashboard.js" not in body


@pytest.mark.parametrize("role,expected", [
    ("readonly", {"readwrite": False, "admin": False}),
    ("readwrite", {"readwrite": True, "admin": False}),
    ("admin", {"readwrite": True, "admin": True}),
    (None, {"readwrite": False, "admin": False}),
])
def test_role_hints_use_canonical_grant_not_legacy_role_or_cookie_me(
    release, role, expected,
):
    request = _request()
    request.scope["api_key_role"] = "admin"  # Must not override a resolved readonly grant.
    request.scope["access_grant"] = AccessGrant(
        role=Role(role) if role else None,
    )
    response = frontend_pages.render_frontend_page(request, "dashboard")
    assert _bootstrap(bytes(response.body).decode())["roleCapabilities"] == expected
    assert response.headers["cache-control"] == "private, no-store"


@pytest.mark.parametrize("key_fixture,expected", [
    ("readonly_key", {"readwrite": False, "admin": False}),
    ("readwrite_key", {"readwrite": True, "admin": False}),
    ("admin_key", {"readwrite": True, "admin": True}),
])
def test_role_hints_follow_actual_key_middleware(api_client, request, release, key_fixture, expected):
    key = request.getfixturevalue(key_fixture)
    response = api_client.get("/v2/pages/dashboard", headers={"Authorization": f"Bearer {key}"})
    assert response.status_code == 200
    assert _bootstrap(response.text)["roleCapabilities"] == expected
    assert key not in response.text


@pytest.mark.parametrize("role,expected", [
    ("viewer", {"readwrite": False, "admin": False}),
    ("operator", {"readwrite": True, "admin": False}),
    ("admin", {"readwrite": True, "admin": True}),
])
def test_role_hints_cookie_wins_over_admin_bearer(
    api_client, admin_key, ua_user_factory, release, role, expected,
):
    user = ua_user_factory("test_ua_p2_capabilities", roles=(role,))
    login = api_client.post("/v2/auth/login", json={"username": user.username, "password": user.password})
    assert login.status_code == 200
    response = api_client.get("/v2/pages/dashboard", headers={"Authorization": f"Bearer {admin_key}"})
    assert response.status_code == 200
    assert _bootstrap(response.text)["roleCapabilities"] == expected
    assert admin_key not in response.text and user.username not in response.text


@pytest.mark.parametrize("allowed", [frozenset(), frozenset({"page:dashboard"})])
def test_navigation_uses_existing_permission_context(release, allowed):
    token = user_pages_var.set(allowed)
    try:
        body = bytes(
            frontend_pages.render_frontend_page(_request(), "dashboard").body
        ).decode()
    finally:
        user_pages_var.reset(token)
    assert [p["id"] for p in _bootstrap(body)["navigation"]] == (
        ["dashboard"] if allowed else []
    )


def test_bootstrap_cannot_terminate_script(release, monkeypatch):
    from tts_erp_v2.accounts.pages import PageDef

    hostile = '</script><script>alert("TEST")</script>&\u2028\u2029'
    monkeypatch.setattr(
        "tts_erp_v2.accounts.pages.PAGES", (PageDef("dashboard", "", hostile, hostile),)
    )
    body = bytes(
        frontend_pages.render_frontend_page(_request(), "dashboard").body
    ).decode()
    assert _bootstrap(body)["navigation"][0]["label"] == hostile
    assert hostile not in body
    match = re.search(r'type="application/json">(.*?)</script>', body, re.DOTALL)
    assert match is not None
    data = match[1]
    assert "<" not in data and "&" not in data
    assert "\u2028" not in data and "\u2029" not in data


@pytest.mark.parametrize(
    "damage",
    [
        "release_missing",
        "release_json",
        "release_shape",
        "release_path",
        "manifest_missing",
        "manifest_json",
        "manifest_shape",
        "entry_missing",
        "entry_shape",
        "entry_not_entry",
        "chunk_missing",
        "dynamic_missing",
        "css_missing",
        "asset_missing",
        "file_missing",
        "imports_shape",
        "css_shape",
        "file_traversal",
        "file_absolute",
        "file_url",
        "file_backslash",
        "file_query",
        "file_symlink",
    ],
)
def test_broken_release_fails_closed(release, damage, tmp_path):
    root, manifest_path, manifest = release
    entry = manifest["src/main.tsx"]
    if damage == "release_missing":
        (root / "release.json").unlink()
    elif damage == "release_json":
        (root / "release.json").write_text("{")
    elif damage == "release_shape":
        (root / "release.json").write_text("[]")
    elif damage == "release_path":
        (root / "release.json").write_text(json.dumps({"releaseId": "../TEST_other"}))
    elif damage == "manifest_missing":
        manifest_path.unlink()
    elif damage == "manifest_json":
        manifest_path.write_text("{")
    elif damage == "manifest_shape":
        manifest_path.write_text("[]")
    elif damage == "entry_missing":
        del manifest["src/main.tsx"]
    elif damage == "entry_shape":
        manifest["src/main.tsx"] = []
    elif damage == "entry_not_entry":
        entry["isEntry"] = False
    elif damage == "chunk_missing":
        del manifest["_shared.js"]
    elif damage == "dynamic_missing":
        del manifest["src/pages/dashboard.tsx"]
    elif damage in {"css_missing", "asset_missing", "file_missing"}:
        name = {
            "css_missing": "shared.css",
            "asset_missing": "font.woff2",
            "file_missing": "main.js",
        }[damage]
        (manifest_path.parent.parent / "assets" / name).unlink()
    elif damage == "imports_shape":
        entry["imports"] = "_shared.js"
    elif damage == "css_shape":
        entry["css"] = [None]
    elif damage.startswith("file_"):
        entry["file"] = {
            "file_traversal": "../outside.js",
            "file_absolute": "/tmp/outside.js",
            "file_url": "https://example.com/main.js",
            "file_backslash": "assets\\main.js",
            "file_query": "assets/main.js?test",
        }.get(damage, "assets/link.js")
        if damage == "file_symlink":
            outside = tmp_path / "outside.js"
            outside.write_text("TEST_outside")
            (manifest_path.parent.parent / "assets/link.js").symlink_to(outside)
    if damage not in {"manifest_missing", "manifest_json", "manifest_shape"}:
        manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(HTTPException) as error:
        frontend_pages.render_frontend_page(_request(), "dashboard")
    assert error.value.status_code == 503
    assert error.value.headers is not None
    assert error.value.headers["Cache-Control"] == "private, no-store"


@pytest.mark.parametrize(
    "origin",
    [
        "https://example.com",
        "http://0.0.0.0:5173",
        "http://localhost.evil:5173",
        "http://localhost:5173/path",
        "http://user@localhost:5173",
        "http://localhost:bad",
    ],
)
def test_development_origin_rejects_non_loopback_or_non_origin(
    release, monkeypatch, origin
):
    monkeypatch.setenv("TTS_ERP_FRONTEND_DEV_ORIGIN", origin)
    with pytest.raises(HTTPException) as error:
        frontend_pages.render_frontend_page(_request(), "dashboard")
    assert error.value.status_code == 503


@pytest.mark.parametrize(
    "origin", ["http://localhost:5173", "http://127.0.0.1:5173", "http://[::1]:5173"]
)
def test_explicit_development_origin_injects_react_refresh(
    release, monkeypatch, origin
):
    (release[0] / "release.json").unlink()
    monkeypatch.setenv("TTS_ERP_FRONTEND_DEV_ORIGIN", origin)
    body = bytes(
        frontend_pages.render_frontend_page(_request("/tts"), "dashboard").body
    ).decode()
    assert _bootstrap(body)["releaseId"] == "dev"
    assert f"{origin}/@vite/client" in body
    assert f"{origin}/src/main.tsx" in body
    assert f"{origin}/@react-refresh" in body
    assert "injectIntoGlobalHook(window)" in body
    assert "__vite_plugin_react_preamble_installed__" in body
    assert body.index("injectIntoGlobalHook") < body.index(f"{origin}/src/main.tsx")


def test_activation_matches_implemented_candidate_pages():
    assert frontend_pages.MIGRATED_PAGE_IDS == frozenset({"dashboard", "intercept-stats", "shops", "ad-daily", "sync-jobs", "users", "runtime-configs", "manual-costs", "daily-video", "daily-video-devices", "login", "spu-roi", "focused-spus", "bi-cockpit", "finance", "media-assets", "digital-humans", "runninghub", "alibaba-refunds", "after-sales"})


@pytest.fixture
def activated(release, monkeypatch):
    monkeypatch.setattr(
        frontend_pages,
        "MIGRATED_PAGE_IDS",
        frozenset({"dashboard", "intercept-requests", "intercept-stats", "shops"}),
    )


@pytest.mark.parametrize("page_id", ["dashboard", "intercept-stats", "shops"])
def test_original_route_uses_frontend_only_when_activated(
    api_client, readonly_key, activated, page_id
):
    response = api_client.get(
        f"/v2/pages/{page_id}", headers={"X-API-Key": readonly_key}
    )
    assert response.status_code == 200, response.text
    assert _bootstrap(response.text)["pageId"] == page_id
    assert response.headers["cache-control"] == "private, no-store"
    assert "bootstrap.min.css" not in response.text


def test_prefixed_route_produces_prefixed_links(
    prefixed_client, readonly_key, activated
):
    response = prefixed_client.get(
        "/v2/pages/dashboard", headers={"X-API-Key": readonly_key}
    )
    assert response.status_code == 200, response.text
    assert _bootstrap(response.text)["rootPath"] == "/tts"
    assert 'src="/tts/static/frontend/TEST_release/assets/main.js"' in response.text


@pytest.mark.parametrize("client_fixture,prefix", [("api_client", ""), ("prefixed_client", "/tts")])
def test_retired_enum_page_redirects_to_runtime_selection(request, readwrite_key, client_fixture, prefix):
    client = request.getfixturevalue(client_fixture)
    response = client.get("/v2/pages/enum-map", headers={"X-API-Key": readwrite_key}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == f"{prefix}/v2/pages/runtime-configs?configKey=ui.enum_map.v1"
    assert response.headers["cache-control"] == "private, no-store"


@pytest.mark.parametrize("permission,expected", [("page:runtime-configs", 303), ("page:enum-map", 403)])
def test_enum_redirect_requires_destination_permission(api_client, db_engine, ua_role_factory, ua_user_factory, legacy_enum_permission, permission, expected):
    role = ua_role_factory("TEST_ua_enum_redirect", api_tier="readwrite", permissions=(permission,) if permission != "page:enum-map" else ())
    if permission == "page:enum-map":
        # Simulate a retained pre-migration grant, which new role forms no longer offer.
        with Session(db_engine) as session:
            session.add(RolePermission(role_code=role, permission_code=permission))
            session.commit()
    user = ua_user_factory("TEST_ua_enum_redirect", roles=(role,))
    response = api_client.post("/v2/auth/login", json={"username": user.username, "password": user.password})
    assert response.status_code == 200
    response = api_client.get("/v2/pages/enum-map", follow_redirects=False)
    assert response.status_code == expected


@pytest.fixture
def legacy_enum_permission(db_engine):
    """Fresh templates have no retired catalogue row; model an actual retained grant."""
    with Session(db_engine) as session:
        created = session.get(Permission, "page:enum-map") is None
        if created:
            session.add(Permission(code="page:enum-map", name="TEST legacy enum page", kind="page"))
            session.commit()
    yield
    if created:
        with Session(db_engine) as session:
            session.execute(delete(Permission).where(Permission.code == "page:enum-map"))
            session.commit()


def test_anonymous_and_denied_session_keep_original_gates(
    api_client, ua_user_factory, activated
):
    assert api_client.get("/v2/pages/dashboard").status_code == 401
    user = ua_user_factory("TEST_ua_frontend_viewer", roles=("viewer",))
    login = api_client.post(
        "/v2/auth/login", json={"username": user.username, "password": user.password}
    )
    assert login.status_code == 200
    permitted = api_client.get("/v2/pages/dashboard")
    assert permitted.status_code == 200
    assert _bootstrap(permitted.text)["preferenceSubject"]
    assert {p["id"] for p in _bootstrap(permitted.text)["navigation"]} == {
        "dashboard",
        "bi-cockpit",
        "spu-roi",
        "ad-daily",
        "intercept-stats",
    }
    assert api_client.get("/v2/pages/intercept-requests").status_code == 403


def test_activated_route_never_falls_back_when_release_missing(
    api_client, readonly_key, activated, release
):
    (release[0] / "release.json").unlink()
    response = api_client.get(
        "/v2/pages/dashboard", headers={"X-API-Key": readonly_key}
    )
    assert response.status_code == 503
    assert "bootstrap.min.css" not in response.text


def test_every_registered_page_is_migrated(api_client, readonly_key):
    """每个注册页面都必须由 React renderer 拥有。

    P6 退役了旧 Jinja renderer 的回落分支：``MIGRATED_PAGE_IDS`` 现在是
    「哪些页面用 React」的唯一接线，不再兼任「是否回落旧实现」的开关。
    页面集合与合并后的 ``accounts.pages.navigation_pages`` 必须完全一致——少一个会 404，
    多一个说明登记了没有路由的页面。
    """
    registered = {page.page_id for page in navigation_pages(None)}
    migrated = frontend_pages.MIGRATED_PAGE_IDS

    assert registered <= migrated, (
        "registered pages missing from MIGRATED_PAGE_IDS: "
        f"{sorted(registered - migrated)}"
    )
    # login 由 auth.py 的独立分支拥有，不在 pages.py 的注册表里。
    assert migrated - registered == {"login", "focused-spus"}  # 兼容旧加载器

    for page_id in sorted(registered):
        response = api_client.get(
            f"/v2/pages/{page_id}", headers={"X-API-Key": readonly_key}
        )
        assert response.status_code in (200, 403), (
            f"{page_id} returned {response.status_code}"
        )
        if response.status_code == 200:
            assert "frontend-bootstrap" in response.text, (
                f"{page_id} did not render through the React renderer"
            )


@pytest.mark.parametrize("role,expected", [("admin", 200), ("operator", 403), ("viewer", 403)])
def test_finance_page_and_reads_require_session_permission(
    api_client, admin_key, ua_user_factory, release, role, expected
):
    for path in ("/v2/pages/finance", "/v2/finance/bootstrap"):
        assert api_client.get(path, headers={"X-API-Key": admin_key}).status_code == 403
    user = ua_user_factory("test_ua_finance_page", roles=(role,))
    login = api_client.post("/v2/auth/login", json={"username": user.username, "password": user.password})
    assert login.status_code == 200
    page = api_client.get("/v2/pages/finance")
    assert page.status_code == expected, page.text
    if expected == 200:
        assert _bootstrap(page.text)["pageId"] == "finance"
        assert "finance" in {item["id"] for item in _bootstrap(page.text)["navigation"]}
    response = api_client.get("/v2/finance/bootstrap")
    assert response.status_code == expected


@pytest.mark.parametrize("grant", ["focused-spus", "spu-roi"])
def test_spu_access(api_client, ua_user_factory, ua_role_factory, release, grant):
    role = ua_role_factory("test_ua_spu", api_tier="readonly", permissions=(f"page:{grant}",))
    user = ua_user_factory("test_ua_spu", roles=(role,))
    assert api_client.post("/v2/auth/login", json={"username": user.username, "password": user.password}).is_success
    data = _bootstrap(api_client.get("/v2/pages/spu-roi").text)
    assert [p["id"] for p in data["navigation"]] == ["spu-roi"]
    assert data["pageCapabilities"]["spuFocus"] and data["preferenceSubject"]
    assert data["pageCapabilities"]["spuStore"] == (grant == "spu-roi")
    old = api_client.get("/v2/pages/focused-spus?shop_pk=42&scope=all&spu_ids=1&w_start=2026-12-15",
                         follow_redirects=False)
    assert old.status_code == 307
    assert old.headers["location"] == "/v2/pages/spu-roi?scope=focused&shop_pk=42&w_start=2026-12-15"
    if grant == "focused-spus":
        for query in [
            "scope=all", "scope=focused&shop_pk=1", "shop_pk=1",
            "scope=all&report_version=2&profit_basis=model&focus=only",
            "scope=all&report_version=2&profit_basis=model&focus=include",
        ]:
            assert api_client.get("/v2/analytics/spu-roi?" + query).status_code == 403
        assert api_client.get("/v2/analytics/spu-roi?scope=focused&report_version=2").status_code == 422



def test_focused_link_with_prefix(prefixed_client, readonly_key):
    response = prefixed_client.get(
        "/v2/pages/focused-spus?shop_pk=7&w_start=&w_end=&next=https://invalid.example",
        headers={"X-API-Key": readonly_key}, follow_redirects=False,
    )
    assert response.status_code == 307
    assert response.headers["location"] == "/tts/v2/pages/spu-roi?scope=focused&shop_pk=7&w_start=&w_end="
