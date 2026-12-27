"""TDD tests for GET /v2/llm-context.

The LLM context endpoint is a self-describing system + data dictionary
that LLM agents can fetch to understand the v2 architecture, schema, and
business rules. It must be:

- Authenticated (no anonymous access).
- Readonly (any role can see it; no leakage via role escalation).
- Scoped to the current caller even when the catalog is cached.
- Secrets-free (no Fernet key, no app_secret, no api_key plaintext).
- Helpful: must mention the business domains, the cost priority chain, the
  known pitfalls, and the v2 API surface.
"""

from __future__ import annotations

import re

import pytest

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]


# All of these are real phrases the LLM must see in the output to
# understand the system correctly. Each one encodes a non-obvious
# business rule the user MUST be told.
REQUIRED_PHRASES = [
    # Identity
    "tts-erp",
    "v2",  # matches both "tts-erp v2" and "tts-erp (v2)"
    # Business domains
    "integration",
    "commerce",
    "procurement",
    "fulfillment",
    "after_sales",
    "finance",
    "reporting",
    "security",
    "fx",
    # Cost rules — the core business invariant
    "one effective **purchase price** per SPU",
    "tts_erp_v2.reporting.purchase_cost",
    "the only price source",
    "references and never purchase prices",
    "/v2/reporting/purchase-prices",
    "1688",
    "missing-cost-products",
    "manual-costs",
    # Architecture
    "sync-worker",
    "APScheduler",
    "FastAPI",
    # Auth
    "readonly",
    "readwrite",
    "admin",
    "Authorization",
    # Endpoints — at least the v2 canonical ones
    "/v2/commerce/sales-orders",
    "/v2/commerce/channel-products",
    "/v2/analytics/spu-roi",
    "/v2/reporting/coverage",
    "/v2/reporting/missing-cost-products",
    "/v2/pages/manual-costs",
    "/v2/llm-context",
    # Pitfalls
    "public.*",
    # Versioning
    "1d8ed0d",
]


SECRETS_NEVER = [
    "TTS_ERP_FERNET_KEY=",
    "TIKTOK_APP_SECRET=",
    "MIAOSHOU_COMPANY_SECRET=",
    "ttserp_ro_",
    "ttserp_rw_",
    "ttserp_admin_",
]


# ── /v2/llm-context endpoint tests ───────────────────────────────────


def test_llm_context_no_auth_returns_401(api_client):
    """No key → 401 (matches every other v2 endpoint convention)."""
    r = api_client.get("/v2/llm-context")
    assert r.status_code == 401, r.text


def test_llm_context_bad_key_returns_401(api_client):
    """Invalid key → 401."""
    r = api_client.get(
        "/v2/llm-context",
        headers={"Authorization": "Bearer not-a-real-key"},
    )
    assert r.status_code == 401, r.text


