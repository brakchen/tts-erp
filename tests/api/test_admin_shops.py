"""Tests for the manual shop-registration admin endpoints.

Pins the contract for ``POST /v2/admin/shops/register`` and
Shop registration and metadata (legacy candidate endpoint retired):

  - admin/readwrite registers a plugin-only shop into ``commerce.shops``
    with ``credential_id = NULL`` and unknown upstream ``status`` — the row
    exists purely for query association (spu-roi shop filter), NOT for
    sync scheduling
  - registration is idempotent: re-registering returns the existing row
    with ``created=false`` and only backfills still-NULL display fields
    (never touches ``credential_id`` / ``status``)
  - ``shop_id`` must be a numeric TikTok shop id; ``TEST_``/``MOCK_``
    prefixes are rejected (they must never become registered shops)
  - a registered-but-credential-less shop is NOT enumerated by the sync
    worker; adding a credential flips it into the API-sync set
    (the plugin → API upgrade path)
    plugin data that have no ``commerce.shops`` row
  - role matrix: readwrite+; readonly → 403, anonymous → 401
"""

from __future__ import annotations

import pytest
from sqlalchemy import delete, select, text

from tts_erp_v2.db.models.commerce import ChannelAccount

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]

# Numeric pseudo shop ids (registration rejects TEST_/MOCK_ prefixes, so
# tests use real-shaped numeric ids and clean up by exact match).
SHOP_A = "8800000000000000001"
SHOP_B = "8800000000000000002"
SHOP_IDS = (SHOP_A, SHOP_B)
SERVICE_A = "TEST_ADMIN_SERVICE_123"
SERVICE_B = "TEST_ADMIN_SERVICE_456"


@pytest.fixture(autouse=True)
def _cleanup_registered_shops(db_engine):
    """Delete shops rows + plugin-source rows created by these tests.

    Handlers commit inside the request, so the shared ``db_session``
    savepoint rollback does NOT cover them — wipe by exact id.
    """
    yield
    with db_engine.begin() as conn:
        conn.execute(delete(ChannelAccount).where(ChannelAccount.shop_id.in_(SHOP_IDS)))
        conn.execute(
            text("DELETE FROM plugin.ad_daily WHERE seller_id IN (:a, :b)").bindparams(
                a=SHOP_A, b=SHOP_B
            )
        )
        conn.execute(
            text(
                "DELETE FROM integration.tiktok_app_credentials "
                "WHERE service_id IN (:a, :b)"
            ).bindparams(a=SERVICE_A, b=SERVICE_B)
        )


def _register(api_client, key, **overrides):
    body = {"platform": "tiktok", "shop_id": SHOP_A}
    body.update(overrides)
    return api_client.post(
        "/v2/admin/shops/register",
        headers={"Authorization": f"Bearer {key}"},
        json=body,
    )


# ─── POST /v2/admin/shops/register ─────────────────────────────────────


