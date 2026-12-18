"""真机验收测试的浏览器/ADB 页面流程与 WebSocket 帧断言 helper（由 tests/e2e/test_device_agent_real_e2e.py 无损拆分而来）。"""


from __future__ import annotations

import json
import re
import time
import xml.etree.ElementTree as ET
from contextlib import suppress

from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.e2e._harness import SERIAL, Adb, _http_json


def _login(page, base_url: str, username: str, password: str) -> dict:
    response = page.goto(
        base_url + "/v2/pages/daily-video-devices",
        wait_until="domcontentloaded",
        timeout=90000,
    )
    assert response is not None and response.status in (200, 302), response
    page.wait_for_url(re.compile(r"/v2/auth/login"), timeout=90000)
    form = page.get_by_role("form", name="登录表单")
    form.locator('input[name="username"]').fill(username)
    form.locator('input[name="password"]').fill(password)
    with page.expect_response(
        lambda r: r.url.endswith("/v2/auth/login") and r.request.method == "POST",
        timeout=90000,
    ) as info:
        form.get_by_role("button", name=re.compile(r"^登录")).click()
    status = info.value.status
    assert status == 200, f"login failed: {status}"
    page.wait_for_url(
        lambda url: "/v2/auth/login" not in url
        and "/v2/pages/daily-video-devices" in url,
        timeout=90000,
    )
    _wait_page_ready(page)
    page.get_by_text("设备绑定管理").first.wait_for(state="visible")
    me = page.evaluate(
        "async () => (await fetch('/v2/auth/me', {credentials: 'same-origin'})).json()"
    )
    return {"url": page.url, "title": page.title(), "loginStatus": status, "me": me}


def _wait_page_ready(page) -> None:
    page.locator("#frontend-root main").wait_for(state="visible", timeout=90000)
    with suppress(Exception):
        page.locator("[data-page-skeleton]").wait_for(state="hidden", timeout=30000)


def _create_binding_ui(page, serial: str, machine_label: str, shop_id: str) -> dict:
    _wait_page_ready(page)
    page.get_by_role("button", name="新增绑定").click()
    form = page.get_by_role("form", name="设备绑定表单")
    form.wait_for(state="visible")
    form.locator('input[name="deviceSerial"]').fill(serial)
    # HeroUI Select: open by label, choose the TEST_ shop option.
    form.get_by_label("绑定店铺").click()
    option = page.get_by_role("option", name=re.compile(re.escape(shop_id)))
    option.wait_for(state="visible")
    option.click()
    form.locator('input[name="machineLabel"]').fill(machine_label)
    form.locator('input[name="machineIndex"]').fill("1")
    form.get_by_role("button", name="保存").click()
    form.wait_for(state="hidden", timeout=60000)
    page.locator("[role=row]", has_text=serial).wait_for(state="visible", timeout=60000)
    return {
        "serial": serial,
        "machineLabel": machine_label,
        "shopOption": shop_id,
    }


def _canvas_stats(page) -> dict | None:
    return page.evaluate(
        """() => {
            const dialog = document.querySelector('[role="dialog"]');
            if (!dialog) return null;
            const canvas = dialog.querySelector('canvas');
            if (!canvas || !canvas.width || !canvas.height) return null;
            const ctx = canvas.getContext('2d');
            if (!ctx) return null;
            const data = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
            let nonBlack = 0, sampled = 0, sum = 0;
            const colors = new Set();
            const step = Math.max(1, Math.floor((data.length / 4) / 4000));
            for (let px = 0; px < data.length / 4; px += step) {
                const i = px * 4;
                const r = data[i], g = data[i + 1], b = data[i + 2];
                const total = r + g + b;
                sum += total;
                if (total > 36) nonBlack += 1;
                if (colors.size < 128) colors.add((r >> 4) << 8 | (g >> 4) << 4 | (b >> 4));
                sampled += 1;
            }
            return {
                width: canvas.width,
                height: canvas.height,
                sampled,
                nonBlack,
                non_black_ratio: sampled ? nonBlack / sampled : 0,
                mean: sampled ? sum / (sampled * 3) : 0,
                colors: colors.size,
            };
        }"""
    )