def test_llm_context_readonly_key_succeeds(api_client, readonly_key):
    """The endpoint is readonly; a readonly key must get 200."""
    r = api_client.get(
        "/v2/llm-context",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    assert "text/markdown" in r.headers["content-type"]


def test_llm_context_readwrite_key_succeeds(api_client, readwrite_key):
    """readwrite also works (readwrite >= readonly)."""
    r = api_client.get(
        "/v2/llm-context",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert r.status_code == 200, r.text


def test_llm_context_admin_key_succeeds(api_client, admin_key):
    """admin also works (admin >= readonly)."""
    r = api_client.get(
        "/v2/llm-context",
        headers={"Authorization": f"Bearer {admin_key}"},
    )
    assert r.status_code == 200, r.text


def test_llm_context_markdown_contains_required_business_rules(
    api_client, readonly_key
):
    """The LLM must see every business-critical phrase in the markdown.

    If a maintainer accidentally deletes a section (e.g. the 1688 cost
    prohibition), the LLM agent would silently start using the wrong
    cost source. This test guards against that.
    """
    r = api_client.get(
        "/v2/llm-context",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    body = r.text
    missing = [p for p in REQUIRED_PHRASES if p not in body]
    assert not missing, f"missing required phrases in LLM context: {missing}"


def test_llm_context_markdown_contains_no_secrets(api_client, readonly_key):
    """The LLM context must NEVER contain real secret values.

    It should mention the NAMES of the secrets in the secrets-hygiene
    section, but not the values. This test asserts none of the env-var
    patterns show up in plaintext.
    """
    r = api_client.get(
        "/v2/llm-context",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    body = r.text
    leaked = [s for s in SECRETS_NEVER if s in body]
    assert not leaked, f"LEAKED SECRETS in LLM context: {leaked}"


def test_llm_context_json_format_returns_structured_envelope(api_client, readonly_key):
    """?format=json returns the same content wrapped in a JSON envelope."""
    r = api_client.get(
        "/v2/llm-context?format=json",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    payload = r.json()
    assert payload["schema_version"] == "v2-1"
    assert "sections" in payload
    assert isinstance(payload["sections"], list)
    assert len(payload["sections"]) >= 5
    section_ids = [s["id"] for s in payload["sections"]]
    assert "cost_profit" in section_ids
    assert "pitfalls" in section_ids
    assert "tables_live" in section_ids


def test_llm_context_renders_each_section_once(api_client, readonly_key):
    from tts_erp_v2.analytics.spu_profitability import REPORTING_TIMEZONE
    from tts_erp_v2.reporting.purchase_cost import DEFAULT_PURCHASE_UNIT_COST_CNY

    headers = {"X-API-Key": readonly_key}
    payload = api_client.get("/v2/llm-context?format=json", headers=headers).json()
    markdown = payload["markdown"]
    assert markdown == api_client.get("/v2/llm-context", headers=headers).text
    sections = payload["sections"]
    assert [s["id"] for s in sections] == [
        "overview",
        "schemas_overview",
        "cost_profit",
        "query_patterns",
        "pitfalls",
        "versioning",
        "tables_live",
        "endpoints",
        "business_rules",
        "secrets_hygiene",
    ]
    for section in sections:
        assert markdown.count(section["body"]) == 1
        assert f"[{section['title']}](#{section['id']})" in markdown
        assert f'<a id="{section["id"]}"></a>' in markdown
    assert markdown.count("one effective **purchase price** per SPU") == 1
    assert f"{DEFAULT_PURCHASE_UNIT_COST_CNY} CNY" in markdown
    assert str(REPORTING_TIMEZONE) in markdown
    assert "procurement.manual_product_costs" not in markdown
    assert "commerce.sales_orders" not in markdown


def test_llm_context_routes_match_the_mounted_api(api_client, readonly_key, readwrite_key):
    from tts_erp_v2.access import required_role

    routes = api_client.get("/endpoints").json()["endpoints"]
    mounted = {
        (method, route["path"]) for route in routes for method in route["methods"]
    }
    for key in (readonly_key, readwrite_key):
        payload = api_client.get(
            "/v2/llm-context?format=json", headers={"X-API-Key": key}
        ).json()
        body = next(s["body"] for s in payload["sections"] if s["id"] == "endpoints")
        entries = re.findall(r"^\| ([A-Z]+) \| `([^`]+)` \| (\w+) \|$", body, re.MULTILINE)
        visible = {(method, path) for method, path, _role in entries}
        assert visible <= mounted
        assert ("GET", "/v2/commerce/sales-orders") in visible
        assert ("GET", "/v2/reporting/purchase-prices") in visible
        assert "/v2/db/query/" not in body
        assert "/v2/sync/" not in body
        assert "?shop_id=" not in payload["markdown"]
        if key == readonly_key:
            assert {method for method, _ in visible} == {"GET"}
        else:
            assert ("POST", "/v2/reporting/purchase-prices") in visible
            assert ("POST", "/v2/admin/sync-jobs/{job_name}/trigger") in visible
        for method, path, role in entries:
            expected = required_role(method, path)
            assert role == (expected.value if expected else "exempt")


def test_llm_context_includes_live_table_introspection(api_client, admin_key):
    """The dynamic §9 section must show real, non-sensitive tables to admins."""
    r = api_client.get(
        "/v2/llm-context?format=json",
        headers={"Authorization": f"Bearer {admin_key}"},
    )
    payload = r.json()
    tables_section = next(s for s in payload["sections"] if s["id"] == "tables_live")
    body = tables_section["body"]
    # These tables MUST be present in the live introspection
    # (they're created by the V3 alembic init migration).
    for required in [
        "commerce.sales_orders",
        "procurement.manual_product_costs",
        "fx.exchange_rates",
        "finance.settlement_components",
    ]:
        assert required in body, f"missing live table: {required}"
    assert "security.users" not in body
    assert "integration.credentials" not in body
    assert "security.api_keys" not in body


def test_cached_catalog_is_filtered_for_each_caller(
    api_client, admin_key, readonly_key, monkeypatch
):
    from tts_erp_v2.access import Role, UserCredential, _access
    from tts_erp_v2.api.v2 import llm_context

    loads = 0

    def load(_session):
        nonlocal loads
        loads += 1
        return (
            ("commerce", "shops", 123456),
            ("integration", "TEST_secret", 24),
            ("plugin", "ad_daily", 654321),
            ("security", "roles", 18),
            ("security", "users", 99),
        )

    monkeypatch.setattr(llm_context, "_LLM_SCHEMA_CACHE", None)
    monkeypatch.setattr(llm_context, "_introspect_schemas", load)
    viewer = UserCredential(
        user_id=1,
        username="TEST_viewer",
        display_name="TEST_viewer",
        role=Role.READONLY,
        pages=frozenset({"page:dashboard"}),
    )
    monkeypatch.setattr(
        _access, "authenticate_session_cookie", {"TEST_viewer": viewer}.get
    )

    def read(headers: dict[str, str]) -> str:
        reply = api_client.get("/v2/llm-context?format=json", headers=headers)
        assert reply.status_code == 200
        payload = reply.json()
        body = next(s["body"] for s in payload["sections"] if s["id"] == "tables_live")
        assert body in payload["markdown"]
        assert "security.users" not in reply.text
        assert "TEST_secret" not in reply.text
        if "Cookie" in headers:
            assert "/v2/db/query/" in reply.text
            assert "/v2/pages/manual-costs" not in reply.text
            assert "/v2/analytics/spu-roi" not in reply.text
            assert "security.roles" not in reply.text
        return body

    elevated = {"Authorization": f"Bearer {admin_key}"}
    admin = read(elevated)
    assert "security.roles" in admin and "123,456" in admin
    limited = read({"Cookie": "tts_erp_session=TEST_viewer"})
    assert "commerce.shops" in limited and "plugin.ad_daily" in limited
    assert "security" not in limited and "integration" not in limited
    assert "~rows" not in limited and "123,456" not in limited
    plain = read({"X-API-Key": readonly_key})
    assert "No tables are visible" in plain
    assert "commerce.shops" not in plain and "security.roles" not in plain
    assert read(elevated) == admin
    assert loads == 1


@pytest.mark.parametrize("output", ["md", "json"])
def test_llm_context_cache_header_present(api_client, readonly_key, output):
    """Personalized results must never be shared through HTTP caches."""
    r = api_client.get(
        f"/v2/llm-context?format={output}",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    directives = {p.strip() for p in r.headers["cache-control"].lower().split(",")}
    assert {"private", "no-store", "no-cache"} <= directives
    if output == "md":
        assert r.headers.get("x-llm-context-schema-version") == "v2-1"


def test_llm_context_invalid_format_rejected(api_client, readonly_key):
    """?format=anything-other-than-md|json → 422 (validation error)."""
    r = api_client.get(
        "/v2/llm-context?format=xml",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 422, r.text


def test_llm_context_json_envelope_no_secrets_either(api_client, readonly_key):
    """The JSON envelope (not just markdown) must also be secrets-free."""
    r = api_client.get(
        "/v2/llm-context?format=json",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    body = r.text
    leaked = [s for s in SECRETS_NEVER if s in body]
    assert not leaked, f"LEAKED SECRETS in JSON envelope: {leaked}"


def test_llm_context_section_count_at_least_eight(api_client, readonly_key):
    """We have 10 hand-curated sections; require >= 8 to catch silent
    section-deletion bugs."""
    r = api_client.get(
        "/v2/llm-context?format=json",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    payload = r.json()
    assert len(payload["sections"]) >= 8


def test_llm_context_schema_cache_does_not_keep_failure_stub(
    api_client, admin_key, monkeypatch
):
    from tts_erp_v2.api.v2 import llm_context

    attempts = 0

    def load(_session):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("TEST_private_database_detail")
        return (("commerce", "shops", 100),)

    monkeypatch.setattr(llm_context, "_LLM_SCHEMA_CACHE", None)
    monkeypatch.setattr(llm_context, "_introspect_schemas", load)
    headers = {"Authorization": f"Bearer {admin_key}"}
    first = api_client.get("/v2/llm-context", headers=headers)
    assert first.status_code == 200
    assert "temporarily unavailable" in first.text
    assert "TEST_private_database_detail" not in first.text
    assert "RuntimeError" not in first.text
    second = api_client.get("/v2/llm-context", headers=headers)
    assert "commerce.shops" in second.text


def test_llm_context_dynamic_schema_cache_expires_after_ttl(
    api_client, readonly_key, db_engine, monkeypatch
):
    from sqlalchemy import event

    from tts_erp_v2.api.v2 import llm_context

    now = [1000.0]
    monkeypatch.setattr(llm_context, "monotonic", lambda: now[0], raising=False)
    monkeypatch.setattr(llm_context, "_LLM_SCHEMA_CACHE", None, raising=False)
    introspection_queries = 0

    def capture_query(_conn, _cursor, statement, _params, _context, _executemany):
        nonlocal introspection_queries
        if "pg_stat_user_tables" in statement:
            introspection_queries += 1

    event.listen(db_engine, "before_cursor_execute", capture_query)
    try:
        headers = {"Authorization": f"Bearer {readonly_key}"}
        for _ in range(2):
            r = api_client.get("/v2/llm-context", headers=headers)
            assert r.status_code == 200, r.text
        assert introspection_queries == 1
        now[0] += 61
        r = api_client.get("/v2/llm-context", headers=headers)
        assert r.status_code == 200, r.text
    finally:
        event.remove(db_engine, "before_cursor_execute", capture_query)

    assert introspection_queries == 2
