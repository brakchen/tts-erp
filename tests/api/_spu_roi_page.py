"""SPU ROI 页面与前端渲染契约用例（由 tests/api/test_spu_roi_api.py 无损拆分而来）。"""


from __future__ import annotations

import json
import re
from decimal import Decimal

import pytest

# 2026-12-13 统计投影下线（逻辑保留待恢复）：event 仅被注释保留的查询计数用例使用，
# 恢复时改回 `from sqlalchemy import event, text`。
from sqlalchemy.orm import Session

from tests.api._spu_roi_scenarios import _seed_spu_b, _seed_spu_c
from tests.api._spu_roi_seed import (
    _seed,
    _seed_order_line,
    _seed_scenario_a,
    _seed_settlement,
    _seed_shop,
    _seed_spu,
)
from tests.api._spu_roi_support import Q


def _react_profitability_source(name: str):
    from pathlib import Path
    return (Path(__file__).resolve().parents[2] / "frontend/src/pages/spu-profitability" / name).read_text(encoding="utf-8")


def _shared_realtime_source(name: str = "useRealtimeRead.ts"):
    from pathlib import Path
    return (Path(__file__).resolve().parents[2] / "frontend/src/shared/realtime" / name).read_text(encoding="utf-8")


def _react_profitability_metrics(name: str):
    source = _react_profitability_source("Summary.tsx")
    match = re.search(rf"\bconst\s+{re.escape(name)}\b[^=]*=\s*\[(.*?)\n\];", source, re.DOTALL)
    assert match is not None, f"Missing shared metric declaration: {name}"
    return re.findall(r"\['([^']+)',\s*'([^']+)',\s*'([^']+)'", match[1])


def _spu_react_document(api_client, readonly_key):
    from tests.api.test_frontend_pages import _bootstrap
    response = api_client.get("/v2/pages/spu-roi", headers={"Authorization": f"Bearer {readonly_key}"})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "private, no-store"
    bootstrap = _bootstrap(response.text)
    assert bootstrap["pageId"] == "spu-roi"
    assert bootstrap["roleCapabilities"] == {"readwrite": False, "admin": False}
    assert 'id="frontend-root"' in response.text and "/static/frontend/" in response.text
    return response.text, bootstrap


# ─── 页面契约 ─────────────────────────────────────────────────────────


def test_spu_roi_page_returns_html(api_client, readonly_key):
    _spu_react_document(api_client, readonly_key)


def test_spu_roi_page_requires_auth(api_client):
    assert api_client.get("/v2/pages/spu-roi").status_code == 401


def test_spu_roi_page_toolbar_shop_and_date_filters(api_client, readonly_key):
    """React owns shop/date inputs and one adjacent SPU apply/clear group."""
    body, _ = _spu_react_document(api_client, readonly_key)
    page = _react_profitability_source("index.tsx")
    selection = _react_profitability_source("Selection.tsx")
    for hook in ("shop-switcher", "shop-modal-list", "filter-w-start", "filter-w-end", "filter-projection-lookback-days"):
        assert f'id="{hook}"' in page, hook
    for retired in ("filter-fee", "filter-include-all", "btn-toolbar-more", "toolbar-more"):
        assert f'id="{retired}"' not in page
    assert "/v2/commerce/channel-accounts?platform=tiktok" in page
    assert "Boolean(shops.data && !hasShopScope)" in page and "请选择店铺" in page
    assert "onPress={() => changeShop(row.id)}" in page
    assert "全部店铺" in page
    for retired in ("ops-toast", "toast-countdown", "REDIRECT_COUNTDOWN_SEC"):
        assert retired not in page
    assert 'type="date"' in page and 'aria-label="快捷日期范围"' in page
    assert "起始日期不能晚于截止日期" in page
    assert page.index('id="filter-w-start"') < page.index("<Selection ")
    for hook in ("filter-spu-ids", "spu-search-input", "btn-spu-apply", "btn-spu-clear"):
        assert hook in selection
    assert "/v2/commerce/channel-product-options" in selection
    assert "onPaste=" in selection and "onApply(draft," in selection and "onApply([])" in selection
    assert page.count('id="filter-limit"') == 1
    assert page.index('id="filter-limit"') > page.index("<ProfitabilityTable ")
    assert '<OffsetPagination label="SPU 管理 分页"' in page
    assert "tom-select" not in body and "bootstrap.min" not in body
    for forbidden in ("onchange=", "onclick=", "onsubmit="):
        assert forbidden not in body


