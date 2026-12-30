"""API test fixtures: TestClient wiring + API-key helper for v2 tests.

Why this is a per-dir conftest:
- Lane E's v2 routers depend on ``tts_erp_v2.app`` + middleware. We
  construct a TestClient here and parameterize role fixtures.
- Uses FastAPI's TestClient (httpx-backed) — same path as production.

Isolation strategy:
- Each test gets a fresh session via the parent ``db_session`` fixture
  (transactional savepoint, rolled back at teardown).
- All inserts use SQLAlchemy Core ``insert(Table).values(**kwargs)``,
  the canonical parameterized shape.
- An ``autouse`` fixture resets middleware state every test and wipes
  ``TEST_``-prefixed rows only after tracked SQL writes. Cleanup uses
  direct ``db_engine`` so it is OUTSIDE the test savepoint and survives
  committed handler writes. Read-only tests skip the batch entirely.
- The auth middleware's in-process TTL cache + the rate-limit
  shared counter are reset per-test via the same autouse fixture.
"""

from __future__ import annotations

import hashlib
import json
import os

# Ensure tests can find the project root.
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _params_for_key(plaintext: str, role: str, status: str) -> dict:
    return {
        "h": hashlib.sha256(plaintext.encode()).hexdigest(),
        "p": plaintext[:16],
        "n": "TEST_" + role,
        "r": role,
        "s": status,
    }


@pytest.fixture
def release(tmp_path, monkeypatch):
    from tts_erp_v2.api.v2 import frontend_pages

    root = tmp_path / "frontend"
    release_root = root / "TEST_release"
    (release_root / ".vite").mkdir(parents=True)
    (release_root / "assets").mkdir()
    manifest = {
        "src/main.tsx": {
            "file": "assets/main.js",
            "isEntry": True,
            "imports": ["_shared.js"],
            "dynamicImports": ["src/pages/dashboard.tsx"],
            "css": ["assets/main.css"],
        },
        "_shared.js": {
            "file": "assets/shared.js",
            "css": ["assets/shared.css"],
            "assets": ["assets/font.woff2"],
        },
        "src/pages/dashboard.tsx": {"file": "assets/dashboard.js"},
    }
    for name in (
        "main.js",
        "shared.js",
        "dashboard.js",
        "main.css",
        "shared.css",
        "font.woff2",
    ):
        (release_root / "assets" / name).write_text("/* TEST_asset */")
    (root / "release.json").write_text(json.dumps({"releaseId": "TEST_release"}))
    manifest_path = release_root / ".vite/manifest.json"
    manifest_path.write_text(json.dumps(manifest))
    monkeypatch.setattr(frontend_pages, "_FRONTEND_DIR", root)
    monkeypatch.delenv("TTS_ERP_FRONTEND_DEV_ORIGIN", raising=False)
    return root, manifest_path, manifest


@pytest.fixture(autouse=True)
def _selected_api_assets(request):
    """Give the build-free API selection a real, test-only asset manifest."""
    if os.environ.get("TTS_ERP_TEST_SELECTED_NO_BUILD") == "1":
        request.getfixturevalue("release")


_DIRTY_ENGINES: set[int] = set()
_TRACKED_ENGINES: set[int] = set()


def _ensure_cleanup_tracking(db_engine: Engine) -> None:
    key = id(db_engine)
    if key in _TRACKED_ENGINES:
        return

    def mark_dirty(_conn, _cursor, statement, _parameters, _context, _many) -> None:
        if statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "MERGE")):
            _DIRTY_ENGINES.add(key)

    event.listen(db_engine, "before_cursor_execute", mark_dirty)
    _TRACKED_ENGINES.add(key)
    _DIRTY_ENGINES.add(key)