def _ws_summary(websockets: list[dict]) -> list[dict]:
    return [
        {
            "url": w["url"],
            "meta": w.get("meta"),
            "metas": w.get("metas", []),
            "recvBinary": w["recv_binary"],
            "sentBinary": w["sent_binary"],
            "sentText": len(w["sent_text"]),
            "recvText": len(w["recv_text"]),
        }
        for w in websockets
    ]


def _bounds(node: ET.Element) -> tuple[int, int, int, int]:
    match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.attrib.get("bounds", ""))
    assert match, node.attrib
    return tuple(int(match.group(i)) for i in range(1, 5))  # type: ignore[return-value]


def _find_search_bar(root: ET.Element) -> ET.Element | None:
    for node in root.iter("node"):
        if node.attrib.get("resource-id") == "android:id/input" and "搜索" in node.attrib.get("text", ""):
            return node
    return None


def _focused_edit(root: ET.Element) -> ET.Element | None:
    for node in root.iter("node"):
        cls = node.attrib.get("class", "")
        if "EditText" in cls:
            return node
    return None


def _edit_text(adb: Adb) -> str:
    root = adb.dump_ui(attempts=4)
    edit = _focused_edit(root)
    if edit is None:
        return ""
    return edit.attrib.get("text", "")


def _wait_edit_text(adb: Adb, expected: str, timeout: float = 60) -> str:
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        try:
            last = _edit_text(adb)
        except AssertionError as exc:
            last = str(exc)
            time.sleep(0.4)
            continue
        if last == expected:
            return last
        time.sleep(0.4)
    raise AssertionError(f"EditText text={last!r}, expected={expected!r}")


def _poll_edit_text(adb: Adb, expected: str, timeout: float = 12) -> str:
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        try:
            last = _edit_text(adb)
        except AssertionError as exc:
            last = f"dump_error: {exc}"
        if last == expected:
            return last
        time.sleep(0.4)
    return last


def _focus_settings_search_adb(adb: Adb) -> dict:
    adb.launch_settings()
    last = ""
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            ui = adb.dump_ui(attempts=10)
            if _focused_edit(ui) is not None:
                return {"alreadyFocused": True}
            node = _find_search_bar(ui)
            assert node is not None, "Settings search bar not found"
            x1, y1, x2, y2 = _bounds(node)
            cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
            adb.shell(f"input tap {cx} {cy}")
            wait_until = time.monotonic() + 15
            while time.monotonic() < wait_until:
                ui2 = adb.dump_ui(attempts=4)
                edit = _focused_edit(ui2)
                if edit is not None:
                    return {
                        "tap": [cx, cy],
                        "editClass": edit.get("class"),
                        "editFocused": edit.get("focused"),
                    }
                time.sleep(0.3)
        except AssertionError as exc:
            last = str(exc)
        time.sleep(0.3)
    raise AssertionError(f"could not focus settings search via adb: {last}")


def _record_ws_frame(info: dict, payload, direction: str) -> None:
    binary = isinstance(payload, (bytes, bytearray))
    if direction == "recv":
        if binary:
            info["recv_binary"] = int(info.get("recv_binary", 0)) + 1
        else:
            with suppress(Exception):
                msg = json.loads(str(payload))
                if isinstance(msg, dict) and msg.get("type") == "meta":
                    info["meta"] = msg
    elif not binary:
        info["sent_text"] = int(info.get("sent_text", 0)) + 1


def _viewer_sockets(websockets: list[dict]) -> list[dict]:
    return [w for w in websockets if w["url"].endswith("/v2/device-agents/viewer")]


def _latest_meta(websockets: list[dict]) -> dict | None:
    sockets = _viewer_sockets(websockets)
    for item in reversed(sockets):
        if item.get("meta"):
            return item["meta"]
    return None


