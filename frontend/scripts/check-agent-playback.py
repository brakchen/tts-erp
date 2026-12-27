import json
import os
import re
import subprocess
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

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
boot["navigation"].append(
    {"id": "daily-video", "label": "每日发布", "group": "TEST", "href": "/tts/daily"}
)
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
    if "device-bindings" in path:
        data = {
            "items": [
                {
                    "deviceSerial": "TEST1234",
                    "shopPk": 4,
                    "machineLabel": "TEST",
                    "machineIndex": 1,
                    "enabled": True,
                    "rowVersion": 1,
                    "updatedAt": "2026-01-01T00:00:00Z",
                    "canControl": True,
                    "transport": "agent-stream-v1",
                }
            ]
        }
    if path.endswith("device-control/session"):
        data = {
            "transport": "agent-stream-v1",
            "sessionId": "00000000-0000-4000-8000-000000000001",
            "deviceSerial": "TEST1234",
            "generation": 1,
            "mode": "idle",
            "expiresAt": "2035-01-01T00:01:30Z",
            "ticketExpiresAt": "2035-01-01T00:00:30Z",
            "gatewayUrl": "wss://test.invalid/v2/device-agents/viewer",
            "ticket": "T" * 43,
        }
    if path.endswith("/release"):
        released.append(True)
    if "scrcpy-server" in path:
        raise AssertionError()
    route.fulfill(json=data)


released = []
messages = []
sockets = []


def connect(ws):
    sockets.append(ws)
    ws.on_message(lambda msg: messages.append(json.loads(msg)))


def picture(w, h, version):
    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c=red:size={w}x{h}",
            "-frames:v",
            "1",
            "-c:v",
            "libx264",
            "-tune",
            "zerolatency",
            "-f",
            "h264",
            "pipe:1",
        ]
    )
    units = [u for u in re.split(b"\x00\x00+\x01", raw) if u]
    start = bytes([0, 0, 0, 1])
    sps = next(u for u in units if u[0] & 31 == 7)
    ws = sockets[0]
    ws.send(
        json.dumps(
            {
                "type": "meta",
                "displayVersion": version,
                "flowControl": "ack-v1",
                "width": w,
                "height": h,
                "codec": "avc1." + sps[1:4].hex(),
                "rotation": 0,
            }
        )
    )
    for kind, types in [(1, (7, 8)), (2, (5,))]:
        ws.send(
            bytes([kind])
            + bytes(8)
            + b"".join(start + u for u in units if u[0] & 31 in types)
        )


def check_fullscreen_keyboard(page):
    page.set_viewport_size({"width": 360, "height": 640})
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="连接详情").tap()
    dialog.get_by_role("button", name="全屏", exact=True).tap()
    page.wait_for_function("() => document.fullscreenElement?.matches('.rc-dialog')")
    dialog.get_by_role("button", name="文字", exact=True).tap()
    field = dialog.get_by_label("发送文字到手机")
    expect(field).to_be_focused()
    field.fill("测试")
    send = dialog.get_by_role("button", name="发送文字", exact=True)
    initial = send.bounding_box()
    assert initial["y"] > 372, initial

    # Android's keyboard changes the visual viewport only. Keep the real UA
    # fullscreen rule and the 640px layout viewport in effect throughout.
    page.evaluate("""() => {
        Object.defineProperty(visualViewport, 'height', {value: 372, configurable: true});
        visualViewport.dispatchEvent(new Event('resize'));
    }""")
    page.wait_for_function("""() => {
        const rect = document.querySelector('.rc-compose button').getBoundingClientRect();
        return rect.height > 0 && rect.bottom <= visualViewport.height + 1;
    }""")
    assert dialog.bounding_box()["height"] == 640
    for control in (dialog.get_by_role("button", name="收起", exact=True), field, send):
        box = control.bounding_box()
        assert 0 <= box["y"] < box["y"] + box["height"] <= 373, box
        assert 0 <= box["x"] < box["x"] + box["width"] <= 361, box

    field.blur()
    page.evaluate("""() => {
        delete visualViewport.height;
        visualViewport.dispatchEvent(new Event('resize'));
    }""")
    page.wait_for_function(
        """y => Math.abs(document.querySelector('.rc-compose button')
            .getBoundingClientRect().y - y) < 1""",
        arg=initial["y"],
    )
    expect(field).to_have_value("测试")
    dialog.get_by_role("button", name="连接详情").tap()
    dialog.get_by_role("button", name="退出全屏", exact=True).tap()
    page.wait_for_function("() => !document.fullscreenElement")
    print("Fullscreen text controls visible at 360x640 -> 360x372 -> 360x640")