def test_spu_roi_page_remembers_filters_and_enhances_date_range():
    """URL dates precede local preferences; both SPU pages use the Vietnam day."""
    query = _react_profitability_source("query.ts")
    page = _react_profitability_source("index.tsx")
    assert "tts-erp:" in query and ":preferences:v1" in query
    assert "localStorage.getItem(key)" in query
    assert "localStorage.setItem(key," in query
    assert "params.has('shop_pk')" in query and "params.has('w_start')" in query
    assert "explicitDates ?" in query and "saved.datesTouched === true && datesValid" in query
    assert "text(saved.wStart) <= text(saved.wEnd)" in query
    for field in ("shopPk", "wStart", "wEnd", "datesTouched", "limit", "sort", "order"):
        assert field in query.split("export function persistQuery", 1)[1]
    for retired in ("includeAll", "feePercent", "include_all", "fee_rate"):
        assert retired not in query
    calendar = _react_profitability_source("../../shared/reporting-time.ts")
    assert "REPORTING_TIME_ZONE = 'Asia/Ho_Chi_Minh'" in calendar
    assert "timeZone: REPORTING_TIME_ZONE" in calendar
    assert "from '../../shared/reporting-time'" in query
    assert "reportingDate(new Date())" in page and "shiftDay(today, -1)" in query
    assert "query.datesTouched" in page and "wStart: today, wEnd: today" in page
    assert 'type="date"' in page and "data-date-preset={id}" in page
    assert "datePresets(today)" in page
    assert "option.start !== month.start || option.end !== month.end" in query
    assert "销售/退款起始日期（空 = 不限）" in page and "销售/退款截止日期（空 = 不限）" in page
    assert "unknownZone" not in page and "reportingZone(" not in query
    assert "REPORTING_TIME_LABEL" in page and "越南时间（UTC+7）" in calendar
    assert "flatpickr" not in page + query and "bootstrap-datepicker" not in page + query


def test_spu_roi_page_shell_contract(api_client, readonly_key):
    """Manifest documents delegate navigation and session actions to shared AppShell."""
    from pathlib import Path
    body, bootstrap = _spu_react_document(api_client, readonly_key)
    root = Path(__file__).resolve().parents[2]
    styles = (root / "frontend/src/styles.css").read_text(encoding="utf-8")
    main = (root / "frontend/src/main.tsx").read_text(encoding="utf-8")
    page = _react_profitability_source("index.tsx")
    active = [item for item in bootstrap["navigation"] if item["id"] == "spu-roi"]
    assert len(active) == 1 and active[0]["href"] == bootstrap["rootPath"] + "/v2/pages/spu-roi"
    assert "static/css/tokens.css" in styles and "static/css/navigation.css" in styles
    assert main.count("<AppShell ") == 1 and "<SessionActions " in main
    assert "<AppShell" not in page and "SessionActions" not in page
    assert "spu-profitability-page.js" not in body and "spu-roi.js" not in body
    for external in ("fonts.googleapis.com", "fonts.gstatic.com"):
        assert external not in body
    for handler in ("onclick=", "onsubmit=", "onchange="):
        assert handler not in body


@pytest.mark.requires_frontend_build
def test_spu_roi_page_cache_busts_css_and_js_from_their_own_content(api_client, readonly_key):
    """Selected release and Vite manifest own script and stylesheet identities."""
    from tts_erp_v2.api.v2 import frontend_pages
    body, bootstrap = _spu_react_document(api_client, readonly_key)
    release_id = bootstrap["releaseId"]
    assert release_id != "dev", "Canonical acceptance uses the compiled release"
    directory = frontend_pages._FRONTEND_DIR / release_id
    manifest = json.loads((directory / ".vite/manifest.json").read_text(encoding="utf-8"))
    prefix = f'{bootstrap["rootPath"]}/static/frontend/{release_id}/'
    entry = manifest["src/main.tsx"]
    assert f'src="{prefix}{entry["file"]}"' in body
    pending, seen, css = ["src/main.tsx"], set(), set()
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        record = manifest[key]
        css.update(record.get("css", []))
        pending.extend(record.get("imports", []))
    assert css, "The production entry must include its shared stylesheet"
    for filename in css:
        assert (directory / filename).is_file()
        assert f'href="{prefix}{filename}"' in body
    assert "?v=" not in body


