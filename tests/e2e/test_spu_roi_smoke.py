"""Live 冒烟：SPU 实际 ROI 主表。

口径见 docs/archive/spu-real-roi-dashboard.md；live 库无 ROI 数据时 items 为空，
主表契约仍然成立。
"""

from __future__ import annotations

from conftest import request_json


def test_spu_roi_main_table_shape() -> None:
    """主表：items/totals/meta 容器 + 行主键/维度字段契约。"""
    status, body = request_json("GET", "/v2/analytics/spu-roi?limit=1")
    assert status == 200, body
    assert isinstance(body, dict), body
    assert isinstance(body.get("items"), list), body
    assert isinstance(body.get("totals"), dict), body
    assert isinstance(body.get("meta"), dict), body
    assert isinstance(body.get("total"), int), body
    for item in body["items"]:
        assert {"spu_pk", "spu_id", "title"} <= set(item), item
