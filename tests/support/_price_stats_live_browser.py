"""真实浏览器驱动与 SPU ROI 页面断言 helpers（由 tests/support/spu_price_stats_live.py 无损拆分）。"""


from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

from tests.support._price_stats_live_specs import AuthMode, PriceScene, SeededShop

# 会话 cookie 名以 app 常量为唯一来源（生产与测试同为 tts_erp_session）。
from tts_erp_v2.middleware.session_auth import SESSION_COOKIE_NAME

# ─── 真实浏览器 ──────────────────────────────────────────────────────


# The React summary no longer shows coverage anywhere; the status span
# carries only the load state.
_SUMMARY_TEXT_JS = """() => document.getElementById('price-summary-status')?.textContent.trim() || ''"""


_PRICE_STATE_JS = """(expected) => {
  for (const key of Object.keys(expected.cells)) {
    const el = document.getElementById('price-' + key.replace('.', '-'));
    if (!el || el.textContent.trim() !== expected.cells[key]) return false;
  }
  const summary = (SUMMARY)();
  return summary.includes(expected.summary);
}""".replace('SUMMARY', _SUMMARY_TEXT_JS)


_SUMMARY_STATUS_JS = """(fragment) => (SUMMARY)().includes(fragment)""".replace(
    'SUMMARY', _SUMMARY_TEXT_JS
)


_SORT_NOTE_JS = """(fragment) => {
  const el = document.getElementById('sort-note');
  return Boolean(el) && el.textContent.includes(fragment);
}"""


_PRICE_CELLS_JS = """() => {
  const out = {};
  for (const metric of ['purchase', 'originalSale', 'paid']) {
    for (const kind of ['mean', 'median']) {
      const el = document.getElementById('price-' + metric + '-' + kind);
      out[metric + '.' + kind] = el ? el.textContent.trim() : null;
    }
  }
  return out;
}"""


# 商品格的 textContent 含 SPU id + 标题 + ≈ 标记，因此行身份用「包含且只命中一个
# 期望 id」判定：既能认出行，也能抓出多余的未知行（长度/命中数都不符即失败）。
_ROW_MATCH_JS = """(expected) => Array.from(document.querySelectorAll('#rows tbody tr'))
  .map((row) => {
    const cell = row.querySelector("[data-field='spu_id']");
    const text = cell ? cell.textContent : '';
    const matches = expected.filter((id) => text.includes(id));
    return matches.length === 1 ? matches[0] : null;
  })"""


_ROW_ORDER_WAIT_JS = """(expected) => {
  const got = Array.from(document.querySelectorAll('#rows tbody tr')).map((row) => {
    const cell = row.querySelector("[data-field='spu_id']");
    const text = cell ? cell.textContent : '';
    const hits = expected.filter((id) => text.includes(id));
    return hits.length === 1 ? hits[0] : null;
  });
  if (got.length !== expected.length) return false;
  return got.every((value, index) => value === expected[index]);
}"""


_ROWS_SET_WAIT_JS = """(expected) => {
  const got = Array.from(document.querySelectorAll('#rows tbody tr')).map((row) => {
    const cell = row.querySelector("[data-field='spu_id']");
    const text = cell ? cell.textContent : '';
    const hits = expected.filter((id) => text.includes(id));
    return hits.length === 1 ? hits[0] : null;
  });
  if (got.length !== expected.length) return false;
  if (got.some((value) => value === null)) return false;
  return new Set(got).size === expected.length;
}"""


_ROW_CELL_JS = """([spuId, field]) => {
  const rows = Array.from(document.querySelectorAll('#rows tbody tr')).filter((row) => {
    const idCell = row.querySelector("[data-field='spu_id']");
    return Boolean(idCell) && idCell.textContent.includes(spuId);
  });
  if (rows.length !== 1) return null;
  const cell = rows[0].querySelector('[data-field="' + field + '"]');
  return cell ? cell.textContent.trim() : null;
}"""


_MOBILE_LAYOUT_JS = """() => ({
  documentOverflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
  tableOverflow: document.querySelector('#rows').scrollWidth
    > document.querySelector('#rows').clientWidth,
  productFrozen: Boolean(document.querySelector('#rows tbody .erp-profit-frozen')),
})"""


SPU_ROI_API_PATTERN = re.compile(r"/v2/analytics/spu-roi(\?.*)?$")