@pytest.fixture(autouse=True)
def _isolate_state(db_engine, monkeypatch):
    """Reset middleware and clean test-owned rows only after SQL writes.

    Order matters: clear the auth cache BEFORE the test body runs (so a
    key inserted in the test body is queried fresh) and AFTER it
    finishes (so subsequent tests don't see cached lookups). The dirty
    listener also catches late fixture writes for the next test's setup.

    Env isolation: reset the env vars this lane cares about so a
    ``monkeypatch.setenv`` from one test can't leak into the next, and
    so the production .env (TTS_ERP_SESSION_SECRET, etc.) doesn't bleed
    behaviour into tests that didn't ask for it. ``monkeypatch.setenv``
    in setup is undone automatically at teardown.
    """
    # Clean rows left by an earlier write, then clear cached middleware
    # state so a freshly-inserted key is queried fresh.
    from tts_erp_v2.middleware import session_auth
    from tts_erp_v2.middleware.auth import clear_cache
    from tts_erp_v2.middleware.rate_limit import reset_shared

    # Browser-login env knobs: defaults test assertions expect (Secure
    # flag off, no NAT prefix). Individual tests may monkeypatch on top.
    monkeypatch.setenv("TTS_ERP_SESSION_SECURE", "0")
    monkeypatch.delenv("TTS_ERP_EXTERNAL_PREFIX", raising=False)
    # Docs Basic Auth is production configuration; API tests that need it set
    # explicit test credentials before constructing their own application.
    monkeypatch.delenv("TTS_ERP_DOCS_USER", raising=False)
    monkeypatch.delenv("TTS_ERP_DOCS_PASSWORD", raising=False)
    # Silence the access log middleware during tests — the api_client
    # fixture builds the full v2 app, which means every TestClient
    # request would otherwise write a structured line to stderr.
    # Tests that explicitly assert on the access log can opt back in
    # per-test (``monkeypatch.setenv('TTS_ERP_ACCESS_LOG', '1')``).
    monkeypatch.setenv("TTS_ERP_ACCESS_LOG", "0")
    # Reset the login throttle too — the conftest's _isolate_state is
    # the only autouse that touches it, and it's per-test state.
    session_auth.reset_login_throttle()

    _ensure_cleanup_tracking(db_engine)
    if id(db_engine) in _DIRTY_ENGINES:
        _wipe_test_rows(db_engine)
    clear_cache()
    reset_shared()
    yield
    # Teardown: clear cached state again and clean rows written by this test.
    clear_cache()
    reset_shared()
    if id(db_engine) in _DIRTY_ENGINES:
        _wipe_test_rows(db_engine)


