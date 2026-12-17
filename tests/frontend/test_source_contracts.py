"""Source-level frontend contracts formerly exercised with API fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]


def test_profitability_pages_do_not_keep_a_separate_palette():
    """The shared React page consumes the approved theme and table tokens."""
    root = Path(__file__).resolve().parents[2]
    styles = (root / "frontend/src/styles.css").read_text(encoding="utf-8")
    shared_tables = (root / "frontend/src/shared/tables.css").read_text(encoding="utf-8")
    page_css = (root / "frontend/src/pages/spu-profitability/profitability.css").read_text(encoding="utf-8")
    assert "static/css/tokens.css" in styles
    assert "static/css/navigation.css" in styles
    assert "./app/workspace.css" in styles and "./shared/tables.css" in styles
    assert ":root" not in page_css
    assert "rgba(184, 57, 14" not in page_css
    table = (root / "frontend/src/pages/spu-profitability/ProfitabilityTable.tsx").read_text(encoding="utf-8")
    assert 'className="erp-table-column"' in table and 'className="erp-table-head"' in table
    assert ".erp-table-head { background: var(--table-heading);" in shared_tables
    assert "var(--surface)" in page_css
    assert "var(--rule)" in page_css
    assert "var(--table-hover)" in shared_tables
    assert ".erp-sidebar" not in page_css and ".erp-nav-link" not in page_css


def test_dashboard_consumes_backend_owned_summary_fields():
    """Dashboard cards must not count list rows in browser JavaScript."""
    src = (
        Path(__file__).resolve().parents[2]
        / "frontend"
        / "src"
        / "pages"
        / "dashboard"
        / "index.tsx"
    ).read_text(encoding="utf-8")

    assert "/v2/reporting/coverage" in src
    assert "/v2/reporting/missing-cost-products" not in src
    assert "value.missing_cost_spus" in src
    assert "value.total_spus" in src
    assert "X-Total-Count" in src
    assert "value: total" in src


def test_focus_manager_saves_independently_of_shop_filters() -> None:
    root = Path(__file__).resolve().parents[2] / "frontend/src/pages/spu-profitability"
    drawer = (root / "FocusManager.tsx").read_text(encoding="utf-8")
    focus = (root / "useFocusedSpus.ts").read_text(encoding="utf-8")
    selection = (root / "Selection.tsx").read_text(encoding="utf-8")
    assert "focus.save(valid, [])" in drawer and "focus.undo" in drawer
    assert "/v2/reporting/focused-spus/" in focus and "method:'PATCH'" in focus
    assert "addSpuIds, removeSpuIds, undoIfUpdatedAt" in focus
    assert "PATCH" not in selection and "onApply(draft," in selection


def test_profitability_kernel_uses_remote_sort_mode() -> None:
    source = Path(__file__).resolve().parents[2] / "frontend/src/pages/spu-profitability/ProfitabilityTable.tsx"
    table = source.read_text(encoding="utf-8")
    assert "<Table.Content" in table and "sortDescriptor={{ column: sort" in table
    assert "onSortChange={({ column, direction }) => latest.current.onSort(String(column)" in table
    assert "items={rows}" in table and ".sort(" not in table and ".toSorted(" not in table
    page = source.with_name("index.tsx").read_text(encoding="utf-8")
    assert "onSort={(sort, order) => update({ sort, order })}" in page