class LivePage:
    """一个真实页面 + 请求记录（断言服务端排序参数与只读约束）。"""

    def __init__(self, page: Any, base: str, context: Any) -> None:
        self.page = page
        self.base = base
        self.context = context
        self.requests: list[str] = []
        self.write_requests: list[str] = []
        self._route_patterns: list[Any] = []
        page.on("request", self._record)

    def _record(self, request: Any) -> None:
        self.requests.append(request.url)
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            self.write_requests.append(f"{request.method} {request.url}")

    # --- 导航 ---

    def goto(self, path: str) -> LivePage:
        response = self.page.goto(
            self.base + path, wait_until="domcontentloaded", timeout=30_000
        )
        # 有轮询的页面（sync-jobs 家族）不会 idle，等不到就算了，不因此失败
        with suppress(Exception):
            self.page.wait_for_load_state("networkidle", timeout=10_000)
        status = response.status if response is not None else 0
        assert status == 200, f"{path} 未渲染成功：HTTP {status}"
        return self

    # --- 筛选动作（真实 DOM 事件）---

    def set_window(self, start: str, end: str) -> None:
        """填写起止日期并派发 change，只更新草稿，由调用方点击查询。

        派发顺序要避免中途出现 `start > end`：页面对 start 晚于 end 的中间态会走
        校验错误分支，所以先派发不会造成非法区间的那个字段（两个方向里至多一个非法）。
        """
        previous_end = self.page.locator("#filter-w-end").input_value()
        illegal_if_start_first = bool(start and previous_end and start > previous_end)
        order = ("end", "start") if illegal_if_start_first else ("start", "end")
        for which in order:
            field = self.page.locator("#filter-w-start" if which == "start" else "#filter-w-end")
            field.fill(start if which == "start" else end)
            field.blur()  # Blur keeps the manual-input draft without submitting it.

    def apply_all_history_preset(self) -> None:
        self.page.locator('[data-date-preset="all"]').click()

    def select_shop(self, shop: SeededShop) -> None:
        self.page.locator("#shop-switcher").click()
        self.page.get_by_role(
            "option", name=f"{shop.spec.account_name} · {shop.spec.seller}", exact=True
        ).click()

    # --- 价格断言帮手 ---

    def wait_price_state(
        self, cells: dict[str, str], summary: str, *, timeout: float = 30_000
    ) -> None:
        self.page.wait_for_function(
            _PRICE_STATE_JS, arg={"cells": cells, "summary": summary}, timeout=timeout
        )

    def wait_summary_status(self, fragment: str, *, timeout: float = 30_000) -> None:
        self.page.wait_for_function(_SUMMARY_STATUS_JS, arg=fragment, timeout=timeout)

    def wait_sort_note(self, fragment: str, *, timeout: float = 30_000) -> None:
        """等 `#sort-note` 反映新的服务端排序（证明重取后的渲染已完成）。"""
        self.page.wait_for_function(_SORT_NOTE_JS, arg=fragment, timeout=timeout)

    def wait_request(
        self, predicate: Callable[[str], bool], *, timeout: float = 20_000
    ) -> str:
        """等某个已发出的请求满足条件；用 Playwright 的等待驱动事件循环。"""
        deadline = time.monotonic() + timeout / 1000
        while time.monotonic() < deadline:
            for url in self.requests:
                if predicate(url):
                    return url
            self.page.wait_for_timeout(50)
        raise AssertionError(f"未观察到满足条件的请求；已发出 {self.requests}")

    def price_cells(self) -> dict[str, str]:
        return self.page.evaluate(_PRICE_CELLS_JS)

    def summary_status(self) -> str:
        return str(self.page.evaluate(_SUMMARY_TEXT_JS))

    def auth_identity(self) -> str | None:
        """页面自己的 `GET /v2/auth/me`：已登录返回用户名，否则 None。

        用于区分「cookie 会话真的成立了」与「页面照了某个 key 的便车」。
        """
        payload = self.page.evaluate("() => fetch('/v2/auth/me').then((r) => r.json())")
        return payload.get("username") if payload.get("authenticated") else None

    def row_order(self, expected: Sequence[str]) -> list[str | None]:
        """DOM 行序（按期望 id 归一；未命中的行返回 None）。"""
        return self.page.evaluate(_ROW_MATCH_JS, list(expected))

    def wait_row_order(self, expected: Sequence[str], *, timeout: float = 30_000) -> None:
        self.page.wait_for_function(_ROW_ORDER_WAIT_JS, arg=list(expected), timeout=timeout)

    def wait_rows(self, expected: Sequence[str], *, timeout: float = 30_000) -> None:
        self.page.wait_for_function(_ROWS_SET_WAIT_JS, arg=list(expected), timeout=timeout)

    def row_cell(self, spu_id: str, field: str) -> str:
        value = self.page.evaluate(_ROW_CELL_JS, [spu_id, field])
        assert value is not None, f"无法唯一定位第 {spu_id} 行的 {field} 格"
        return str(value)

    def price_header(self, field: str) -> Any:
        return self.page.locator(f'#rows thead [data-field="{field}"]')

    def price_field_count(self, field: str) -> int:
        return int(self.price_header(field).count())

    def header_text(self) -> str:
        return self.page.locator("#rows thead").inner_text()

    def retry_link(self) -> Any:
        return self.page.locator("#retry-link")

    def mobile_layout(self) -> dict[str, Any]:
        """移动端布局体检：文档溢出 / 表格自身横滚 / 商品列冻结。"""
        return self.page.evaluate(_MOBILE_LAYOUT_JS)

    def spu_roi_requests(self) -> list[str]:
        return [url for url in self.requests if "/v2/analytics/spu-roi?" in url]

    # --- 故障注入（只拦请求，不改数据）---

    def fail_spu_roi(self, detail: str = "E2E 注入故障") -> None:
        """让价格请求持续返回 500，直到 `clear_routes()`。真错误态 + 真重试。"""

        def handler(route: Any, request: Any) -> None:
            route.fulfill(
                status=500,
                content_type="application/json",
                body=json.dumps({"detail": detail}),
            )

        self.page.route(SPU_ROI_API_PATTERN, handler)
        self._route_patterns.append(SPU_ROI_API_PATTERN)

    def clear_routes(self) -> None:
        for pattern in self._route_patterns:
            self.page.unroute(pattern)
        self._route_patterns.clear()

    # --- 收尾 ---

    def assert_read_only(self) -> None:
        assert not self.write_requests, f"价格页必须只读，却发出写请求: {self.write_requests}"

    def close(self) -> None:
        self.assert_read_only()
        with suppress(Exception):  # 收尾尽力而为
            self.context.close()