def _wipe_test_rows(db_engine: Engine) -> None:
    """Keep both isolation boundaries, batching their ordered cleanup commands.

    The statements and predicates match the former individual executes, including
    the FX orphan-snapshot rule. A static PostgreSQL DO block runs them in order
    with one client/server round trip; db_engine.begin() still owns the atomic
    commit/rollback. Do not turn these into sibling data-modifying CTEs: the FX
    snapshot delete must see the preceding rate deletes.
    https://www.postgresql.org/docs/current/sql-do.html
    """
    from sqlalchemy import text as _text

    _ensure_cleanup_tracking(db_engine)
    with db_engine.begin() as conn:
        # All SQL and LIKE patterns are fixed test-fixture literals, not inputs.
        # pi-lens-ignore: python-sql-injection
        conn.execute(
            _text("""
            DO $api_test_cleanup$
            BEGIN
                DELETE FROM procurement.spu_images
                WHERE spu_pk IN (
                    SELECT id FROM commerce.products_spu WHERE spu_id LIKE 'TEST_%'
                ) OR shop_pk IN (
                    SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_%'
                );
                -- TEST-base snapshots cascade to their exchange-rate rows.
                DELETE FROM fx.exchange_rate_snapshots WHERE base_code LIKE 'TEST_%';
                -- Marker rates can belong to a real-base (e.g. USD) snapshot.
                DELETE FROM fx.exchange_rates
                WHERE base_code LIKE 'TEST_%' OR target_code LIKE 'TEST_%';
                -- Preserve the existing orphan rule, including non-TEST bases.
                DELETE FROM fx.exchange_rate_snapshots
                WHERE base_code LIKE 'TEST_%'
                   OR id NOT IN (SELECT DISTINCT snapshot_id FROM fx.exchange_rates);
                DELETE FROM reporting.product_cost_snapshots
                WHERE spu_pk IN (
                    SELECT id FROM commerce.products_spu WHERE spu_id LIKE 'TEST_%'
                );
                DELETE FROM procurement.manual_product_costs
                WHERE spu_pk IN (
                    SELECT id FROM commerce.products_spu WHERE spu_id LIKE 'TEST_%'
                );
                DELETE FROM reporting.focused_spus WHERE spu_id LIKE 'TEST_%';
                -- after_sales 原因告警台账（关联表先删；sends FK 到 shops/spu 是 RESTRICT）
                DELETE FROM after_sales.reason_alert_send_cases
                WHERE send_id IN (
                    SELECT id FROM after_sales.reason_alert_sends
                    WHERE shop_pk IN (
                        SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_%'
                    )
                );
                DELETE FROM after_sales.reason_alert_sends
                WHERE shop_pk IN (
                    SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_%'
                );
                -- after_sales 测试案例（case_lines 先删，cases FK 到 shops 是 RESTRICT）
                DELETE FROM after_sales.case_lines
                WHERE case_id IN (
                    SELECT id FROM after_sales.cases
                    WHERE shop_pk IN (
                        SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_%'
                    )
                );
                DELETE FROM after_sales.cases
                WHERE shop_pk IN (
                    SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_%'
                );
                DELETE FROM commerce.products_spu WHERE spu_id LIKE 'TEST_%';
                -- sales_order_lines 无 shop 外键，须先删；sales_orders FK 到 shops 是 RESTRICT。
                -- 范围只限 after-sales API 测试的前缀：test_fixture_cleanup 故意用
                -- TEST_cleanup_failure_* 订单挡住 shops 删除来证明回滚，不能扩大匹配。
                DELETE FROM commerce.sales_order_lines
                WHERE order_pk IN (
                    SELECT id FROM commerce.sales_orders WHERE order_id LIKE 'TEST_AFTERSALES_%'
                );
                DELETE FROM commerce.sales_orders WHERE order_id LIKE 'TEST_AFTERSALES_%';
                DELETE FROM commerce.shops WHERE shop_id LIKE 'TEST_%';
                DELETE FROM security.api_keys WHERE name LIKE 'TEST_%';
                DELETE FROM integration.credentials WHERE external_account_id LIKE 'TEST_%';
                DELETE FROM integration.sync_issues
                WHERE job_name LIKE 'TEST_%' OR external_id LIKE 'TEST_%';
                DELETE FROM plugin.ad_sync_snapshot_parts WHERE seller_id LIKE 'TEST_%';
                DELETE FROM plugin.ad_sync_runs WHERE seller_id LIKE 'TEST_%';
                DELETE FROM plugin.ad_sync_snapshots WHERE seller_id LIKE 'TEST_%';
                DELETE FROM plugin.ad_daily WHERE seller_id LIKE 'TEST_%';
                DELETE FROM plugin.ad_raw_log WHERE seller_id LIKE 'TEST_%';
                DELETE FROM plugin.plugin_logs WHERE seller_id LIKE 'TEST_%';
                DELETE FROM plugin.buy_assistant_supplier_logs
                WHERE supplier_id IN (
                    SELECT id FROM plugin.buy_assistant_suppliers
                    WHERE shop_name LIKE 'TEST_%'
                );
                DELETE FROM plugin.buy_assistant_suppliers WHERE shop_name LIKE 'TEST_%';
            END
            $api_test_cleanup$;
        """)
        )
    _DIRTY_ENGINES.discard(id(db_engine))


def Base_metadata_api_keys():
    """Return the security.api_keys Table from Lane 0's ORM metadata."""
    from tts_erp_v2.db.base import Base

    return Base.metadata.tables["security.api_keys"]


