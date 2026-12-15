from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tts_erp_v2.publishing.daily import shop_video as sv

from .test_api import client
from .test_inventory_scope import ACTOR
from .test_submit_boundary import prepared

pytestmark = pytest.mark.domain_publishing
MARK = "#tkd" + "a" * 32
VIDEO = {"id": "7123456789012345678", "title": "TEST " + MARK, "username": "@One",
         "video_post_time": "2026-12-15 13:00:00"}


def page(rows, token=""):
    return SimpleNamespace(payload={"code": 0, "data": {"videos": rows, "next_page_token": token,
                                                       "latest_available_date": "2026-12-15"}})


def lookup(*pages):
    api = Mock()
    api.get.side_effect = pages
    result = sv.scan(api, "TEST_token", "TEST_cipher", date(2026, 12, 15), "one", MARK)
    return api, result


def test_paginated():
    api, result = lookup(page([dict(VIDEO, username="other")], "TEST_next"), page([VIDEO]))
    assert result["candidateId"] == VIDEO["id"]
    assert result["state"] == "candidate" and "TEST" not in str(result)
    first, second = api.get.call_args_list
    assert first.kwargs["path"] == "/analytics/202605/shop_videos/performance"
    assert first.kwargs["extra_params"]["shop_cipher"] == "TEST_cipher"
    assert second.kwargs["extra_params"] == {**first.kwargs["extra_params"], "page_token": "TEST_next"}


@pytest.mark.parametrize("pages", [
    [page([VIDEO], "a"), page([dict(VIDEO, id="222")])],
    [page([VIDEO], "a"), page([], "a")],
    [page([dict(VIDEO, title=MARK + "_bad")])],
    [page([dict(VIDEO, title=MARK + " " + MARK)])],
    [page([dict(VIDEO, username="other")])],
    [page([dict(VIDEO, id="not-an-id")])],
    [page([])],
])
def test_not_unique(pages):
    assert not lookup(*pages)[1].get("candidateId")


def test_scope_and_read_only(db_session, scope, monkeypatch):
    db = db_session
    _, _, task = prepared(db)
    task.publish_status = "unknown"
    db.flush()
    api = client(db, key_hash=ACTOR.removeprefix("key:"))
    url = f"/v2/daily-video/days/{task.batch_id}/shops/{task.shop_pk}/items/{task.snapshot['publicationKey']}/shop-video"
    from tts_erp_v2.access._policy import Role, required_role

    assert required_role("GET", url) == Role.READWRITE
    assert client(db, key_hash=ACTOR.removeprefix("key:"), role="readonly").get(url).status_code == 403
    load = Mock()
    monkeypatch.setattr(sv.products_api, "_load_tiktok_credentials", load)
    assert api.get(url.replace("97121/", "97122/")).status_code == 404
    assert api.get(url).json()["state"] == "not_authorized"
    load.assert_not_called()
    monkeypatch.setattr(sv, "scope_status", lambda *_: "granted")
    load.return_value = SimpleNamespace(access_token="TEST_secret", shop_cipher="TEST_cipher", granted_scopes=[])
    assert api.get(url).json()["state"] == "missing_scope"
    load.return_value.granted_scopes = [sv.SCOPE]
    upstream = Mock()
    upstream.get.return_value = page([dict(VIDEO, username=task.snapshot["expectedAccount"])])
    monkeypatch.setattr(sv.products_api, "_build_default_client", lambda *_: upstream)
    response = api.get(url)
    assert response.json()["candidateId"] == VIDEO["id"] and "TEST_secret" not in response.text
    assert task.publish_status == "unknown" and task.platform_video_id is None
    upstream.get.return_value = SimpleNamespace(payload={"code": 105005, "message": "TEST_secret"})
    assert api.get(url).json() == {"state": "missing_scope"}
    upstream.get.side_effect = sv.AuthenticationError("TEST_secret")
    assert api.get(url).json() == {"state": "auth_rejected"}
    scope.enabled = False
    db.flush()
    assert api.get(url).status_code == 403
    assert upstream.get.call_count == 3


def test_grant_metadata(db_session, scope):
    from sqlalchemy import text

    from tts_erp_v2.db.models.integration import Credentials, TikTokAppCredential

    db = db_session
    cred = Credentials(provider="tiktok", external_account_id="TEST_inv1", service_id="TEST_svc",
                       ciphertext=b"TEST_invalid", granted_scopes=["other"], extra={"app_revision": 1})
    app = TikTokAppCredential(shop_pk=97121, service_id="TEST_svc", app_key="TEST_app",
                              app_secret_ciphertext=b"TEST_invalid")
    db.add_all([cred, app])
    db.flush()
    db.execute(text("UPDATE commerce.shops SET service_id='TEST_svc', credential_id=:cred WHERE id=97121"),
               {"cred": cred.id})
    assert sv.scope_status(db, 97121) == "missing_scope"
    cred.granted_scopes = [sv.SCOPE]
    db.flush()
    assert sv.scope_status(db, 97121) == "granted"
    app.revision = 2
    db.flush()
    assert sv.scope_status(db, 97121) == "not_authorized"


def test_shop_signed_request(monkeypatch):
    import json
    from urllib.parse import parse_qs, urlsplit

    from tts_erp_v2.proxy.tts_shop.client import TiktokShopClient

    connection = Mock()
    response = connection.return_value.getresponse.return_value
    response.status = 200
    response.read.return_value = json.dumps(page([VIDEO]).payload).encode()
    monkeypatch.setattr("http.client.HTTPSConnection", connection)
    api = TiktokShopClient(app_key="TEST_app", app_secret="TEST_signing")
    result = sv.scan(api, "TEST_token", "TEST_cipher", date(2026, 12, 15), "one", MARK)
    assert result["candidateId"] == VIDEO["id"]
    call = connection.return_value.request.call_args
    method, target = call.args
    query = parse_qs(urlsplit(target).query)
    assert method == "GET" and query["sign"] and query["shop_cipher"] == ["TEST_cipher"]
    assert "TEST_token" not in target and "TEST_token" in call.kwargs["headers"].values()