class LiveBrowser:
    """真实 Chromium 会话；每个页面一个 context（视口独立，鉴权两选一）。

    - `auth="api_key"`：context 带 readonly key 的 Bearer 头（原 leg）；
    - `auth="session"`：先在 context 里真实 `POST /v2/auth/login`（design §8.1
      gate 2）拿会话 cookie，**不**发 Authorization 头。
    """

    def __init__(self, browser: Any, base: str, scene: PriceScene) -> None:
        self._browser = browser
        self._base = base.rstrip("/")
        self._scene = scene
        self._pages: list[LivePage] = []
        # 最近一次真实登录响应体（用户名/角色/页面权限）；断言用它证明登录真发生了。
        self.last_login: dict[str, Any] | None = None

    def _login(self, context: Any) -> None:
        """在 context 上真实 POST /v2/auth/login；断言 200 + 会话 cookie 进了 context。"""
        response = context.request.post(
            f"{self._base}/v2/auth/login",
            data={
                "username": self._scene.login_username,
                "password": self._scene.login_credential,
            },
        )
        assert response.status == 200, (
            f"真实登录失败：HTTP {response.status} {response.text()}"
        )
        cookie_names = {cookie["name"] for cookie in context.cookies(self._base)}
        assert SESSION_COOKIE_NAME in cookie_names, (
            f"登录未下发会话 cookie：{sorted(cookie_names)}"
        )
        self.last_login = response.json()

    def new_page(
        self, *, auth: AuthMode = "api_key", width: int = 1440, height: int = 1200
    ) -> LivePage:
        context = self._browser.new_context(
            viewport={"width": width, "height": height}
        )
        if auth == "api_key":
            context.set_extra_http_headers(
                {"Authorization": f"Bearer {self._scene.api_key}"}
            )
        else:
            self._login(context)
        live_page = LivePage(context.new_page(), self._base, context)
        self._pages.append(live_page)
        return live_page

    def open(
        self,
        path: str,
        *,
        auth: AuthMode = "api_key",
        width: int = 1440,
        height: int = 1200,
    ) -> LivePage:
        return self.new_page(auth=auth, width=width, height=height).goto(path)

    def screenshot_all(self, directory: Path) -> list[Path]:
        """把已打开页面逐个截图写入 `directory`（失败留证，尽力而为）。"""
        shots: list[Path] = []
        for index, live_page in enumerate(self._pages, start=1):
            target = directory / f"failure-page-{index}.png"
            with suppress(Exception):
                live_page.page.screenshot(path=str(target), full_page=True)
            if target.exists():
                shots.append(target)
        return shots

    def close(self) -> None:
        for live_page in self._pages:
            live_page.close()
        self._pages.clear()


def spu_roi_path(shop_pk: int) -> str:
    return f"/v2/pages/spu-roi?shop_pk={shop_pk}"


def focused_spus_path(shop_pk: int) -> str:
    return f"/v2/pages/focused-spus?shop_pk={shop_pk}"
