"""Port of prettyleaf/gh-proxy ghurl_test.go and server_test.go, plus ERP gates."""
from __future__ import annotations

import httpx
import pytest
from cryptography.fernet import Fernet

from tts_erp_v2.proxy import token_service
from tts_erp_v2.proxy.github import transport
from tts_erp_v2.proxy.github.urls import parse_target

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]

API = "/v2/github-downloads"
GIT = "/v2/github-git/cli/cli.git/"
REFS = "info/refs?service=git-upload-pack"
CSRF = {"X-Requested-With": "tts-erp"}
BASE = "https://github.com/cli/cli/"


@pytest.mark.parametrize("path", [
    "releases/download/v2.62.0/gh_2.62.0_linux_amd64.tar.gz",
    "releases/download/v1/my%20file%2Bx.zip",
    "releases/latest/download/TEST_cli.zip",
    "archive/refs/heads/trunk.zip", "archive/refs/tags/v1.tar.gz", "raw/trunk/README.md",
])
def test_file_paths(path: str) -> None:
    assert parse_target(BASE + path).url == BASE + path


@pytest.mark.parametrize("url", [
    "https://github.com.evil.example/cli/cli/archive/trunk.zip",
    "https://raw.githubusercontent.com/cli/cli/trunk/",
    "http://github.com/cli/cli/archive/trunk.zip",
    "https://github.com@127.0.0.1/cli/cli/archive/trunk.zip",
    BASE + "issues/1", BASE + "archive/foo.exe", BASE + "blob/main/%2e%2e/file",
    BASE + REFS, BASE + "git-upload-pack", BASE + "git-receive-pack",
    "https://github.com/cli/..git",
])
def test_unmatched_urls(url: str) -> None:
    with pytest.raises(ValueError):
        parse_target(url)


def _login(client, factory, role="admin", name="test_ua_github") -> int:
    user = factory(name, roles=(role,))
    result = client.post("/v2/auth/login", json={"username": user.username, "password": user.password})
    assert result.status_code == 200
    return user.user_id


@pytest.fixture
def github(monkeypatch):
    seen = []
    replies = []
    monkeypatch.setattr(token_service, "_fernet", Fernet(Fernet.generate_key()))

    async def address(host: str) -> str:
        return "8.8.8.8"

    async def send(self, request: httpx.Request) -> httpx.Response:
        await request.aread()
        seen.append(request)
        status, headers, payload = replies.pop(0)
        return httpx.Response(status, headers=headers, stream=httpx.ByteStream(payload))

    monkeypatch.setattr(transport, "_public_ip", address)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    return seen, replies


@pytest.mark.parametrize("role", ["operator", "viewer"])
def test_admin_only(api_client, ua_user_factory, admin_key, role):
    assert api_client.get(API + "/tokens", headers={"X-API-Key": admin_key}).status_code == 403
    _login(api_client, ua_user_factory, role)
    assert api_client.get("/v2/pages/github-download").status_code == 403
    assert api_client.post(API + "/tokens", headers=CSRF).status_code == 403


def test_release_redirect_range_and_ticket_binding(api_client, ua_user_factory, github):
    seen, replies = github
    _login(api_client, ua_user_factory)
    assert api_client.post(API + "/resolve", json={"source": "cli/cli"}).status_code == 403
    replies.append((200, {}, b'{"tag_name":"v1","assets":[{"browser_download_url":"https://github.com/cli/cli/releases/download/v1/TEST_asset","size":5}]}'))
    res = api_client.post(API + "/resolve", headers=CSRF, json={"source": "cli/cli"})
    assert res.status_code == 200
    assert len(res.json()["files"]) == 3
    path = API + "/files/" + res.json()["files"][0]["ticket"]
    replies.extend([
        (302, {"Location": "https://release-assets.githubusercontent.com/TEST?sig=TEST"}, b""),
        (206, {"Content-Range": "bytes 1-2/5", "Content-Length": "2", "Content-Type": "text/html",
               "Set-Cookie": "TEST=1", "X-Accel-Redirect": "/TEST"}, b"ok"),
    ])
    res = api_client.get(path, headers={"Range": "bytes=1-2", "X-Forwarded-For": "TEST"})
    assert res.status_code == 206 and res.content == b"ok"
    assert res.headers["content-type"] == "application/octet-stream"
    assert res.headers["content-disposition"].endswith("TEST_asset")
    assert not {"set-cookie", "x-accel-redirect", "location"}.intersection(res.headers)
    assert [r.headers["host"] for r in seen] == ["api.github.com", "github.com", "release-assets.githubusercontent.com"]
    assert seen[-1].headers["range"] == "bytes=1-2"
    for req in seen:
        assert req.url.host == "8.8.8.8"
        assert req.extensions["sni_hostname"] == req.headers["host"]
        assert not {"cookie", "authorization", "x-forwarded-for"}.intersection(req.headers)
    api_client.cookies.clear()
    _login(api_client, ua_user_factory, name="test_ua_github_other")
    assert api_client.get(path).status_code == 403
    assert len(seen) == 3