def _reset_api_client_state(client: TestClient) -> None:
    client.cookies.clear()
    client.auth = None
    client.follow_redirects = True
    client.headers = client._test_default_headers.copy()
    client.app.openapi_schema = None


@pytest.fixture(scope="session")
def _shared_api_client(db_engine) -> Iterator[TestClient]:
    from tts_erp_v2.app import build_app

    app = build_app()
    with TestClient(app) as client:
        client._test_default_headers = client.headers.copy()
        yield client


@pytest.fixture()
def api_client(_shared_api_client: TestClient) -> Iterator[TestClient]:
    _reset_api_client_state(_shared_api_client)
    try:
        yield _shared_api_client
    finally:
        _reset_api_client_state(_shared_api_client)


@pytest.fixture()
def prefixed_client(db_engine, monkeypatch) -> Iterator[TestClient]:
    """TestClient with the app mounted at ``root_path=/tts`` (production shape).

    The external prefix is read once by ``build_app()`` into
    ``FastAPI(root_path=...)``; the auth middleware and handlers derive
    everything from ``scope["root_path"]`` (2026-09-28 convergence — no
    per-request env reads remain). Use this fixture for tests exercising
    the prefixed wire form (``/tts/...``) or prefix-aware redirects.
    """
    from tts_erp_v2.app import build_app

    monkeypatch.setenv("TTS_ERP_EXTERNAL_PREFIX", "/tts")
    app = build_app()
    with TestClient(app) as client:
        yield client


def _make_active(sess, role: str, prefix: str) -> str:
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    plaintext = f"ttserp_{role}_{prefix}"
    p = _params_for_key(plaintext, role, "active")
    # Upsert on key_hash: deterministic TEST_ keys may survive a killed / aborted
    # run (teardown wipe never ran), and a leftover row would otherwise trip the
    # unique index and 401-cascade every later api test in the process. Overwriting
    # the stale row makes the fixture idempotent / self-healing.
    sess.execute(
        pg_insert(Base_metadata_api_keys())
        .values(
            key_hash=p["h"],
            key_prefix=p["p"],
            name=p["n"],
            role=p["r"],
            status=p["s"],
        )
        .on_conflict_do_update(
            index_elements=[Base_metadata_api_keys().c.key_hash],
            set_={
                "key_prefix": p["p"],
                "name": p["n"],
                "role": p["r"],
                "status": p["s"],
            },
        )
    )
    sess.commit()
    return plaintext


def _make_disabled(sess, prefix: str) -> str:
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    plaintext = f"ttserp_disabled_{prefix}"
    p = _params_for_key(plaintext, "admin", "disabled")
    sess.execute(
        pg_insert(Base_metadata_api_keys())
        .values(
            key_hash=p["h"],
            key_prefix=p["p"],
            name="TEST_disabled",
            role="admin",
            status="disabled",
        )
        .on_conflict_do_update(
            index_elements=[Base_metadata_api_keys().c.key_hash],
            set_={
                "key_prefix": p["p"],
                "name": "TEST_disabled",
                "role": "admin",
                "status": "disabled",
            },
        )
    )
    sess.commit()
    return plaintext


def _key_fixture(make):
    """Each test gets a fresh API key, written with a REAL commit.

    The app under test authenticates via its own connections, so the key
    row must be truly committed (the shared ``db_session`` fixture is
    savepoint-rolled-back and therefore invisible to the app). The
    autouse ``_isolate_state`` cleanup wipes TEST_* rows afterwards.
    """

    def _fixture(db_engine) -> Iterator[str]:
        with Session(db_engine) as sess:
            key = make(sess)
        yield key

    return pytest.fixture()(_fixture)


readonly_key = _key_fixture(lambda s: _make_active(s, "readonly", "test_ro_only"))
readwrite_key = _key_fixture(lambda s: _make_active(s, "readwrite", "test_rw_only"))
admin_key = _key_fixture(lambda s: _make_active(s, "admin", "test_admin_only"))
bad_key = _key_fixture(lambda s: _make_disabled(s, "test_disabled_only"))
