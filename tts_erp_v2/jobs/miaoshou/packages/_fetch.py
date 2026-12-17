"""上游客户端协议、列表／详情抓取请求构造与详情响应解包。"""


from __future__ import annotations

from typing import Any, Protocol

from ._constants import DETAIL_PATH, PAGE_SIZE, SEARCH_PATH


class _MiaoshouClientProto(Protocol):
    def _call_erp(
        self,
        *,
        path: str,
        body: dict | None = None,
        query: dict | None = None,
        extra_headers: dict | None = None,
    ) -> dict[str, Any]: ...


def _fetch_page(
    client: _MiaoshouClientProto,
    *,
    page: int,
    page_size: int = PAGE_SIZE,
    gmt_modified_from: str | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {"page": page, "pageSize": page_size}
    if gmt_modified_from is not None:
        body["gmtModifiedFrom"] = gmt_modified_from
    return client._call_erp(path=SEARCH_PATH, body=body)


def _fetch_detail(
    client: _MiaoshouClientProto, *, op_order_package_id: int | str
) -> dict[str, Any]:
    return client._call_erp(
        path=DETAIL_PATH,
        body={"opOrderPackageId": op_order_package_id},
    )


def _unwrap_detail(payload: dict[str, Any]) -> dict[str, Any] | None:
    data = payload.get("data")
    if isinstance(data, list):
        data = next((row for row in data if isinstance(row, dict)), None)
    if not isinstance(data, dict):
        return None
    info = data.get("orderPackageInfo")
    if not isinstance(info, dict):
        return None
    if set(info) == {""} and isinstance(info[""], dict):
        return info[""]
    return info
