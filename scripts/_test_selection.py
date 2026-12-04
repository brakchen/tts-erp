"""Build a test selection from an explicit, synchronized Git comparison."""

from __future__ import annotations

import argparse
import json
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE_PREFIX = "frontend/src/pages/"
PAGE_TEST_FILTERS = {"digital-humans": "src/pages/media-assets/workflows.test.tsx"}
COMPONENTS = "tests/frontend/test_components.py"
PACKAGER = "tests/frontend/test_build_package.py"
SOURCE_CONTRACTS = "tests/frontend/test_source_contracts.py"
STYLE_TOKENS = "tests/frontend/test_style_tokens.py"
SELECTOR_TESTS = "tests/scripts/test_test_selection.py"
PLUGIN_METADATA_TEST = "tests/scripts/test_plugin_metadata.py"
PLUGIN_CONTRACT_TESTS = (
    "tests/api/test_cross_repo_plugin_contract.py",
    "tests/api/test_analytics_dumps_v4.py",
    "tests/api/test_analytics_v2_contract.py",
    "tests/api/test_analytics_v2_errors.py",
    "tests/api/test_analytics_coverage.py",
    "tests/api/test_cors.py",
    "tests/api/test_campaign_snapshot.py",
    "tests/api/test_order_sync_contract.py",
    "tests/api/test_monitor_telemetry.py",
    "tests/api/test_monitor_health_wiring.py",
    "tests/api/test_intercept_sync.py",
    "tests/api/test_intercept_configs.py",
    "tests/plugin",
)
# Exact gitlinks only: an unknown collector or a tracked file inside plugins/
# must still reach the broad fallback. Collector tests run in their own repos.
PLUGIN_POINTERS = frozenset(
    {
        "plugins/ads-data-sync",
        "plugins/order-data-sync",
        "plugins/miaoshou-order-capture",
        "plugins/monitor",
        "plugins/tts-request-intercept",
        "plugins/supplier_tag",
        "plugins/buy-assistant",
    }
)
SHIPMENT_STUB_PATHS = frozenset(
    {
        "tts_erp_v2/jobs/tiktok/shipment_stubs.py",
        "scripts/oneoff_backfill_shipment_stubs.py",
    }
)
SHIPMENT_STUB_TESTS = (
    "tests/jobs_tiktok",
    "tests/analytics",
    "tests/api/test_spu_roi_api.py",
    "tests/api/test_spu_roi_evidence.py",
    "tests/api/test_spu_roi_query_efficiency.py",
    "tests/sync_worker/test_transaction_boundaries.py",
)
ZABBIX_TEMPLATE = "docs/plugins/monitor/zabbix-monitor.yaml"
ZABBIX_CHECK = "tests/scripts/test_zabbix_monitor_template.py"
PROTOTYPE_CHECK = "tests/scripts/test_prototype_assets.py"
PROTOTYPE_PREFIX = "prd/prototypes/"
SHOP_NAME_HELPER = "frontend/src/shared/shop-name.ts"
SHOP_NAME_TEST = "frontend/src/shared/shop-name.test.ts"
SHOP_NAME_PAGES = (
    "dashboard",
    "manual-costs",
    "shops",
    "spu-profit-deterioration",
    "spu-profitability",
    "sync-jobs",
)
# Audited against the shop-alias-display candidate f6f3e38b. Keep exact source
# files: a new importer must widen selection until its coverage is registered.
SHOP_NAME_CONSUMERS = frozenset(
    {
        SHOP_NAME_HELPER,
        SHOP_NAME_TEST,
        "frontend/src/pages/dashboard/index.tsx",
        "frontend/src/pages/manual-costs/contracts.ts",
        "frontend/src/pages/manual-costs/index.tsx",
        "frontend/src/pages/shops/ShopForm.tsx",
        "frontend/src/pages/shops/index.tsx",
        "frontend/src/pages/spu-profit-deterioration/contracts.ts",
        "frontend/src/pages/spu-profit-deterioration/index.tsx",
        "frontend/src/pages/spu-profitability/contracts.ts",
        "frontend/src/pages/spu-profitability/index.tsx",
        "frontend/src/pages/sync-jobs/contracts.ts",
        "frontend/src/pages/sync-jobs/index.tsx",
    }
)
SCHEDULER = "tts_erp_v2/sync_worker/scheduler.py"
SCHEDULER_TESTS = (
    "tests/sync_worker",
    "tests/api/test_admin_shops.py",
    "tests/scripts/test_frontend_remaining_live_api.py",
    "tests/scripts/test_frontend_test_collaborators.py",
)
MONITOR_RELAY = "tts_erp_v2/plugin/monitor_relay.py"
MONITOR_TESTS = (
    "tests/plugin/test_monitor_relay.py",
    "tests/api/test_monitor_telemetry.py",
    "tests/api/test_monitor_health_wiring.py",
)
OAUTH_PATHS = {"tts_erp_v2/api/v2/oauth.py", "tts_erp_v2/proxy/tiktok_oauth.py"}
OAUTH_TESTS = (
    "tests/api/test_oauth_api.py",
    "tests/api/test_frontend_auxiliary.py",
    "tests/proxy/test_oauth_flow.py",
    "tests/proxy/test_tiktok_oauth.py",
    "tests/api/test_middleware.py",
    "tests/api/test_cookie_csrf.py",
)
PROFITABILITY_SELECTION = "tts_erp_v2/analytics/spu_profitability/_selection.py"
PROFITABILITY_TESTS = (
    "tests/analytics",
    "tests/api/test_spu_roi_evidence.py",
    "tests/api/test_spu_roi_query_scope.py",
    "tests/api/test_spu_roi_query_efficiency.py",
    "tests/sync_worker/test_spu_deterioration_alert_job.py",
    "tests/scripts/test_frontend_remaining_financial_reads_live_api.py",
)
# The old per-page JavaScript implementations were retired with P6 (2026-11-08),
# and their Node-VM behaviour tests went with them. The selection used to carry
# them here so a frontend change would also run them; keeping the paths after
# the files were deleted made every non-fast selection report them as
# "missing" and fail the baseline gate. Frontend coverage now lives under
# ``tests/frontend/`` and is picked up by the glob in ``_run_selected_tests.py``.
# ``tests/scripts/test_test_selection.py`` guards that every path referenced
# from this module still exists on disk.

