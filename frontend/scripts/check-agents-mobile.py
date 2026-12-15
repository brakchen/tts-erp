import json
from pathlib import Path

from playwright.sync_api import sync_playwright

dist = Path("dist")
main = json.loads((dist / ".vite/manifest.json").read_text())["src/main.tsx"]
boot = {
    "rootPath": "/tts",
    "pageId": "daily-video-devices",
    "releaseId": "TEST",
    "roleCapabilities": {"admin": True, "readwrite": True},
    "navigation": [
        {
            "id": "daily-video-devices",
            "label": "设备绑定",
            "group": "TEST",
            "href": "/tts/devices",
        }
    ],
}
html = (
    '<meta name="viewport" content="width=device-width,initial-scale=1"><div id="frontend-root"></div><script type="application/json" id="frontend-bootstrap">'
    + json.dumps(boot)
    + "</script>"
    + "".join('<link rel="stylesheet" href="/' + x + '">' for x in main.get("css", []))
    + '<script type="module" src="/'
    + main["file"]
    + '"></script>'
)
host = {
    "agentId": "TEST",
    "displayName": "TEST-LONG-NAME-" * 4,
    "shopPks": [4],
    "devices": [],
    "status": "active",
    "hostOnline": True,
    "onlineCount": 1,
    "scan": "ok",
    "os": "Windows",
    "configState": "pending",
}


def mock(route):
    path = route.request.url.split("test.invalid/")[-1]
    if path == "tts/devices":
        return route.fulfill(content_type="text/html", body=html)
    if path.startswith("assets/") and ".." not in path:
        return route.fulfill(path=dist / path)
    data = {"items": []}
    if "channel-accounts" in path:
        data = [
            {"id": 4, "shop_alias": "TEST", "shop_id": "TEST", "account_name": None}
        ]
    if "device-agents" in path:
        data = host if path.endswith("/TEST") else {"items": [host], "total": 1}
    route.fulfill(json=data)


with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge")
    page = browser.new_page(
        viewport={"width": 375, "height": 812}, is_mobile=True, has_touch=True
    )
    page.set_default_timeout(7000)
    page.route("**/*", mock)
    page.on("pageerror", lambda e: print(e))
    page.goto("https://test.invalid/tts/devices")
    for name in [
        "客户机",
        "查看详情",
        "返回列表",
        "配对客户机",
        "取消",
        "设备绑定",
        "新增绑定",
    ]:
        try:
            page.get_by_role("button", name=name, exact=True).first.tap()
        except Exception:
            print(page.locator("body").inner_text()[:300])
            raise
        page.wait_for_timeout(300)
        width = page.evaluate("document.documentElement.scrollWidth")
        print(name, width)
        assert width <= 375
    browser.close()
