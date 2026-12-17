"""Live 冒烟：SPU 实际 ROI 主表。

口径见 docs/archive/spu-real-roi-dashboard.md；live 库无 ROI 数据时 items 为空，
主表契约仍然成立。
"""

from __future__ import annotations

import zipfile
from urllib.parse import parse_qs, urlsplit

from conftest import request_json


def test_spu_roi_main_table_shape() -> None:
    """主表：items/totals/meta 容器 + 行主键/维度字段契约。"""
    status, body = request_json(
        "GET", "/v2/analytics/spu-roi?scope=all&profit_basis=model&limit=1"
    )
    assert status == 200, body
    assert isinstance(body, dict), body
    assert isinstance(body.get("items"), list), body
    assert isinstance(body.get("totals"), dict), body
    assert isinstance(body.get("meta"), dict), body
    assert isinstance(body.get("total"), int), body
    for item in body["items"]:
        assert {"spu_pk", "spu_id", "title"} <= set(item), item


def test_shift_click_selects_range_and_exports_xlsx(renderer) -> None:
    rows = [{
        "spu_pk": str(index), "spu_id": f"TEST_E2E_{index}", "title": f"TEST E2E 商品 {index}",
        "status": "ACTIVATE", "main_image_url": None, "hasActivity": True, "isFocused": False, "shopPk": "1",
    } for index in range(1, 5)]

    def canned_data(route) -> None:
        path = urlsplit(route.request.url).path
        if path == "/v2/commerce/channel-accounts":
            route.fulfill(json=[{"id": 1, "shop_id": "TEST_E2E_SHOP", "account_name": "TEST E2E 店铺", "region": "VN"}])
            return
        if path == "/v2/analytics/spu-roi":
            query = parse_qs(urlsplit(route.request.url).query)
            route.fulfill(json={
                "items": rows, "total": len(rows), "totals": {},
                "meta": {
                    "profit_basis": "model",
                    "window": {"start": query["w_start"][0], "end": query["w_end"][0]},
                    "reportScope": {
                        "version": 2, "kind": "all", "shopPk": None, "baseCount": len(rows),
                        "focusedCount": 0, "emptyFocus": False, "idleCount": None,
                    },
                },
            })
            return
        route.continue_()

    page = renderer.open("/v2/pages/spu-roi?scope=all")
    page.route("**/*", canned_data)
    page.reload(wait_until="domcontentloaded")
    page.get_by_role("checkbox", name="导出选择 TEST_E2E_1").wait_for()
    boxes = page.locator("tbody .erp-profit-pick label")
    boxes.nth(1).click()
    page.locator("tbody tr").nth(3).click(modifiers=["Shift"])
    export = page.get_by_role("button", name="导出已选的 3 个产品 ID")
    export.wait_for()
    for index in (2, 3, 4):
        assert page.get_by_role("checkbox", name=f"导出选择 TEST_E2E_{index}").is_checked()
    assert not page.get_by_role("checkbox", name="导出选择 TEST_E2E_1").is_checked()
    with page.expect_download() as pending:
        export.click()
    with zipfile.ZipFile(pending.value.path()) as workbook:
        xml = "".join(
            workbook.read(name).decode("utf8")
            for name in workbook.namelist() if name.startswith("xl/") and name.endswith(".xml")
        )
    for index in (2, 3, 4):
        assert f"TEST_E2E_{index}" in xml
    assert "TEST_E2E_1" not in xml

    page.get_by_role("button", name="清空已选").click()
    boxes.nth(3).click()
    boxes.nth(1).click(modifiers=["Shift"])
    page.get_by_role("button", name="导出已选的 3 个产品 ID").wait_for()
    boxes.nth(2).click()
    page.get_by_role("button", name="导出已选的 2 个产品 ID").wait_for()
    renderer.assert_read_only()