# Only map a domain narrowly when its provider and consumer tests are known.
API_CONTRACTS = {
    "ad_daily": (("ad-daily",), ("tests/api/test_ad_daily.py",)),
    "analytics": (
        ("dashboard", "spu-profitability"),
        (
            "tests/api/test_analytics_coverage.py",
            "tests/api/test_analytics_dumps_v4.py",
            "tests/api/test_analytics_v2_contract.py",
            "tests/api/test_analytics_v2_errors.py",
            "tests/api/test_spu_roi_api.py",
            "tests/api/test_spu_price_stats.py",
            "tests/api/test_spu_roi_fee_rate.py",
        ),
    ),
    "config": (
        ("runtime-configs",),
        (
            "tests/api/test_enum_map.py",
            "tests/api/test_enum_map_runtime.py",
            "tests/api/test_runtime_config.py",
            "tests/api/test_runtime_config_review.py",
        ),
    ),
    "focused_spus": (("spu-profitability",), ("tests/api/test_focused_spus.py",)),
    "intercept": (
        ("intercept-configs", "intercept-requests", "intercept-stats"),
        ("tests/api/test_intercept_configs.py", "tests/api/test_intercept_sync.py"),
    ),
    "media": (("digital-humans", "media-assets"), ("tests/api/test_media_api.py",)),
    "spu_deterioration_alert": (
        ("spu-profit-deterioration",),
        ("tests/api/test_spu_deterioration_alert_api.py",),
    ),
    "sync_status": (
        ("dashboard", "sync-jobs", "spu-profitability"),
        (
            "tests/api/test_sync_status_api.py",
            "tests/api/test_sync_job_management.py",
            "tests/api/test_sync_freshness_api.py",
            "tests/api/test_frontend_remaining_safety.py",
        ),
    ),
    "users": (
        ("users",),
        (
            "tests/api/test_user_auth.py",
            "tests/api/test_frontend_remaining_cookie_writes.py",
        ),
    ),
    "video_publish": (("video-publish",), ("tests/publishing/test_http_contracts.py",)),
    "reporting": (
        ("dashboard", "manual-costs"),
        (
            "tests/reporting",
            "tests/api/test_legacy_reporting_retired.py",
            "tests/api/test_manual_costs.py",
            "tests/api/test_manual_costs_single_tx.py",
            "tests/api/test_manual_costs_page_v2.py",
            "tests/api/test_manual_cost_import.py",
            "tests/api/test_missing_cost_photos.py",
            "tests/api/test_spu_roi_api.py",
            "tests/api/test_spu_price_stats.py",
            "tests/api/test_frontend_remaining_manual_identity.py",
            "tests/api/test_endpoints_index.py",
            "tests/api/test_llm_context.py",
            "tests/api/test_middleware.py",
            "tests/api/test_user_auth.py",
            "tests/api/test_pages.py",
            "tests/scripts/test_frontend_remaining_catalogue_queries_live.py",
            "tests/scripts/test_frontend_remaining_live_api.py",
            "tests/scripts/test_frontend_remaining_roles_sessions_live_api.py",
            "tests/scripts/test_frontend_remaining_runtime_users_live_api.py",
        ),
    ),
}

