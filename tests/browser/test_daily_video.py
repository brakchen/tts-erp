"""Compiled daily page; canned reads and narrowly intercepted inert commands.

These cases exercise browser layout/focus and client gates. Real authorization,
state transitions and physical devices remain the API/executor tests' concern.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import pytest
from playwright.sync_api import expect
from render_support import overflow_report

from tests.support.page_readiness import wait_canned_page

pytestmark = [pytest.mark.domain_browser, pytest.mark.requires_browser]
EXAMPLE = Path(__file__).resolve().parents[2] / "frontend/src/pages/daily-video/contract.example.json"


@pytest.fixture
def daily_state(browser_conftest, monkeypatch):
    state = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    original = browser_conftest._mock_payload
    hold_path = "/v2/daily-video/holds/" + state["hold"]["incidentId"]

    def payload(path, query=""):
        if path == "/v2/daily-video/holds":
            return {**state["page"], "items": [state["hold"]]}
        if path == hold_path:
            return state["hold"]
        return original(path, query)

    monkeypatch.setattr(browser_conftest, "_mock_payload", payload)
    return state


def assert_layout(page):
    report = overflow_report(page)
    assert report["scrollWidth"] <= report["clientWidth"] + 2, report
    assert not report["offenders"], report


def open_daily(renderer, prefix="", width=768, query=""):
    page = renderer.open(f"{prefix}/v2/pages/daily-video{query}", width=width, height=1000)
    wait_canned_page(page, "daily-video")
    return page


def fulfill_hold_command(renderer, page, route, state, commands, *, status=200):
    """Only these two loopback canned POSTs may leave the readonly request log."""
    request = route.request
    parsed = urlsplit(request.url)
    origin = urlsplit(page.url)
    suffix = parsed.path.removeprefix("/tts")
    base = "/v2/daily-video/holds/" + state["hold"]["incidentId"]
    assert parsed.hostname in {"127.0.0.1", "localhost"} and parsed.netloc == origin.netloc
    assert request.method == "POST" and suffix in {base + "/ack", base + "/request-recheck"}
    assert request.headers.get("x-requested-with") == "tts-erp"
    body = request.post_data_json
    assert str(UUID(body["requestId"])) == body["requestId"]
    assert body["expectedVersion"] == state["hold"]["rowVersion"]
    if suffix.endswith("/ack"):
        assert set(body) == {"requestId", "expectedVersion"}
        state["hold"].update(status="acknowledged", statusLabel="TEST 已接手，仍待人工",
                             acknowledgedAt=state["page"]["serverTime"], allowedActions=["request_recheck"])
    else:
        assert set(body) == {"requestId", "expectedVersion", "controlReturned"}
        assert body["controlReturned"] is True
        state["hold"].update(status="resolution_check_requested", statusLabel="TEST 等待执行者检查",
                             recheckRequestedAt=state["page"]["serverTime"], allowedActions=[])
    state["hold"]["rowVersion"] += 1
    commands.append((suffix, body))
    response = state["hold"] if status == 200 else {"detail": "TEST_PRIVATE_DIAGNOSTIC"}
    route.fulfill(status=status, content_type="application/json", body=json.dumps(response))
    # A response was fulfilled locally; nothing was sent to a server or device.
    recorded = f"{request.method} {request.url}"
    assert recorded in renderer.write_requests
    renderer.write_requests.remove(recorded)


@pytest.mark.parametrize("width,prefix", [(390, ""), (768, "/tts"), (1440, "/tts")])
def test_daily_page_layout_navigation_and_independent_facts(frontend_browser_renderer, tmp_path, width, prefix):
    example = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    page = open_daily(frontend_browser_renderer, prefix, width)
    expect(page.get_by_role("heading", level=1, name="每日发布", exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="每日视频发布与挂链", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="通知与运行配置")).to_have_attribute("href", f"{prefix}/v2/pages/runtime-configs")
    expect(page.get_by_text("TEST_account", exact=True)).to_be_visible()
    expect(page.get_by_text("通知重试中", exact=True)).to_be_visible()
    assert_layout(page)

    if width < 1024:
        navigation_trigger = page.get_by_role("button", name="打开主导航")
        navigation_trigger.click()
    navigation = page.get_by_role("navigation", name="主导航", exact=True)
    expect(navigation.get_by_role("link", name="每日发布", exact=True)).to_have_attribute("href", f"{prefix}/v2/pages/daily-video")
    expect(navigation.locator('[aria-current="page"]')).to_have_attribute("href", f"{prefix}/v2/pages/daily-video")
    if width < 1024:
        page.keyboard.press("Escape")
        page.get_by_role("dialog").wait_for(state="hidden")
        # Same restoration contract as test_navigation_drawer_theme_and_focus:
        # hidden can precede FocusScope's deferred focus restoration.
        expect(navigation_trigger).to_be_focused()

    trigger = page.get_by_role("button", name="查看批次 " + example["batch"]["batchId"], exact=True)
    grid = page.get_by_role("grid", name="每日视频批次", exact=True)
    row = grid.get_by_role("row").filter(has=trigger)
    table_scroll = page.get_by_role("region", name="每日批次表格滚动区域", exact=True)
    # Enter the grid through its real tab stop. Directly focusing a child in
    # keyboard modality does not update React Aria's focusedKey, so the grid
    # may correctly restore the previously focused row over that child.
    table_scroll.focus()
    expect(table_scroll).to_be_focused()
    page.keyboard.press("Tab")
    expect(row).to_be_focused()
    # ArrowRight moves row -> first cell -> subsequent cells. The last cell
    # owns focusMode="child", so its first button receives keyboard focus.
    for _ in range(row.locator('[role="rowheader"], [role="gridcell"]').count()):
        page.keyboard.press("ArrowRight")
    expect(trigger).to_be_focused()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name="批次详情", exact=True)
    expect(dialog).to_be_visible()
    metrics = dialog.get_by_label("服务端批次统计", exact=True)
    for label, value in (("计划视频", "30"), ("已提交", "20"), ("平台已确认", "15"), ("挂链已确认", "9")):
        expect(metrics.locator("div").filter(has=page.get_by_text(label, exact=True)).locator("dd")).to_have_text(value)
    expect(dialog.get_by_text("尚未收尾", exact=True)).to_be_visible()
    videos = dialog.get_by_role("grid", name="批次视频明细", exact=True)
    for text in ("TEST_video.mp4", "待确认", "尚未挂链", "原声回落"):
        expect(videos.get_by_text(text, exact=True)).to_be_visible()
    scroll = dialog.get_by_role("region", name="视频明细滚动区域", exact=True)
    assert scroll.evaluate("el => el.scrollWidth > el.clientWidth")
    scroll.evaluate("el => { el.scrollLeft = 120; }")
    assert scroll.evaluate("el => el.scrollLeft > 0")
    # HeroUI's finite entering animation scales the positioning container to
    # 105%. Capture with Playwright's existing disabled-animation mode first,
    # which completes finite animations before measuring the final layout.
    page.screenshot(path=str(tmp_path / f"TEST_daily_detail_{width}.png"), animations="disabled", full_page=True)
    box = dialog.bounding_box()
    assert box and box["x"] >= -2 and box["x"] + box["width"] <= width + 2
    assert_layout(page)
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    assert not frontend_browser_renderer.write_requests


def test_daily_captcha_ack_and_explicit_handover_preserve_hold(frontend_browser_renderer, daily_state):
    page = open_daily(frontend_browser_renderer, "/tts")
    commands = []
    incident = daily_state["hold"]["incidentId"]
    page.route(f"**/v2/daily-video/holds/{incident}/*",
               lambda route: fulfill_hold_command(frontend_browser_renderer, page, route, daily_state, commands))
    page.get_by_role("button", name="我来处理", exact=True).click()
    expect(page.get_by_role("heading", name=re.compile("TEST 已接手，仍待人工"))).to_be_visible()
    expect(page.get_by_text("人工处理期间不收尾", exact=True)).to_be_visible()
    assert len(commands) == 1 and daily_state["hold"]["status"] != "resolved"

    page.get_by_role("button", name="已处理，请检查", exact=True).click()
    handover = page.get_by_role("dialog", name="交还手机控制权", exact=True)
    expect(handover.get_by_text(re.compile("停止手动操作手机"))).to_be_visible()
    assert len(commands) == 1
    handover.get_by_role("button", name="暂不交还", exact=True).click()
    expect(handover).to_be_hidden()
    assert len(commands) == 1
    page.get_by_role("button", name="已处理，请检查", exact=True).click()
    handover.get_by_role("button", name="确认交还并请求检查", exact=True).click()
    expect(page.get_by_role("heading", name=re.compile("TEST 等待执行者检查"))).to_be_visible()
    expect(page.get_by_text("人工处理期间不收尾", exact=True)).to_be_visible()
    assert len(commands) == 2 and daily_state["hold"]["status"] != "resolved"
    assert commands[1][1]["expectedVersion"] == 4
    expect(page.get_by_role("button", name="已处理，请检查", exact=True)).to_have_count(0)


def test_daily_readonly_bootstrap_and_server_actions_never_write(frontend_browser_renderer, daily_state):
    page = open_daily(frontend_browser_renderer, "/tts", 390)

    def readonly_document(route):
        response = route.fetch()
        def bootstrap(match):
            value = json.loads(match.group(2))
            value["roleCapabilities"] = {"readwrite": False, "admin": False}
            return match.group(1) + json.dumps(value, ensure_ascii=False) + match.group(3)
        body, count = re.subn(r'(<script id="frontend-bootstrap"[^>]*>)(.*?)(</script>)',
                             bootstrap, response.text(), flags=re.DOTALL)
        assert count == 1
        route.fulfill(response=response, body=body)

    page.route("**/v2/pages/daily-video*", readonly_document)
    page.reload(wait_until="domcontentloaded")
    wait_canned_page(page, "daily-video")
    for text in ("我来处理", "已处理，请检查", "暂停此批次"):
        expect(page.get_by_role("button", name=text, exact=True)).to_be_disabled()
    daily_state["hold"]["allowedActions"] = []
    page.get_by_role("button", name="立即刷新", exact=True).click()
    expect(page.get_by_role("button", name="我来处理", exact=True)).to_have_count(0)
    expect(page.get_by_role("button", name="已处理，请检查", exact=True)).to_have_count(0)
    page.get_by_role("button", name="查看待办详情", exact=True).click()
    dialog = page.get_by_role("dialog", name="人工待办详情", exact=True)
    expect(dialog.get_by_text("TEST_account", exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    assert not frontend_browser_renderer.write_requests


def test_daily_unknown_command_reads_original_hold_without_replay(frontend_browser_renderer, daily_state):
    incident = daily_state["hold"]["incidentId"]
    page = open_daily(frontend_browser_renderer, "/tts", query=f"?incidentId={incident}")
    detail = page.get_by_role("dialog", name="人工待办详情", exact=True)
    expect(detail.get_by_text("TEST_account", exact=True)).to_be_visible()
    assert not frontend_browser_renderer.write_requests
    page.keyboard.press("Escape")
    expect(detail).to_be_hidden()
    commands = []
    page.route(f"**/v2/daily-video/holds/{incident}/ack",
               lambda route: fulfill_hold_command(frontend_browser_renderer, page, route, daily_state, commands, status=503))
    page.get_by_role("button", name="我来处理", exact=True).click()
    expect(page.get_by_role("button", name="查询当前事实", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="已处理，请检查", exact=True)).to_be_disabled()
    expect(page.get_by_text("TEST_PRIVATE_DIAGNOSTIC", exact=True)).to_have_count(0)
    page.get_by_role("button", name="查询当前事实", exact=True).click()
    expect(detail.get_by_role("heading", name=re.compile("TEST 已接手，仍待人工"))).to_be_visible()
    expect(detail.get_by_role("button", name="已处理，请检查", exact=True)).to_be_enabled()
    assert len(commands) == 1