def test_bad_cdn_and_size_fail_closed(api_client, ua_user_factory, github):
    seen, replies = github
    _login(api_client, ua_user_factory)
    res = api_client.post(API + "/resolve", headers=CSRF, json={"source": BASE + "blob/main/test.svg"})
    path = API + "/files/" + res.json()["files"][0]["ticket"]
    replies.extend([
        (302, {"Location": "https://localhost/TEST"}, b""),
        (200, {"Content-Length": str(transport.FILE_LIMIT + 1)}, b""),
        (206, {"Content-Range": "bytes 0-1/5", "Content-Length": "2"}, b"ok"),
    ])
    assert api_client.get(path).status_code == 502
    assert api_client.get(path).status_code == 413
    assert api_client.get(path, headers={"Range": "bytes=1-2"}).status_code == 502
    assert len(seen) == 3 and seen[0].url.path == "/cli/cli/raw/main/test.svg"


def test_git_token_is_private_even_between_admins(api_client, ua_user_factory, ua_role_factory):
    first = _login(api_client, ua_user_factory)
    issued = api_client.post(API + "/tokens", headers=CSRF).json()
    api_client.cookies.clear()
    assert api_client.get(API + "/tokens", auth=("git", issued["token"])).status_code == 401
    _login(api_client, ua_user_factory, name="test_ua_github_other")
    assert api_client.get(API + "/tokens").json() == []
    assert api_client.post(f"{API}/tokens/{issued['id']}/revoke", headers=CSRF).status_code == 404
    rows = api_client.get(f"/v2/users/{first}/sessions").json()["sessions"]
    assert all(row["id"] != issued["id"] for row in rows)
    api_client.cookies.clear()
    role = ua_role_factory("test_ua_github_role", api_tier="admin")
    _login(api_client, ua_user_factory, role=role, name="test_ua_github_custom")
    assert api_client.get(API + "/tokens").status_code == 200


def test_smart_http_read_only_and_revocation(api_client, ua_user_factory, github):
    seen, replies = github
    _login(api_client, ua_user_factory)
    challenge = api_client.get(GIT + REFS, follow_redirects=False)
    assert challenge.status_code == 401 and challenge.headers["www-authenticate"].startswith("Basic")
    assert api_client.post(API + "/tokens").status_code == 403
    issued = api_client.post(API + "/tokens", headers=CSRF).json()
    auth = ("git", issued["token"])
    assert issued["token"] not in api_client.get(API + "/tokens").text
    for method, path in [("GET", "info/refs?service=git-receive-pack"),
                         ("GET", REFS + "&service=git-upload-pack"), ("POST", "git-receive-pack"),
                         ("POST", "git-upload-pack?x=1")]:
        assert api_client.request(method, GIT + path, auth=auth).is_client_error
    assert not seen
    replies.extend([
        (200, {"Content-Type": "application/x-git-upload-pack-advertisement"}, b"0000"),
        (200, {"Content-Type": "application/x-git-upload-pack-result"}, b"TEST_PACK"),
    ])
    assert api_client.get(GIT + REFS, auth=auth).content == b"0000"
    headers = {"Git-Protocol": "version=2", "Content-Type": "application/x-git-upload-pack-request"}
    res = api_client.post(GIT + "git-upload-pack", auth=auth, headers=headers, content=b"TEST_body")
    assert res.content == b"TEST_PACK"
    assert seen[0].url.query == b"service=git-upload-pack"
    assert seen[1].content == b"TEST_body" and seen[1].headers["git-protocol"] == "version=2"
    assert all("authorization" not in r.headers and "cookie" not in r.headers for r in seen)
    assert api_client.post(f"{API}/tokens/{issued['id']}/revoke", headers=CSRF).status_code == 204
    assert api_client.get(GIT + REFS, auth=auth).status_code == 401
    api_client.cookies.clear()
    assert api_client.get(API + "/tokens", auth=auth).status_code == 401