def test_spu_roi_page_uses_bootstrap_responsive_layout(api_client, readonly_key):
    """HeroUI/shared workspace own responsive layout; business columns do not vanish."""
    body, _ = _spu_react_document(api_client, readonly_key)
    page = _react_profitability_source("index.tsx")
    css = _react_profitability_source("profitability.css")
    table = _react_profitability_source("ProfitabilityTable.tsx")
    assert "erp-page" in page and "erp-panel" in page
    assert "flex flex-wrap" in page and "@media (max-width: 767px)" in css
    assert "minmax(0, 1fr)" in css
    assert "erp-profit-frozen" in table and "PinnedColumnsLayout" in table and "isStickyColumn" in table
    assert "bootstrap.min" not in body and "row-cols-" not in page
    assert "prices ? [...metrics, ...priceColumns] : metrics" in table and "visible.map" in table


def test_spu_roi_hidden_state_overrides_bootstrap_display_utilities(api_client, readonly_key):
    """HeroUI owns modal visibility and the focused fee panel retains native hiding."""
    body, _ = _spu_react_document(api_client, readonly_key)
    page = _react_profitability_source("index.tsx")
    summary = _react_profitability_source("Summary.tsx")
    css = _react_profitability_source("profitability.css")
    assert "<Modal.Backdrop isOpen={Boolean(shops.data && !hasShopScope)}" in page
    assert "<Modal.Backdrop isOpen={Boolean(image)}" in page
    assert "PriceSummary" not in page
    assert 'id="price-summary"' not in summary
    assert "hidden={dismissed || !fee.source}" in summary
    assert "d-flex" not in body + page
    for selector in ("#price-summary", "#fee-card"):
        assert not re.search(re.escape(selector) + r"\s*\{[^}]*display:", css, re.DOTALL)


def test_spu_roi_mobile_sticky_product_cells_use_opaque_backgrounds():
    css = _react_profitability_source("profitability.css")
    table = _react_profitability_source("ProfitabilityTable.tsx")
    for selector in (".erp-profit-grid .erp-table-cell.erp-profit-pick", ".erp-profit-grid .erp-table-cell.erp-profit-frozen"):
        match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
        assert match is not None, selector
        assert "background: var(--surface)" in match[1]
        assert "transparent" not in match[1] and "rgba(" not in match[1]
    assert "erp-profit-frozen" in table and "PinnedColumnsLayout" in table
    assert "width: 100%" in css and "height: 100%" in css
    assert ".erp-profit-title" not in css and ".erp-product-media" not in css
    assert "overflow-wrap: anywhere" in css


def test_spu_roi_dashboard_metrics_are_never_truncated():
    css = _react_profitability_source("profitability.css")
    for selector in (".erp-profit-metrics dt", ".erp-profit-metrics dd"):
        match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
        assert match is not None, selector
        assert "overflow: hidden" not in match[1]
        assert "text-overflow: ellipsis" not in match[1]
        assert "white-space: nowrap" not in match[1]
    values = re.search(r"\.erp-profit-metrics dd\s*\{([^}]*)\}", css)
    assert values is not None and "overflow-wrap: anywhere" in values[1]
    assert "minmax(0, 1fr)" in css


def test_spu_roi_drill_summary_matches_actual_dashboard_metrics():
    """Totals share the dashboard current-metric definitions and explanations."""
    expected = {"总单量": "total_orders", "广告消耗": "spend", "有效单量": "effective_order_count", "有效销售": "effective_sales", "退款数": "refund_order_count", "退款率": "refund_rate", "全损单": "strict_full_loss_order_count", "全损率": "strict_full_loss_rate", "国内取消量": "domestic_cancelled_order_count", "国内取消率": "cancel_rate", "净利润": "net_profit", "实际ROI": "roi_real", "实际保本ROI": "roi_breakeven", "广告实际ROI": "ad_system_actual_roi", "广告保本ROI": "ad_system_breakeven_roi"}
    assert {label: field for label, field, _ in _react_profitability_metrics("currentMetrics")} == expected
    summary = _react_profitability_source("Summary.tsx")
    assert "metrics = currentMetrics" in summary
    assert "<Metrics values={data.totals}" in summary
    assert "presentation.summary_hints" in summary and "metricHints[field]" in summary
    assert "查看" in summary and "口径" in summary and "aria-label=" in summary