SCENARIOS = {
    "page-assets": "tests/api/test_spu_roi_api.py::test_spu_roi_page_cache_busts_css_and_js_from_their_own_content",
    "account-page": "tests/scripts/test_frontend_p2_accounts.py::test_real_cookie_roles_page_access_scope_and_revocation_use_same_clone",
}
PAGE_ASSETS = {
    "scripts/build_frontend.sh",
    "frontend/scripts/package-build.mjs",
    "tts_erp_v2/api/v2/frontend_pages.py",
}


@dataclass
class Selection:
    frontend: bool = False
    vitest: list[str] = field(default_factory=list)
    backend_all: bool = False
    backend: list[str] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)
    contracts: list[str] = field(default_factory=list)
    scenarios: list[str] = field(default_factory=list)
    build: bool = False
    refresh_template: bool = False
    docs: bool = False
    reasons: dict[str, str] = field(default_factory=dict)

    def finish(self) -> None:
        for items in (
            self.vitest,
            self.backend,
            self.checks,
            self.contracts,
            self.scenarios,
        ):
            items[:] = sorted(set(items))
        self.build = bool(self.scenarios or self.build)


def _frontend_filters(selection: Selection, *patterns: str) -> None:
    if not selection.frontend or selection.vitest:
        selection.vitest.extend(patterns)
    selection.frontend = True


def _page(selection: Selection, page: str) -> None:
    _frontend_filters(selection, PAGE_TEST_FILTERS.get(page, f"src/pages/{page}/"))


def _frontend_all(selection: Selection) -> None:
    selection.frontend = True
    selection.vitest.clear()


def _contract(selection: Selection, api: str) -> None:
    pages, tests = API_CONTRACTS[api]
    for page in pages:
        _page(selection, page)
    selection.backend.extend(tests)
    selection.contracts.append(api)


