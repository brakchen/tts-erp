"""Source-level frontend contracts formerly exercised with API fixtures."""

from __future__ import annotations

import re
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


def test_virtual_table_empty_states_use_shared_class() -> None:
    """Every Table.Body empty state must use the shared erp-table-empty block."""
    pages = Path(__file__).resolve().parents[2] / "frontend/src/pages"
    offenders: list[str] = []
    for path in pages.rglob("*.tsx"):
        if path.name.endswith(".test.tsx"):
            continue
        parts = path.read_text(encoding="utf-8").split("renderEmptyState=")
        for index in range(1, len(parts)):
            if "<Table.Body" not in parts[index - 1][-200:]:
                continue
            head = parts[index][:400]
            if "erp-table-empty" not in head:
                offenders.append(f"{path.relative_to(pages)}: {head[:80]!r}")
    assert not offenders, offenders


def test_virtual_table_empty_block_follows_row_body_height() -> None:
    """The empty block inside a virtual table follows the row body height, not a fixed min-height."""
    css = (
        Path(__file__).resolve().parents[2] / "frontend/src/shared/tables.css"
    ).read_text(encoding="utf-8")
    scoped = re.search(r"\[data-erp-virtual-table\] \.erp-table-empty \{([^}]*)\}", css)
    assert scoped, "虚拟表格内的空态块缺少跟随行体高度的规则"
    body = scoped.group(1)
    assert "height: 100%" in body
    assert "min-height: 0" in body


def test_virtual_table_header_cells_fill_header_box() -> None:
    """Header cells stretch to the header box with min-height, never a fixed height."""
    css = (
        Path(__file__).resolve().parents[2] / "frontend/src/shared/tables.css"
    ).read_text(encoding="utf-8")
    rule = re.search(r"\[data-erp-virtual-table\] \[role=\"columnheader\"\] \{([^}]*)\}", css)
    assert rule, "虚拟表格的表头单元格缺少撑满表头容器的规则"
    body = rule.group(1)
    assert "min-height: 100%" in body
    assert not re.search(r"(?<!min-)height\s*:", body), "用 min-height，不能用 height，否则更高的表头内容会被裁"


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


def test_user_event_setup_does_not_add_untested_macrotask_delays() -> None:
    root = Path(__file__).resolve().parents[2] / "frontend/src"
    offenders = [
        str(path.relative_to(root))
        for suffix in ("*.test.ts", "*.test.tsx")
        for path in root.rglob(suffix)
        if "userEvent.setup()" in path.read_text(encoding="utf-8")
    ]
    assert not offenders, offenders