def test_spu_roi_zero_net_settlement_with_refund_stays_settled(
    api_client, readonly_key, db_engine
):
    """0 元结算 + 退款组件 = 已结算且全额退款，必须留在已结算桶（口径钉死）。

    2026-10-03 只读核查：生产 0 元 SETTLEMENT 流水全部落在取消单上（不进白名单），
    有效单流水 SETTLEMENT 均非 0；「SETTLEMENT=0 + CUSTOMER_REFUND≠0」是已结算
    全额退款单的正常形态（_seed_terminal_delivery_risk_scenario 有意钉死）。若把
    这类单改判为未结算，会把已退款订单重新估成未结算收入、虚增净收入
    （finding f-71e76e93-71b 复核结论：维持现状）。
    """
    from decimal import Decimal

    from sqlalchemy.orm import Session

    def scenario(sess) -> int:
        shop_pk = _seed_shop(sess, "TEST_ZERO_NET_SETTLE")
        spu_pk = _seed_spu(sess, shop_pk, "TEST_SPU_ZERO_NET_SETTLE")
        order_pk = _seed_order_line(
            sess,
            shop_pk=shop_pk,
            spu_pk=spu_pk,
            order_id="TEST_ORDER_ZERO_NET_SETTLE",
            status="DELIVERED",
            line_ext="TEST_LINE_ZERO_NET_SETTLE",
            qty="1",
            unit_price="100000",
            paid=True,
        )
        _seed_settlement(
            sess,
            order_pk=order_pk,
            external_id="TEST_TXN_ZERO_NET_SETTLE",
            amount_vnd="0",
            customer_refund_vnd="-100000",
        )
        return spu_pk

    with Session(db_engine) as sess:
        _seed(sess, scenario)

    h = {"Authorization": f"Bearer {readonly_key}"}
    r = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={"scope": "all", "profit_basis": "model", "q": "TEST_SPU_ZERO_NET_SETTLE"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1, body["items"]
    item = body["items"][0]

    # 已结算全额退款：结算净额 0，且不得再进未结算估算（否则虚增收入）
    assert Decimal(item["settled_net"]) == 0
    assert Decimal(item["unsettled_net"]) == 0
    assert item["settled_order_count"] == 1
    # 已结算样本必须包含它（projection_basis 口径）
    # 2026-12-13 统计投影下线（逻辑保留待恢复）：原断言 projection_basis_order_count == 1
    assert item["projection_basis_order_count"] is None


def test_spu_roi_cost_and_refund_warnings_use_distinct_badges():
    """V2 shows independent cost and refund warnings."""
    table = _react_profitability_source("ProfitabilityTable.tsx")
    definitions = table.split("const flags:", 1)[1].split("];", 1)[0]
    flags = {
        key: (re.sub(r"\s+", " ", condition.strip()), label, tip.strip())
        for condition, key, label, tip in re.findall(
            r"\[\s*(row\.[^,]+),\s*'([^']+)'\s*,\s*'([^']+)'\s*,\s*([^\]]+)\]",
            definitions,
        )
    }
    assert set(flags) == {"listed", "missing-cost", "refund", "idle"}
    assert flags["idle"] == ("row.hasActivity === false", "当期无活动", "undefined")
    assert flags["refund"] == ("row.refund_rate_alert === true", "退款率偏高", "presentation.refund_rate_alert_message")
    assert flags["listed"] == ("row.status === 'ACTIVATE'", "已上架", "undefined")
    assert flags["missing-cost"] == (
        "row.uses_default_unit_cost === true", "缺成本", "presentation.default_cost_alert_message",
    )
    assert "data-flag={key}" in table
    assert "<HintValue label={label} summary={text(tip)}>{label}</HintValue>" in table
    assert "title={tip" not in table
    assert "'⚠'" not in table and '"⚠"' not in table


def test_spu_roi_js_targets_dashboard_hooks():
    page = _react_profitability_source("index.tsx")
    selection = _react_profitability_source("Selection.tsx")
    query = _react_profitability_source("query.ts")
    read = _react_profitability_source("useRead.ts")
    summary = _react_profitability_source("Summary.tsx")
    assert "/v2/analytics/spu-roi?" in page and "useRead(root, path" in page
    # GET 生命周期收敛在 shared/realtime 统一包；页面只保留解码器与文案映射。
    realtime = _shared_realtime_source()
    assert "requestJson<unknown>(root, path" in realtime and "parseIdentityJson" in realtime
    assert "identity: true" in read
    assert "decodeReportV2(value, params)" in page
    assert "decodeOverview(value)" in _react_profitability_source("contracts.ts")
    assert "DEFAULT_K1" not in page + summary
    assert "/v2/commerce/channel-product-options" in selection
    assert "params.set('spu_ids', q.spuIds.join(','))" in query
    assert "replaceAll('，', ',')" in query
    assert "resolveIds" in selection and "scope?.signal.aborted" in selection
    assert "controller.abort()" in selection and "controller.abort()" in realtime
    assert "onApply([])" in selection and "onApply(draft," in selection
    assert "url.searchParams.set('spu_ids'" in page and "url.searchParams.delete('spu_ids')" in page
    assert "params.get('spu_ids')" in query
    assert "'delivered_unsettled_order_count', 'sum-delivered-unsettled-orders'" in summary
    for removed in ("meta.cost_assumption", '"¥"', "TomSelect"):
        assert removed not in page + summary + selection


def test_spu_roi_projection_render_tolerates_stale_html_shell():
    """Projection values survive absent metadata without reviving retired status UI."""
    summary = _react_profitability_source("Summary.tsx")
    contracts = _react_profitability_source("contracts.ts")
    # Summary.test.tsx exercises null/empty/absent values in the rendered component.
    # cba16971 retired the status badge; server amounts and missing values remain.
    # The overview renders both amounts via Metrics, independent of projection metadata.
    projected_fields = {field for _, field, _ in _react_profitability_metrics("projectedMetrics")}
    assert {"projected_net_revenue", "projected_net_profit", "projected_future_full_loss_qty"} <= projected_fields
    headline = summary.split("function ProfitHeadline(", 1)[1].split("function ProfitComparison(", 1)[0]
    assert "'projected_net_revenue', 'sum-projected-net-revenue'" in headline
    assert "'projected_net_profit', 'sum-projected-net-profit'" in headline
    assert "modelProfitLabel, 'net_profit', 'sum-projected-net-profit'" in headline
    assert "<Metrics values={totals} meta={meta} metrics={projected}" in headline
    assert "displayValue(values[field])" in summary and "id={prefix + id}" in summary
    assert 'id="sum-projection-status"' not in summary
    assert "document.querySelector" not in summary and "getElementById" not in summary
    assert "value === null || value === undefined || value === '' ? '—'" in contracts


def test_spu_roi_filter_actions_keep_a_stable_mobile_layout():
    selection = _react_profitability_source("Selection.tsx")
    css = _react_profitability_source("profitability.css")
    assert 'className="erp-spu-selection-search"' in selection
    assert ".erp-spu-selection-search" in css and ".erp-spu-selection-field" in css
    assert "flex-wrap: wrap" in css
    actions = selection.split('id="btn-spu-apply"', 1)[1].split("</div>", 1)[0]
    assert 'id="btn-spu-clear"' in actions and "onApply([])" in actions
    assert "onApply(draft," in actions
    assert 'id="spu-search-input"' in selection
    assert "min-w-0" in selection and "break-all" in selection
    assert "按 Ctrl" not in selection


def test_spu_roi_pagination_uses_shared_heroui_navigation():
    """SPU applies offsets and page size through the shared HeroUI pager."""
    page = _react_profitability_source("index.tsx")
    assert '<OffsetPagination label="SPU 管理 分页"' in page
    assert "offset={query.offset} pageSize={query.limit} total={data?.total}" in page
    assert "onPage={(offset) => update({ offset })}" in page
    assert page.count('id="filter-limit"') == 1
    assert 'aria-label="跳转页"' not in page


def test_spu_roi_page_header_summary_extended_band(api_client, readonly_key):
    """All current/projected bindings and metric explanations survive visual folding."""
    _spu_react_document(api_client, readonly_key)
    current = _react_profitability_metrics("currentMetrics")
    projected = _react_profitability_metrics("projectedMetrics")
    assert [hook for _, _, hook in current] == [
        "sum-total-orders", "sum-spend", "sum-orders", "sum-sales",
        "sum-refund-count", "sum-refund-rate", "sum-loss-qty", "sum-loss-rate",
        "sum-cancel-count", "sum-cancel-rate", "sum-net-profit", "sum-roi",
        "sum-roi-breakeven", "sum-roi-ad-actual", "sum-roi-ad",
    ]
    assert [hook for _, _, hook in projected] == [
        "sum-projection-delivered-basis-orders", "sum-projection-delivered-loss-orders",
        "sum-projection-delivered-full-loss-rate", "sum-unresolved-orders",
        "sum-delivered-unsettled-orders", "sum-full-loss-exposure-unsettled-orders",
        "sum-projected-future-loss-qty", "sum-projected-net-revenue",
        "sum-projected-net-profit", "sum-projected-roi", "sum-projected-breakeven-roi",
        "sum-projected-ad-roi", "sum-projected-ad-breakeven-roi",
    ]
    summary = _react_profitability_source("Summary.tsx")
    hints = summary.split("export const metricHints", 1)[1].split("export function Metrics", 1)[0]
    hint_fields = set(re.findall(r"\b([a-z_]+):\s*'", hints))
    assert {field for _, field, _ in current + projected} | {"projection_status"} <= hint_fields
    assert "查看" in summary and "口径" in summary and "aria-label=" in summary
    assert "metricHints[field]" in summary and "presentation.summary_hints" in summary
    assert "<Tooltip.Content" in summary and "<HintValue label={label}" in summary
    assert "<Modal.Backdrop isOpen onOpenChange={setOpen}" in summary
    assert "广告实际ROI = 广告归因GMV ÷ 广告实际消耗" in summary
    assert "广告保本ROI = 广告归因GMV ÷ 最大可承受广告费" in summary
    assert 'id="sum-projection-status"' not in summary
    assert "metrics={projectedMetrics.filter(" in summary
    assert 'id="fee-card-rate"' in summary
    assert 'id="fee-card-estimate"' not in summary
    assert "ad_system_breakeven_roi_status === 'estimated_known_costs'" in summary
    for retired in ("sum-n", "sum-projected-terminal-loss-qty", "预计拒收金额率", "预计财务ROI"):
        assert f"'{retired}'" not in summary and f'id="{retired}"' not in summary


def test_spu_roi_drill_summary_excludes_projection_metrics():
    current = _react_profitability_metrics("currentMetrics")
    projected = _react_profitability_metrics("projectedMetrics")
    current_fields = {field for _, field, _ in current}
    projected_fields = {field for _, field, _ in projected}
    assert current_fields.isdisjoint(projected_fields)
    assert not any(field.startswith(("projection", "projected")) for field in current_fields)
    summary = _react_profitability_source("Summary.tsx")
    assert 'id="sum-projection-status"' not in summary
    assert "'sum-projected-net-profit'" in summary and "metrics={projectedMetrics.filter(" in summary


def test_spu_roi_page_d8_no_column_toggles(api_client, readonly_key):
    body, _ = _spu_react_document(api_client, readonly_key)
    page = _react_profitability_source("index.tsx")
    table = _react_profitability_source("ProfitabilityTable.tsx")
    for retired in ("col-toggle-", "data-colgroup=", "data-cg="):
        assert retired not in body + page + table
    block = table.split("export const columns = [", 1)[1].split("] as const", 1)[0]
    fields = re.findall(r"\['[^']+', '([^']+)'\]", block)
    assert fields == ["spend", "ad_system_actual_roi", "ad_system_breakeven_roi", "total_orders", "current_net_profit", "net_profit", "refund_rate", "effective_order_count", "effective_order_rate", "strict_full_loss_rate", "cancel_rate", "effective_sales"]
    assert "columns.map(([title, field])" in table


def test_spu_roi_page_sortable_headers_within_endpoint_whitelist(
    api_client, readonly_key, db_engine
):
    """页面可点列头 ⊆ 端点 sort 白名单:每个 data-sort 请求 200(不再 422)。"""
    import re

    r = api_client.get(
        "/v2/pages/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200
    # Current columns have one React adapter owner; keep real endpoint numeric checks.
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[2]
        / "frontend/src/pages/spu-profitability/ProfitabilityTable.tsx"
    ).read_text(encoding="utf-8")
    definitions = source.split("export const columns = [", 1)[1].split("] as const", 1)[0]
    fields = re.findall(r"\['[^']+', '([a-z0-9_]+)'\]", definitions)
    assert set(fields) == {
        "spend", "ad_system_actual_roi", "ad_system_breakeven_roi", "effective_sales",
        "total_orders", "effective_order_count", "effective_order_rate", "cancel_rate", "strict_full_loss_rate", "net_profit",
        "current_net_profit", "refund_rate",
    }
    assert fields
    with Session(db_engine) as sess:
        _seed(sess, _seed_scenario_a)
        _seed(sess, _seed_spu_b)
        _seed(sess, _seed_spu_c)
    h = {"Authorization": f"Bearer {readonly_key}"}
    for field in fields:
        for order in ("asc", "desc"):
            response = api_client.get(
                "/v2/analytics/spu-roi",
                headers=h,
                params={
                    "scope": "all",
                    "profit_basis": "model",
                    "q": Q,
                    "sort": field,
                    "order": order,
                },
            )
            assert response.status_code == 200, (
                f"sort={field}&order={order} 应 200,得 {response.status_code}"
            )
            values = [item[field] for item in response.json()["items"]]
            non_null = [Decimal(str(value)) for value in values if value is not None]
            assert non_null == sorted(non_null, reverse=order == "desc"), (
                field,
                order,
                values,
            )
            if None in values:
                first_null = values.index(None)
                assert all(value is None for value in values[first_null:]), (
                    field,
                    order,
                    values,
                )


def test_spu_roi_js_review_fixes_present():
    page = _react_profitability_source("index.tsx")
    table = _react_profitability_source("ProfitabilityTable.tsx")
    summary = _react_profitability_source("Summary.tsx")
    for foreign in ("loadMe", "ops-identity", "btn-logout", "ROI_HARD_LOSS", "PASS_LINE", "REFUND_RATE_ALERT"):
        assert foreign not in page + table + summary
    # Badge retirement did not remove the server-owned loss state or cost warning.
    assert "row.profit_status === 'loss'" in table
    assert "row.uses_default_unit_cost === true" in table
    assert "row.refund_rate_alert === true" in table and "row.has_unsettled_orders" not in table
    assert "onClick={() => onZoom(url)}" in table
    assert "values[field]" in summary and "'roi_real', 'sum-roi'" in summary
    assert "coverage_first_day" in page and "query.datesTouched" in page


def test_spu_roi_frontend_only_displays_backend_profitability():
    page = _react_profitability_source("index.tsx")
    summary = _react_profitability_source("Summary.tsx")
    read = _react_profitability_source("useRead.ts")
    contracts = _react_profitability_source("contracts.ts")
    realtime = _shared_realtime_source()
    source = page + summary
    assert "totals: record(r.totals), meta: record(r.meta)" in contracts
    assert "values[field]" in summary
    assert "error.code === 'FX_RATE_UNAVAILABLE'" in read
    assert "汇率数据缺失，无法计算结果" in read
    assert "message: spuMessage" in read
    assert "setState({ key, error: messageRef.current?.(error) ?? defaultCopy(error), loading: false" in realtime
    assert "data={summary ?? emptyOverview}" in page
    assert "const data = overview.data ?? preview" in page
    assert "lastComplete?.meta.batch === batch.id" in page
    assert "totals: {}, meta: {}" in page
    assert "ad_system_breakeven_roi_status === 'estimated_known_costs'" in summary
    assert "optionalRecord(meta.fx).as_of_at" in page
    assert "shop_estimate: '实测'" in summary
    assert "presentation.pnl_hints" in summary
    for financial_formula in ("netRevenue - settledNet", "* unitCost", "* row.unit_cost_used", "ad_system_max_ad_spend", "0.308", "DEFAULT_K1", "ROI_HARD_LOSS", "settledCount > 0"):
        assert financial_formula not in source


def test_spu_roi_js_shop_switch_listener_before_early_return():
    """Both picker surfaces work while no valid shop has been selected."""
    page = _react_profitability_source("index.tsx")
    assert "value={`choice:${allShops ? ALL_SHOPS : shop?.id ?? ''}`}" in page
    assert "typeof key === 'string'" in page and "changeShop(key.slice(7))" in page
    assert "Boolean(shops.data && !hasShopScope)" in page and "onPress={() => changeShop(row.id)}" in page
    assert "url.searchParams.set('shop_pk', id)" in page and "url.searchParams.delete('spu_ids')" in page
    assert "spuIds: [], shopPk: id" in page and "query.datesTouched" in page
    # 枚举映射请求只服务已删除的行内盈利查证面板，页面不再发起。
    assert "'/v2/config/enum-map'" not in page
    assert "shopRevision" in page and "店铺读取失败" in page
    assert "shops.loading || blocked" in page
    for obsolete in ("REDIRECT_COUNTDOWN_SEC", "秒后自动返回首页", "showToast"):
        assert obsolete not in page


def test_spu_roi_page_no_old_columns(api_client, readonly_key):
    _spu_react_document(api_client, readonly_key)
    table = _react_profitability_source("ProfitabilityTable.tsx")
    block = table.split("export const columns = [", 1)[1].split("] as const", 1)[0]
    labels = re.findall(r"\['([^']+)', '[^']+'\]", block)
    assert labels == ["广告消耗", "广告实际ROI", "广告保本ROI", "总单量", "当前净利润", "净利润", "退款率%", "有效单量", "单量有效率%", "全损率%", "取消率%", "有效销售"]
    assert 'id="spu_id"' in table and 'isRowHeader' in table and '>商品</Table.Column>' in table
    for retired in ("实际ROI", "保本ROI", "销售$", "有效销售$", "退货$", "取消单量", "退货率%", "全损退款$", "关联广告数"):
        assert retired not in labels
    assert "col-hidden" not in table


def test_spu_roi_heroui_does_not_mark_loss_rows_with_borders():
    table = _react_profitability_source("ProfitabilityTable.tsx")
    css = _react_profitability_source("profitability.css")
    assert "erp-profit-loss" not in table + css
    assert "inset 3px 0 var(--danger)" not in css
    assert "field === 'net_profit' && row.profit_status === 'loss'" in table


def test_spu_roi_heroui_fills_container_width():
    table = _react_profitability_source("ProfitabilityTable.tsx")
    css = _react_profitability_source("profitability.css")
    assert "<Table.ScrollContainer" in table and "erp-table-content w-full" in table
    assert ":has(> .erp-profit-frozen)" in css and "translateX(var(--spu-scroll-x" in css
    assert "layout={PinnedColumnsLayout}" in table and "overflow: auto" in css


def test_spu_roi_table_wrap_content_insets_match_toolbar():
    """Filter and detail content stay aligned; profile-specific cards are tested in React."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    page = _react_profitability_source("index.tsx")
    css = _react_profitability_source("profitability.css")
    workspace = (root / "frontend/src/app/workspace.css").read_text(encoding="utf-8")
    assert 'className="erp-page"' in page
    sections = re.findall(r"<section\b[^>]*>", page)
    for label in ("店铺、日期与 SPU 筛选", "商品经营明细"):
        section = next((tag for tag in sections if f'aria-label="{label}"' in tag), None)
        assert section is not None, label
    assert "<Selection " in page and "<Summary " in page
    panel = re.search(r"\.erp-panel\s*\{([^}]*)\}", workspace)
    assert panel is not None and re.search(r"\bpadding\s*:", panel[1])
    assert "min-width: 0" in panel[1] and "background: var(--surface)" in panel[1]
    controls = re.search(r"\.erp-profit-controls\s*\{([^}]*)\}", css)
    assert controls is not None and not re.search(r"\bpadding(?:-inline|-left|-right)?\s*:", controls[1])
    grid = re.search(r"\.erp-profit-grid\s*\{([^}]*)\}", css)
    assert grid is not None and "max-width: 100%" in grid[1]
    # Local content may indent inside a panel (for example freshness details).
    # Only container margins can shift the shared filter/detail content edges.
    horizontal_margin = r"(?:^|;)\s*margin(?:-(?:inline(?:-start|-end)?|left|right))?\s*:"
    for selector, declarations in (
        (".erp-panel", panel[1]),
        (".erp-profit-controls", controls[1]),
        (".erp-profit-grid", grid[1]),
    ):
        assert not re.search(horizontal_margin, declarations), selector
    assert "max-width: 100%" in (root / "frontend/src/shared/tables.css").read_text(encoding="utf-8")