def _classify(selection: Selection, path: str) -> str:
    if path == ".gitmodules" or path in PLUGIN_POINTERS:
        selection.checks.append(PLUGIN_METADATA_TEST)
        selection.backend.extend(PLUGIN_CONTRACT_TESTS)
        return "collector metadata/pin; validate ERP intake contracts, collector tests stay in its repository"
    if path in SHIPMENT_STUB_PATHS:
        selection.backend.extend(SHIPMENT_STUB_TESTS)
        return "shipment stubs; order/detail/logistics/backfill writers and profitability readers"
    if path.startswith(PROTOTYPE_PREFIX) and Path(path).suffix in {
        ".html",
        ".css",
        ".js",
    }:
        selection.checks.append(PROTOTYPE_CHECK)
        return (
            "prototype HTML references, CSS and JavaScript syntax; no application build"
        )
    if path in {ZABBIX_TEMPLATE, ZABBIX_CHECK}:
        selection.checks.append(ZABBIX_CHECK)
        return "Zabbix template syntax and structure"
    if path == "frontend/src/app/navigation-drawer.css":
        _frontend_filters(
            selection, "src/app/AppShell.test.tsx", "src/app/SessionActions.test.tsx"
        )
        selection.checks.append(STYLE_TOKENS)
        return "mobile navigation drawer theme and focus"
    if path in PAGE_ASSETS:
        _frontend_all(selection)
        selection.checks.append(PACKAGER)
        selection.scenarios.append("page-assets")
        return "page assets and serving contract"
    if path == "tests/fixtures/ad_daily_summary.json":
        _contract(selection, "ad_daily")
        return "ad-daily shared contract sample"
    if path.startswith("tts_erp_v2/media/"):
        _contract(selection, "media")
        return "media implementation and its API/UI consumers"
    if path == SCHEDULER:
        selection.backend.extend(SCHEDULER_TESTS)
        _contract(selection, "sync_status")
        return "scheduler domain, CLI, API controls, status and freshness consumers"
    if path == MONITOR_RELAY:
        selection.backend.extend(MONITOR_TESTS)
        return "Monitor relay provider and telemetry intake consumers"
    if path == PROFITABILITY_SELECTION:
        selection.backend.extend(PROFITABILITY_TESTS)
        for api in ("analytics", "focused_spus", "spu_deterioration_alert"):
            _contract(selection, api)
        return (
            "profitability selection, evidence and comparison providers and consumers"
        )
    if path in OAUTH_PATHS:
        selection.backend.extend(OAUTH_TESTS)
        _frontend_filters(selection, "src/bootstrap.test.ts", "src/shared/api/")
        for page in ("shops", "oauth-onboard", "message"):
            _page(selection, page)
        return "OAuth flow, shop authorization and auxiliary result consumers"
    if path.startswith("tts_erp_v2/api/v2/") and Path(path).stem in API_CONTRACTS:
        _contract(selection, Path(path).stem)
        return "registered API provider and consumer"
    if path in {"tts_erp_v2/api/v2/auth.py", "tts_erp_v2/middleware/auth.py"}:
        _frontend_filters(
            selection,
            "src/app/",
            "src/bootstrap-login.test.ts",
            "src/pages/login/",
            "src/pages/oauth-onboard/",
            "src/shared/api/",
        )
        selection.backend.extend(
            (
                "tests/api/test_auth_login.py",
                "tests/api/test_cookie_csrf.py",
                "tests/api/test_middleware.py",
                "tests/api/test_oauth_api.py",
                "tests/api/test_user_auth.py",
                "tests/api/test_frontend_auxiliary.py",
            )
        )
        return "auth contract; validate live browser behavior with explicit E2E smoke"
    if path.startswith(("tts_erp_v2/api/", "frontend/src/shared/api/")) or path in {
        "frontend/src/bootstrap.ts",
        "frontend/src/shared/contracts.ts",
        "tts_erp_v2/app.py",
    }:
        _frontend_all(selection)
        selection.backend_all = True
        return "shared boundary; both browser-free suites"
    if path in {SHOP_NAME_HELPER, SHOP_NAME_TEST}:
        _frontend_filters(selection, SHOP_NAME_TEST.removeprefix("frontend/"))
        for page in SHOP_NAME_PAGES:
            _page(selection, page)
        selection.checks.append(SOURCE_CONTRACTS)
        return "shared shop display helper and all registered page consumers"
    if path.startswith(PAGE_PREFIX) and "/" in path[len(PAGE_PREFIX) :]:
        page = path[len(PAGE_PREFIX) :].split("/", 1)[0]
        _page(selection, page)
        if page in {
            "dashboard",
            "shops",
            "spu-profitability",
            "spu-profit-deterioration",
            "sync-jobs",
        }:
            selection.checks.append(SOURCE_CONTRACTS)
        if path.endswith(".css"):
            selection.checks.append(STYLE_TOKENS)
        return f"frontend page {page}"
    if path.startswith("tests/frontend/") and Path(path).name.startswith("test_"):
        _frontend_all(selection)
        selection.checks.append(path)
        return "changed frontend test"
    if path == "tts_erp_v2/static/css/video-publish.css":
        _page(selection, "video-publish")
        selection.checks.extend(
            (
                STYLE_TOKENS,
                "tests/publishing/test_contracts.py::test_publish_responsive_accessibility_contract_uses_existing_css",
                "tests/publishing/test_contracts.py::test_publish_confirm_dialog_layout_and_copy_match_design_spec",
            )
        )
        return "legacy video-publish stylesheet and accessibility contract"
    if path.startswith(
        (
            "frontend/",
            "tests/frontend/",
            "tts_erp_v2/static/css/",
            "tts_erp_v2/static/js/",
        )
    ):
        _frontend_all(selection)
        if path.endswith(".css"):
            selection.checks.extend((SOURCE_CONTRACTS, STYLE_TOKENS))
        if path in {
            "frontend/vite.config.ts",
            "frontend/package.json",
            "frontend/package-lock.json",
        }:
            selection.build = True
            selection.checks.append(PACKAGER)
        return "frontend"
    if path.startswith(("alembic/", "docs/schema/")) or path == "alembic.ini":
        selection.backend_all = True
        selection.refresh_template = True
        return "database schema"
    if path.startswith("tts_erp_v2/analytics/spu_profitability/") and Path(
        path
    ).name in {
        "_formula_v10.py",
        "_projection.py",
    }:
        selection.backend.append("tests/analytics/test_spu_profitability_formula.py")
        return "backend profitability formula"
    if path == "tts_erp_v2/analytics/spu_roi.py":
        _contract(selection, "analytics")
        return "SPU ROI API provider and consumer"
    if path.startswith("tts_erp_v2/analytics/"):
        selection.backend_all = True
        return "backend analytics"
    if path.startswith("tts_erp_v2/"):
        selection.backend_all = True
        return "backend"
    if path in {
        "tests/api/test_spu_roi_api.py",
        "tests/scripts/test_frontend_p2_accounts.py",
    }:
        selection.backend.append(path)
        selection.scenarios.append(
            "page-assets" if path.startswith("tests/api/") else "account-page"
        )
        return "changed backend test file with an explicit asset-dependent case"
    if (
        path.startswith("tests/")
        and path.endswith(".py")
        and path != "tests/conftest.py"
    ):
        if path.startswith("tests/e2e/"):
            return "explicit smoke change; validate affected smoke separately in its approved environment"
        name = Path(path).name
        if path.startswith("tests/support/") or not (
            name.startswith("test_") or name.endswith("_test.py")
        ):
            # Package markers and helpers can change imports across domains,
            # but are not pytest modules and cannot be required collected IDs.
            selection.backend_all = True
            _frontend_all(selection)
            return "shared test support; validate its consumers"
        selection.backend.append(path)
        return "changed backend test file"
    if path.startswith("scripts/test") or path in {
        "scripts/_test_selection.py",
        "scripts/_test_frontend.py",
        "AGENTS.md",
    }:
        selection.backend.extend(
            (
                SELECTOR_TESTS,
                "tests/test_test_template_refresh.py",
                "tests/test_test_run_binding.py",
            )
        )
        _frontend_all(selection)
        return "test infrastructure"
    if path.endswith(".md"):
        selection.docs = True
        return "documentation"
    selection.backend_all = True
    _frontend_all(selection)
    return "unclassified; both browser-free suites"