with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge")
    page = browser.new_page(
        viewport={"width": 375, "height": 812}, is_mobile=True, has_touch=True
    )
    page.set_default_timeout(7000)
    page.route("**/*", mock)
    page.on("pageerror", lambda e: print(e))
    page.route_web_socket("wss://test.invalid/v2/device-agents/viewer", connect)
    page.goto("https://test.invalid/tts/devices")
    page.locator("button:visible").filter(has_text="远程操控").first.tap()
    page.wait_for_timeout(500)
    assert messages == [{"type": "attach", "ticket": "T" * 43}], messages
    for version, (w, h) in enumerate([(640, 360), (360, 640)], 1):
        picture(w, h, version)
        page.wait_for_function(
            "w=>{const c=document.querySelector('canvas');return c?.width===w && c.getContext('2d').getImageData(1,1,1,1).data[0]>200}",
            arg=w,
        )
        assert [m for m in messages if m["type"] == "videoAck"] == [
            {"type": "videoAck", "count": n} for n in range(1, version + 1)
        ]
        canvas = page.locator("canvas").first
        rect = canvas.bounding_box()
        page.touchscreen.tap(
            rect["x"] + rect["width"] / 2, rect["y"] + rect["height"] / 2
        )
        page.wait_for_timeout(250)
        assert (
            messages[-1]["phase"] == "up" and messages[-1]["displayVersion"] == version
        )
        assert abs(messages[-1]["x"] - 0.5) < 0.02
        # Touch gestures leave the local keyboard closed. A desktop click
        # focuses the keyboard bridge before we test physical key input.
        page.mouse.click(rect["x"] + rect["width"] / 2, rect["y"] + rect["height"] / 2)
        expect(page.get_by_label("手机键盘输入")).to_be_focused()
        page.keyboard.type("a")
        page.wait_for_timeout(100)
        assert messages[-1]["type"] == "text" and messages[-1]["text"] == "a"
        page.keyboard.type("A ")
        assert messages[-1]["type"] == "text" and messages[-1]["text"] == " "
        page.keyboard.press("Backspace")
        assert messages[-1]["key"] == "backspace"
        page.keyboard.press("Enter")
        assert messages[-1]["key"] == "enter"
        before = len(messages)
        page.evaluate(
            """() => {
                const input = document.querySelector('input[aria-label="手机键盘输入"]');
                input.dispatchEvent(new KeyboardEvent('keydown', {
                    key: 'n', isComposing: true, bubbles: true, cancelable: true,
                }));
            }"""
        )
        page.wait_for_timeout(50)
        assert len(messages) == before
        page.evaluate(
            """() => {
                const input = document.querySelector('input[aria-label="手机键盘输入"]');
                input.value = '闹';
                input.dispatchEvent(new CompositionEvent('compositionend', {
                    data: '闹', bubbles: true,
                }));
            }"""
        )
        assert messages[-1]["type"] == "text" and messages[-1]["text"] == "闹"
        assert page.locator("input[aria-label='手机键盘输入']").input_value() == ""
        page.evaluate(
            """() => {
                const input = document.querySelector('input[aria-label="手机键盘输入"]');
                const transfer = new DataTransfer();
                transfer.setData('text/plain', '粘贴 文字');
                input.dispatchEvent(new ClipboardEvent('paste', {
                    clipboardData: transfer, bubbles: true, cancelable: true,
                }));
            }"""
        )
        assert messages[-1]["type"] == "text" and messages[-1]["text"] == "粘贴 文字"
        before = len(messages)
        long_text = "🙂" * 301
        page.evaluate(
            """(text) => {
                const input = document.querySelector('input[aria-label="手机键盘输入"]');
                const transfer = new DataTransfer();
                transfer.setData('text/plain', text);
                input.dispatchEvent(new ClipboardEvent('paste', {
                    clipboardData: transfer, bubbles: true, cancelable: true,
                }));
            }""",
            long_text,
        )
        page.wait_for_timeout(100)
        chunks = [m["text"] for m in messages[before:] if m.get("type") == "text"]
        assert chunks == ["🙂" * 300, "🙂"], chunks
        page.get_by_role("button", name="文字", exact=True).tap()
        page.get_by_label("发送文字到手机").fill("批量 文字")
        page.get_by_role("button", name="发送文字", exact=True).click()
        assert messages[-1]["type"] == "text" and messages[-1]["text"] == "批量 文字"
        page.get_by_role("button", name="收起", exact=True).tap()
        page.get_by_role("button", name="返回", exact=True).first.tap()
        page.wait_for_timeout(100)
        assert messages[-1]["key"] == "back"
        if evidence := os.environ.get("ASTRA_EVIDENCE"):
            page.screenshot(path=Path(evidence) / f"E12-synthetic-{w}x{h}.png")
        print(w, h, "decoded and touched")
    check_fullscreen_keyboard(page)
    page.get_by_role("button", name="关闭", exact=True).first.tap()
    page.wait_for_timeout(300)
    assert released
    browser.close()
