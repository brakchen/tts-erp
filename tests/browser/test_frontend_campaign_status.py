"""Current campaign observations remain distinct from historical ad metrics."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from playwright.sync_api import expect

pytestmark = [pytest.mark.domain_browser, pytest.mark.requires_browser]


@pytest.mark.parametrize("width", [375, 1440, 2560])
def test_campaign_status_and_sync_time_fit_historical_ad_table(
    frontend_browser_renderer: Any,
    browser_conftest: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    width: int,
) -> None:
    original = browser_conftest._mock_payload

    def payload(path: str, query: str = "") -> Any:
        data = deepcopy(original(path, query))
        if path.endswith("/v2/reporting/ad-daily"):
            item = data["items"][0]
            base = {
                "code": "paused",
                "label": "已暂停",
                "detail": None,
                "observedAt": "2026-11-29T06:10:00Z",
                "receivedAt": "2026-11-29T06:11:00Z",
                "isStale": False,
                "rawPrimaryStatus": "disable",
                "rawStatus": "campaign_disable",
                "rawOptStatus": "1",
            }
            states = [base, {**base, "code": "active", "label": "投放中", "isStale": True}, None]
            data["items"] = [
                {**item, "id": 900 + index, "campaign_id": f"TEST_STATUS_{index}", "campaignStatus": state}
                for index, state in enumerate(states)
            ]
            data["total"] = len(states)
        return data

    monkeypatch.setattr(browser_conftest, "_mock_payload", payload)
    page = frontend_browser_renderer.open("/v2/pages/ad-daily", width=width)
    table = page.get_by_role("grid", name="广告日明细")
    expect(table.get_by_text("已暂停", exact=True)).to_be_visible()
    expect(table.get_by_text("上次：投放中", exact=True)).to_be_visible()
    expect(table.get_by_text("状态更新滞后", exact=True)).to_be_visible()
    expect(table.get_by_text("尚未同步", exact=True)).to_be_visible()
    expect(table.locator("time")).to_have_count(2)
    expect(table.locator("time").first).to_have_attribute("datetime", "2026-11-29T06:10:00Z")
    assert table.locator("time").first.evaluate(
        "el => el.getBoundingClientRect().height <= parseFloat(getComputedStyle(el).lineHeight) + 1"
    ), "The sync timestamp must remain one readable line inside the scrollable table"
    expect(page.get_by_text("计划状态每 10 分钟同步一次", exact=False)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1")
    page.screenshot(path=str(tmp_path / f"campaign-status-{width}.png"), full_page=True)
    scroll = page.get_by_role("region", name="广告明细表格滚动区域")
    scroll.evaluate("el => { el.scrollLeft = el.scrollWidth; }")
    page.screenshot(path=str(tmp_path / f"campaign-status-{width}-details.png"), full_page=True)