def select(
    paths: list[str],
    scenarios: list[str] | None = None,
    *,
    scope: str = "auto",
    deleted: frozenset[str] = frozenset(),
) -> Selection:
    selection = Selection(
        frontend=scope in {"frontend", "fast"},
        backend_all=scope in {"backend", "fast"},
        build=scope == "fast",
    )
    if scope == "auto":
        for path in sorted(set(paths)):
            if path in deleted and path.startswith("tests/frontend/"):
                _frontend_all(selection)
                selection.reasons[path] = (
                    "removed test; validate remaining frontend coverage"
                )
            elif path in deleted and path.startswith("tests/") and path.endswith(".py"):
                selection.backend_all = True
                selection.reasons[path] = (
                    "removed test; validate remaining backend coverage"
                )
            else:
                selection.reasons[path] = _classify(selection, path)
    else:
        selection.reasons["scope"] = f"explicit {scope} suite"
    selection.scenarios.extend(scenarios or ())
    selection.finish()
    return selection


def git(*args: str) -> bytes:
    return subprocess.check_output(("git", *args), cwd=ROOT)


def _git_paths(raw: bytes) -> list[str]:
    if raw and not raw.endswith(b"\0"):
        raise ValueError("Git path output was incomplete")
    return [
        path.decode("utf-8", errors="surrogateescape") for path in raw.split(b"\0")[:-1]
    ]


