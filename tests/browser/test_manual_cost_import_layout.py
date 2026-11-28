"""The upload entry remains accessible in the compiled shared workbench."""

from __future__ import annotations

import pytest
from playwright.sync_api import expect
from render_support import overflow_report

pytestmark = [pytest.mark.domain_browser, pytest.mark.requires_browser]


@pytest.mark.parametrize("prefix", ["", "/tts"])
@pytest.mark.parametrize("width", [320, 375, 1440, 2560])
def test_upload_entry_layout(frontend_browser_renderer, tmp_path, prefix, width):
    page = frontend_browser_renderer.open(f"{prefix}/v2/pages/manual-costs", width=width)
    expect(page.get_by_text("支持单条修改和文件导入。")).to_have_count(0)
    expect(page.get_by_role("region", name="采购范围与筛选").get_by_role("group", name="工作台视图")).to_have_count(0)
    heading = page.get_by_role("heading", name="商品采购价明细")
    expect(heading).to_be_visible()
    views = page.get_by_role("group", name="工作台视图")
    expect(views.get_by_role("button", name="全部 SPU")).to_be_visible()
    expect(views.get_by_role("button", name="缺采购价候选")).to_be_visible()
    expect(views.get_by_role("button", name="最近提交")).to_be_visible()
    import_button = page.get_by_role("button", name="导入采购价", exact=True)
    expect(import_button).to_be_visible()
    expect(page.get_by_label("采购价 Excel 文件")).to_be_hidden()
    expect(page.get_by_role("heading", name="导入采购价")).to_have_count(0)
    expect(page.get_by_role("button", name="选择文件", exact=True)).to_have_count(0)
    expect(page.get_by_text("未选择文件", exact=True)).to_have_count(0)
    expect(page.get_by_text("选择订单包裹 .xlsx 文件，自动匹配店铺并更新采购价。")).to_have_count(0)
    expect(page.get_by_role("button", name="上传并预览")).to_have_count(0)
    expect(page.get_by_role("button", name="确认导入", exact=False)).to_have_count(0)
    report = overflow_report(page)
    assert report["scrollWidth"] <= report["clientWidth"] + 1, report
    assert not report["offenders"], report
    box = import_button.bounding_box()
    assert box is not None and box["width"] > 0 and box["height"] >= 30
    assert box["x"] >= 0 and box["x"] + box["width"] <= width + 1
    if width >= 1440:
        heading_box = heading.bounding_box()
        views_box = views.bounding_box()
        assert heading_box is not None and views_box is not None
        assert heading_box["x"] < views_box["x"] < box["x"]
        assert abs(heading_box["y"] - box["y"]) < 40
    page.evaluate("document.fonts.ready")
    page.screenshot(path=str(tmp_path / f"TEST_cost_import_{width}.png"), full_page=True)