def test_register_creates_plugin_only_shop(api_client, admin_key, db_engine):
    r = _register(
        api_client,
        admin_key,
        account_name="Bridge nook 2",
        region="VN",
        opened_date="2026-06-01",
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["created"] is True
    shop = body["shop"]
    assert shop["shop_id"] == SHOP_A
    assert shop["platform"] == "tiktok"
    assert shop["account_name"] == "Bridge nook 2"
    assert shop["region"] == "VN"
    assert shop["opened_date"] == "2026-06-01"
    assert shop["status"] is None  # 手工补录不伪造上游经营状态
    assert shop["auth_state"] == "unauthorized"
    assert shop["credential_id"] is None

    from sqlalchemy.orm import Session

    with db_engine.connect() as conn:
        row = (
            Session(bind=conn)
            .execute(
                select(ChannelAccount).where(
                    ChannelAccount.platform == "tiktok",
                    ChannelAccount.shop_id == SHOP_A,
                )
            )
            .scalar_one()
        )
    assert row.credential_id is None
    assert row.status is None
    assert str(row.opened_date) == "2026-06-01"


def test_register_with_service_app_pair_is_atomic(api_client, admin_key):
    r = _register(
        api_client,
        admin_key,
        shop_id=SHOP_B,
        service_id=SERVICE_B,
        app_key="TEST_ADMIN_APP_KEY_456",
        app_secret="TEST_ADMIN_APP_SECRET_456",
    )
    assert r.status_code == 200, r.text
    shop = r.json()["shop"]
    assert shop["service_id"] == SERVICE_B
    assert shop["app_credentials_configured"] is True
    assert shop["credential_id"] is None


def test_register_is_idempotent_and_backfills_null_fields(api_client, admin_key):
    r1 = _register(api_client, admin_key, account_name="Shop A")
    assert r1.status_code == 200 and r1.json()["created"] is True

    # Second call: different display fields — created=false, existing
    # account_name NOT overwritten (only NULL fields get backfilled),
    # opened_date (was NULL) gets filled.
    r2 = _register(
        api_client,
        admin_key,
        account_name="Renamed Shop",
        opened_date="2026-06-01",
    )
    assert r2.status_code == 200, r2.text
    body = r2.json()
    assert body["created"] is False
    assert body["shop"]["account_name"] == "Shop A"  # not clobbered
    assert body["shop"]["opened_date"] == "2026-06-01"  # backfilled


def test_register_never_clobbers_credential_link(api_client, admin_key, db_engine):
    """An existing API shop (credential_id set, status='active') must
    survive a register call untouched — only NULL display fields may be
    backfilled."""
    from tts_erp_v2.proxy.token_service import upsert_credentials

    with db_engine.begin() as conn:
        from sqlalchemy.orm import Session

        sess = Session(bind=conn)
        cred = upsert_credentials(
            sess,
            provider="tiktok",
            external_account_id=SHOP_A,
            plaintext_access_token="tok",
            plaintext_refresh_token="rtok",
            plaintext_shop_cipher="cipher",
        )
        sess.flush()
        assert cred is not None
        cred_id = cred.id
        conn.execute(
            text(
                "INSERT INTO commerce.shops "
                "(platform, shop_id, account_name, status, credential_id) "
                "VALUES ('tiktok', :sid, 'API Shop', 'active', :cid)"
            ).bindparams(sid=SHOP_A, cid=cred_id)
        )
    try:
        r = _register(api_client, admin_key, account_name="X")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["created"] is False
        shop = body["shop"]
        assert shop["credential_id"] == cred_id  # untouched
        assert shop["status"] == "active"  # untouched
        assert shop["account_name"] == "API Shop"  # untouched
    finally:
        with db_engine.begin() as conn:
            conn.execute(
                text(
                    "DELETE FROM integration.credentials "
                    "WHERE external_account_id = :sid"
                ).bindparams(sid=SHOP_A)
            )


def test_register_rejects_non_numeric_and_test_prefixes(api_client, admin_key):
    for bad in ("TEST_SHOP_1", "MOCK_SHOP", "abc123", "", "12 34"):
        r = _register(api_client, admin_key, shop_id=bad)
        assert r.status_code == 422, (
            f"shop_id={bad!r} should be 422, got {r.status_code}: {r.text}"
        )


def test_register_rejects_unknown_platform(api_client, admin_key):
    r = _register(api_client, admin_key, platform="shopee")
    assert r.status_code == 422, r.text


def test_register_role_matrix(api_client, readwrite_key, readonly_key):
    """readwrite 可注册（2026-09-11 用户拍板，不再要求 admin）；readonly → 403。"""
    r = _register(api_client, readwrite_key, shop_id=SHOP_B)
    assert r.status_code == 200, r.text
    assert r.json()["shop"]["shop_id"] == SHOP_B

    r = _register(api_client, readonly_key)
    assert r.status_code == 403, (
        f"readonly should be 403, got {r.status_code}: {r.text}"
    )


def test_register_app_credentials_allow_readwrite(api_client, readwrite_key):
    """App Key/Secret 保存 readwrite 即可（2026-09-29 用户拍板，不再要求 admin）。"""
    r = _register(
        api_client,
        readwrite_key,
        shop_id=SHOP_B,
        service_id=SERVICE_B,
        app_key="TEST_ADMIN_APP_KEY_456",
        app_secret="TEST_ADMIN_APP_SECRET_456",
    )
    assert r.status_code == 200, r.text
    shop = r.json()["shop"]
    assert shop["service_id"] == SERVICE_B
    assert shop["app_credentials_configured"] is True
    assert "app_secret" not in r.text


def test_register_anonymous_is_401(api_client):
    r = api_client.post(
        "/v2/admin/shops/register",
        json={"platform": "tiktok", "shop_id": SHOP_A},
    )
    assert r.status_code == 401


def test_registered_shop_not_synced_until_credential(api_client, admin_key):
    """A registered plugin-only shop must NOT be picked up by the sync
    worker (no credential); once a credential exists it joins the
    API-sync fan-out — the plugin → API upgrade path."""
    from tts_erp_v2.sync_worker.shops import _enumerate_tiktok_shops

    r = _register(api_client, admin_key)
    assert r.status_code == 200

    from tts_erp_v2.db.base import get_session_factory

    sess = get_session_factory()()
    try:
        shops = _enumerate_tiktok_shops(sess)
        assert SHOP_A not in shops
    finally:
        sess.close()


# ─── PATCH /v2/admin/shops/{shop_pk} ─────────────────────────────────


def _patch(api_client, key, shop_pk, **fields):
    return api_client.patch(
        f"/v2/admin/shops/{shop_pk}",
        headers={"Authorization": f"Bearer {key}"},
        json=fields,
    )


def test_update_shop_metadata_full(api_client, admin_key, db_engine):
    """PATCH 维护开店日期和本店 App，保留首次采集的名称与区域。"""
    r = _register(api_client, admin_key, account_name="Old Name", region="VN")
    assert r.status_code == 200
    pk = r.json()["shop"]["id"]

    r = _patch(
        api_client,
        admin_key,
        pk,
        opened_date="2026-09-01",
        service_id=SERVICE_A,
        app_key="TEST_ADMIN_APP_KEY_123",
        app_secret="TEST_ADMIN_APP_SECRET_123",
    )
    assert r.status_code == 200, r.text
    assert "TEST_ADMIN_APP_SECRET_123" not in r.text
    shop = r.json()["shop"]
    assert shop["id"] == pk
    assert shop["account_name"] == "Old Name"
    assert shop["region"] == "VN"
    assert shop["opened_date"] == "2026-09-01"
    assert shop["service_id"] == SERVICE_A
    assert shop["app_credentials_configured"] is True
    with db_engine.connect() as conn:
        persisted = conn.execute(
            text(
                "SELECT app_key, app_secret_ciphertext "
                "FROM integration.tiktok_app_credentials "
                "WHERE shop_pk = :shop_pk AND service_id = :service_id"
            ),
            {"shop_pk": pk, "service_id": SERVICE_A},
        ).one()
    assert persisted.app_key == "TEST_ADMIN_APP_KEY_123"
    assert persisted.app_secret_ciphertext != b"TEST_ADMIN_APP_SECRET_123"


def test_update_shop_partial_keeps_existing(api_client, admin_key):
    """缺省字段保持原值；显式 null 可以清空人工开店日期。"""
    r = _register(
        api_client,
        admin_key,
        account_name="Keep Me",
        region="VN",
        opened_date="2026-06-01",
    )
    assert r.status_code == 200
    pk = r.json()["shop"]["id"]

    r = _patch(api_client, admin_key, pk)
    assert r.status_code == 200, r.text
    shop = r.json()["shop"]
    assert shop["region"] == "VN"
    assert shop["account_name"] == "Keep Me"  # 未被清掉
    assert shop["opened_date"] == "2026-06-01"  # 未被清掉
    cleared = _patch(api_client, admin_key, pk, opened_date=None)
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["shop"]["opened_date"] is None


def test_update_shop_alias_is_separate_from_synced_name_and_searchable(
    api_client, admin_key, readwrite_key,
):
    created = _register(api_client, admin_key, account_name="TEST_official_name")
    pk = created.json()["shop"]["id"]

    updated = _patch(api_client, readwrite_key, pk, shop_alias="  TEST_local_alias  ")
    assert updated.status_code == 200, updated.text
    assert updated.json()["shop"]["shop_alias"] == "TEST_local_alias"
    assert updated.json()["shop"]["account_name"] == "TEST_official_name"

    detail = api_client.get(
        f"/v2/commerce/channel-accounts/{pk}?view=management",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["shop_alias"] == "TEST_local_alias"
    listed = api_client.get(
        "/v2/commerce/channel-accounts?view=management&q=TEST_local_alias",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert listed.status_code == 200, listed.text
    assert any(
        row["id"] == pk and row["shop_alias"] == "TEST_local_alias"
        for row in listed.json()
    )

    unchanged = _patch(api_client, readwrite_key, pk, opened_date="2026-09-01")
    assert unchanged.json()["shop"]["shop_alias"] == "TEST_local_alias"
    cleared = _patch(api_client, readwrite_key, pk, shop_alias="   ")
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["shop"]["shop_alias"] is None
    assert cleared.json()["shop"]["account_name"] == "TEST_official_name"


def test_update_shop_alias_rejects_too_long_value(api_client, admin_key):
    pk = _register(api_client, admin_key).json()["shop"]["id"]
    rejected = _patch(api_client, admin_key, pk, shop_alias="x" * 201)
    assert rejected.status_code == 422, rejected.text
    detail = api_client.get(
        f"/v2/commerce/channel-accounts/{pk}?view=management",
        headers={"Authorization": f"Bearer {admin_key}"},
    )
    assert detail.json()["shop_alias"] is None


def test_update_shop_never_touches_credential_or_status(api_client, admin_key):
    """PATCH 只动元信息；credential_id / status 不在可改面内。"""
    r = _register(api_client, admin_key)
    pk = r.json()["shop"]["id"]

    r = _patch(api_client, admin_key, pk, opened_date="2026-10-01")
    assert r.status_code == 200, r.text
    shop = r.json()["shop"]
    assert shop["credential_id"] is None
    assert shop["status"] is None


@pytest.mark.parametrize("field,value", [("account_name", "TEST_renamed"), ("region", "TH")])
def test_update_shop_rejects_immutable_metadata(api_client, admin_key, field, value):
    created = _register(api_client, admin_key, account_name="TEST_original", region="VN")
    pk = created.json()["shop"]["id"]
    result = _patch(api_client, admin_key, pk, **{field: value})
    assert result.status_code == 422, result.text
    read = api_client.get(
        f"/v2/commerce/channel-accounts/{pk}?view=management",
        headers={"Authorization": f"Bearer {admin_key}"},
    )
    assert read.status_code == 200, read.text
    assert read.json()["account_name"] == "TEST_original"
    assert read.json()["region"] == "VN"


def test_update_app_credentials_allow_readwrite(api_client, admin_key, readwrite_key):
    """PATCH 配置 App pair readwrite 即可（2026-09-29 用户拍板）。"""
    r = _register(api_client, admin_key, shop_id=SHOP_B)
    pk = r.json()["shop"]["id"]
    r = _patch(
        api_client,
        readwrite_key,
        pk,
        service_id=SERVICE_B,
        app_key="TEST_ADMIN_APP_KEY_456",
        app_secret="TEST_ADMIN_APP_SECRET_456",
    )
    assert r.status_code == 200, r.text
    assert r.json()["shop"]["app_credentials_configured"] is True


def test_update_service_id_requires_resolvable_app_pair(api_client, admin_key):
    r = _register(api_client, admin_key, shop_id=SHOP_B)
    pk = r.json()["shop"]["id"]
    r = _patch(api_client, admin_key, pk, service_id=SERVICE_B)
    assert r.status_code == 409, r.text
    assert "configure this shop" in r.json()["detail"]


def test_update_app_key_secret_must_be_submitted_together(api_client, admin_key):
    r = _register(api_client, admin_key, shop_id=SHOP_B)
    pk = r.json()["shop"]["id"]
    r = _patch(
        api_client,
        admin_key,
        pk,
        service_id=SERVICE_B,
        app_key="TEST_ADMIN_APP_KEY_456",
    )
    assert r.status_code == 422, r.text


def test_update_invalid_app_secret_is_never_echoed(api_client, admin_key):
    r = _register(api_client, admin_key, shop_id=SHOP_B)
    pk = r.json()["shop"]["id"]
    invalid_secret = "S" * 513
    r = _patch(
        api_client,
        admin_key,
        pk,
        service_id=SERVICE_B,
        app_key="TEST_ADMIN_APP_KEY_456",
        app_secret=invalid_secret,
    )
    assert r.status_code == 422, r.text
    assert invalid_secret not in r.text
    assert "app_secret length is invalid" in r.text


def test_update_shop_not_found(api_client, admin_key):
    r = _patch(api_client, admin_key, 999999999, opened_date="2026-10-01")
    assert r.status_code == 404, r.text


def test_update_shop_role_matrix(api_client, admin_key, readwrite_key, readonly_key):
    r = _register(api_client, admin_key, shop_id=SHOP_B)
    pk = r.json()["shop"]["id"]

    r = _patch(api_client, readwrite_key, pk, opened_date="2026-10-01")
    assert r.status_code == 200, r.text
    assert r.json()["shop"]["opened_date"] == "2026-10-01"

    r = _patch(api_client, readonly_key, pk, opened_date="2026-10-02")
    assert r.status_code == 403, (
        f"readonly should be 403, got {r.status_code}: {r.text}"
    )


def test_update_shop_anonymous_is_401(api_client, admin_key):
    r = _register(api_client, admin_key)
    pk = r.json()["shop"]["id"]
    r = api_client.patch(f"/v2/admin/shops/{pk}", json={"opened_date": "2026-10-01"})
    assert r.status_code == 401


def test_channel_accounts_exposes_service_id(api_client, admin_key, readonly_key):
    """channel-accounts 读面返回 service_id（shops 页编辑/授权链接依赖它）。"""
    r = _register(api_client, admin_key)
    pk = r.json()["shop"]["id"]
    r = _patch(
        api_client,
        admin_key,
        pk,
        service_id=SERVICE_B,
        app_key="TEST_ADMIN_APP_KEY_456",
        app_secret="TEST_ADMIN_APP_SECRET_456",
    )
    assert r.status_code == 200

    r = api_client.get(
        "/v2/commerce/channel-accounts?view=management",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    rows = {row["shop_id"]: row for row in r.json()}
    assert rows[SHOP_A]["service_id"] == SERVICE_B
    assert rows[SHOP_A]["app_credentials_configured"] is True


# ─── channel-accounts read surface ─────────────────────────────────────


def test_channel_accounts_exposes_opened_date(api_client, admin_key, readonly_key):
    _register(api_client, admin_key, opened_date="2026-06-01")
    r = api_client.get(
        "/v2/commerce/channel-accounts?view=management",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    rows = {row["shop_id"]: row for row in r.json()}
    assert SHOP_A in rows
    assert rows[SHOP_A]["opened_date"] == "2026-06-01"
    assert rows[SHOP_A]["credential_id"] is None  # 插件店铺，无 API 凭证


def _login_p2_shop_operator(api_client, ua_user_factory) -> None:
    user = ua_user_factory("test_ua_p2_shop", roles=("operator",))
    result = api_client.post(
        "/v2/auth/login", json={"username": user.username, "password": user.password},
    )
    assert result.status_code == 200


@pytest.mark.parametrize("method", ["POST", "PATCH"])
@pytest.mark.parametrize("header", [None, "wrong"])
def test_cookie_shop_write_requires_csrf_even_with_bearer(
    api_client, admin_key, ua_user_factory, method: str, header: str | None,
) -> None:
    pk = None
    if method == "PATCH":
        created = _register(api_client, admin_key, account_name="TEST_original", opened_date="2026-06-01")
        pk = created.json()["shop"]["id"]
    _login_p2_shop_operator(api_client, ua_user_factory)
    headers = {"Authorization": f"Bearer {admin_key}"}
    if header is not None:
        headers["X-Requested-With"] = header
    if method == "POST":
        response = api_client.post(
            "/v2/admin/shops/register", headers=headers,
            json={"shop_id": SHOP_A, "account_name": "TEST_changed"},
        )
    else:
        response = api_client.patch(
            f"/v2/admin/shops/{pk}", headers=headers, json={"opened_date": "2026-10-01"},
        )
    assert response.status_code == 403
    assert "X-Requested-With" in response.json()["detail"]
    if pk is not None:
        row = api_client.get(f"/v2/commerce/channel-accounts/{pk}?view=management").json()
        assert row["account_name"] == "TEST_original"
        assert row["opened_date"] == "2026-06-01"
    else:
        rows = api_client.get("/v2/commerce/channel-accounts?view=management&platform=tiktok&limit=500").json()
        assert all(row["shop_id"] != SHOP_A for row in rows)


def test_cookie_readwrite_keeps_app_pair_and_metadata_writes(
    api_client, ua_user_factory,
) -> None:
    _login_p2_shop_operator(api_client, ua_user_factory)
    headers = {"x-requested-with": "tts-erp"}
    result = api_client.post(
        "/v2/admin/shops/register", headers=headers,
        json={"shop_id": SHOP_A, "account_name": "TEST_registered", "service_id": SERVICE_A,
              "app_key": "TEST_ADMIN_APP_KEY_123", "app_secret": "TEST_ADMIN_APP_SECRET_123"},
    )
    assert result.status_code == 200
    row = result.json()["shop"]
    assert row["app_credentials_configured"] is True
    assert "TEST_ADMIN_APP_SECRET_123" not in result.text
    updated = api_client.patch(
        f"/v2/admin/shops/{row['id']}", headers=headers, json={"opened_date": "2026-10-01"},
    )
    assert updated.status_code == 200
    read = api_client.get(f"/v2/commerce/channel-accounts/{row['id']}?view=management")
    assert read.status_code == 200
    assert read.json()["account_name"] == "TEST_registered"
    assert read.json()["opened_date"] == "2026-10-01"