def select_commits(
    base: str, head: str, scenarios: list[str] | None, scope: str
) -> Selection:
    fields = _git_paths(
        git("diff", "--name-status", "-z", "--no-renames", base, head, "--")
    )
    if len(fields) % 2:
        raise ValueError("Git status output was incomplete")
    changes = dict(zip(fields[1::2], fields[::2], strict=True))
    deleted = frozenset(path for path, status in changes.items() if status == "D")
    plan = select(list(changes), scenarios, scope=scope, deleted=deleted)
    if scope == "auto" and {SHOP_NAME_HELPER, SHOP_NAME_TEST}.intersection(changes):
        # Inspect the requested commit, not this checkout (historical --head and
        # other worktrees may have a different dependency graph). Matching both
        # module and export names deliberately prefers a safe false positive.
        try:
            references = _git_paths(
                git(
                    "grep",
                    "-l",
                    "-z",
                    "-E",
                    "shop-name|displayShopName|decodeShopAlias",
                    head,
                    "--",
                    "frontend/src",
                )
            )
        except subprocess.CalledProcessError as exc:
            if exc.returncode != 1:
                raise
            references = []
        consumers = {path.removeprefix(f"{head}:") for path in references}
        if not consumers or consumers - SHOP_NAME_CONSUMERS:
            _frontend_all(plan)
            plan.reasons["shop-name"] = (
                "unmapped shop display consumers; run full frontend suite"
            )
    if plan.vitest:
        files = _git_paths(
            git("ls-tree", "-r", "--name-only", "-z", head, "--", "frontend/src")
        )
        tests = [
            path.removeprefix("frontend/")
            for path in files
            if path.endswith((".test.ts", ".test.tsx"))
        ]
        if any(
            not any(test.startswith(pattern) for test in tests)
            for pattern in plan.vitest
        ):
            _frontend_all(plan)
            plan.reasons["vitest"] = (
                "unmapped page tests; run full frontend component suite"
            )
    return plan


def resolve_commit(revision: str) -> str:
    return (
        git("rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}")
        .decode()
        .strip()
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument(
        "--scope", choices=("auto", "frontend", "backend", "fast"), default="auto"
    )
    parser.add_argument(
        "--head",
        default="HEAD",
        help="inspect a historical commit without checking it out",
    )
    parser.add_argument("--scenario", choices=sorted(SCENARIOS), action="append")
    args = parser.parse_args()
    try:
        base, head = resolve_commit(args.base), resolve_commit(args.head)
        git("merge-base", "--is-ancestor", base, head)
        plan = select_commits(base, head, args.scenario, args.scope)
    except (ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(2, f"test selection: {exc}\n")
    print(json.dumps({"base": base, "head": head, **asdict(plan)}, indent=2))


if __name__ == "__main__":
    main()