def _recent_sent_texts(websockets: list[dict], limit: int = 12) -> list[str]:
    values: list[str] = []
    for ws in _viewer_sockets(websockets):
        for payload in ws.get("sent_text", []):
            with suppress(Exception):
                msg = json.loads(payload)
                if isinstance(msg, dict) and msg.get("type") == "text":
                    values.append(str(msg.get("text")))
    return values[-limit:]


def _wait_viewer_meta(websockets: list[dict], predicate, timeout: float = 12) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = _latest_meta(websockets)
        if last is not None and predicate(last):
            return last
        time.sleep(0.25)
    raise AssertionError(f"viewer meta condition not met: last={last}")


def _open_control_dialog(page_obj) -> object:
    row = page_obj.locator("[role=row]", has_text=SERIAL)
    row.wait_for(state="visible", timeout=90000)
    button = row.get_by_role("button", name="远程操控")
    button.wait_for(state="visible", timeout=30000)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if button.is_enabled():
            break
        page_obj.wait_for_timeout(200)
    assert button.is_enabled(), "远程操控 button disabled"
    button.click()
    dialog = page_obj.get_by_role("dialog")
    dialog.wait_for(state="visible", timeout=30000)
    return dialog


def _lease_row(db_engine) -> dict | None:
    with Session(db_engine) as session:
        row = session.execute(
            text(
                "SELECT session_id, generation, expires_at, holder_actor "
                "FROM publishing.daily_device_control_leases WHERE device_serial = :s"
            ),
            {"s": SERIAL},
        ).first()
    if row is None:
        return None
    return {
        "sessionId": str(row[0]),
        "generation": int(row[1]),
        "expiresAt": row[2].isoformat(),
        "holderActor": row[3],
    }


def _wait_no_control(adb: Adb, db_engine, base_url: str, timeout: float = 30) -> dict:
    deadline = time.monotonic() + timeout
    health = None
    lease_count = None
    procs = []
    while time.monotonic() < deadline:
        with Session(db_engine) as session:
            lease_count = int(
                session.execute(
                    text(
                        "SELECT count(*) FROM publishing.daily_device_control_leases "
                        "WHERE device_serial = :s"
                    ),
                    {"s": SERIAL},
                ).scalar_one()
            )
        _, health = _http_json(base_url + "/__e2e__/health")
        procs = [p for p in adb.scrcpy_processes() if p["session_jar"]]
        if lease_count == 0 and health.get("streams") == 0 and not procs:
            return {"leaseCount": lease_count, "health": health, "scrcpy": procs}
        time.sleep(0.3)
    raise AssertionError(
        f"control cleanup not reached: lease={lease_count} health={health} procs={procs}"
    )


def _close_dialog_verified(dialog, adb: Adb, db_engine, base_url: str) -> dict:
    dialog.get_by_role("button", name="关闭").click()
    dialog.wait_for(state="hidden", timeout=30000)
    return _wait_no_control(adb, db_engine, base_url)


def _wait_focus_contains(adb: Adb, needle: str, timeout: float = 30) -> str:
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        last = adb.focus()
        if needle in last:
            return last
        time.sleep(0.3)
    raise AssertionError(f"focus did not contain {needle!r}: {last}")


def _canvas_viewport_point(page, width: int, height: int, u: float, v: float) -> tuple[float, float]:
    return page.evaluate(
        """({w, h, u, v}) => {
            const dialog = document.querySelector('[role="dialog"]');
            const canvas = dialog.querySelector('canvas');
            const rect = canvas.getBoundingClientRect();
            const scale = Math.min(rect.width / w, rect.height / h);
            const left = rect.left + (rect.width - w * scale) / 2;
            const top = rect.top + (rect.height - h * scale) / 2;
            return [left + u * w * scale, top + v * h * scale];
        }""",
        {"w": width, "h": height, "u": u, "v": v},
    )
