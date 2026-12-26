"""Regression coverage for Miaoshou purchase-order-link pagination guards."""

from __future__ import annotations

import importlib
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests._job_invocation import invoke_seeded_job

pytestmark = [pytest.mark.domain_miaoshou, pytest.mark.layer_integration]

MODULE_PATH = "tts_erp_v2.jobs.miaoshou.purchase_order_links"
SEARCH_PATH = "/open/v1/order/purchase_order/purchase_record/search_list"
RESOURCE = "purchase_order_links"
FULL_MARKER_RESOURCE = "purchase_order_links_full"
PAGE_SIZE = 20
SHANGHAI = ZoneInfo("Asia/Shanghai")


def _job_module() -> Any:
    return importlib.import_module(MODULE_PATH)


def _stamp(day: date) -> str:
    return f"{day.isoformat()} 12:00:00"


def _package(platform_order_sn: str) -> dict[str, Any]:
    return {
        "shopName": "TEST pagination store",
        "platform": "tiktok",
        "relateStatus": "normal",
        "platformOrderSn": platform_order_sn,
        "purchaseItems": [{"platformItemId": "TEST_PAGINATION_SPU"}],
    }


def _purchase_order(
    purchase_order_sn: str,
    *,
    day: date,
    platform_order_sn: str,
) -> dict[str, Any]:
    stamp = _stamp(day)
    return {
        "purchaseOrderSn": purchase_order_sn,
        "purchaseOrderStatus": "finished",
        "purchasePlatformName": "1688",
        "purchaseOrderPayment": "102.00",
        "gmtPurchaseOrderStart": stamp,
        "gmtPurchaseOrderModify": stamp,
        "gmtModified": stamp,
        "purchaseItems": [
            {
                "sourceTitle": "TEST PAGINATION OFFER",
                "sourceSkuSubName": "TEST PAGINATION SKU",
                "sourceQuantity": "1",
                "sourceUnitPrice": "26.00",
            }
        ],
        "opOrderPackageList": [_package(platform_order_sn)],
    }


def _response(
    rows: list[dict[str, Any]],
    *,
    total: int,
    page: int | None = None,
    page_size: int | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {"list": rows, "total": total}
    if page is not None:
        data["page"] = page
    if page_size is not None:
        data["pageSize"] = page_size
    return {"result": "success", "code": "success", "message": "", "data": data}


def _run_sync(session: Session, fake_client: Any) -> Any:
    module = _job_module()
    result = invoke_seeded_job(
        module.sync_purchase_order_links,
        session,
        client=fake_client,
        external_account_id="TEST_license_1",
        max_retries=0,
    )
    session.commit()
    return result


def _run_sync_expecting_failure(session: Session, fake_client: Any) -> None:
    module = _job_module()
    with pytest.raises((RuntimeError, ValueError)):
        invoke_seeded_job(
            module.sync_purchase_order_links,
            session,
            client=fake_client,
            external_account_id="TEST_license_1",
            max_retries=0,
        )


def _seed_cursor(
    session: Session,
    *,
    credential_id: int,
    resource: str,
    value: str,
) -> None:
    session.execute(
        text(
            "INSERT INTO miaoshou.sync_cursors "
            "(credential_id, resource, cursor_value) "
            "VALUES (:credential_id, :resource, :cursor_value)"
        ),
        {
            "credential_id": credential_id,
            "resource": resource,
            "cursor_value": value,
        },
    )
    session.flush()


def _cursor_value(session: Session, *, credential_id: int, resource: str) -> str | None:
    return session.execute(
        text(
            "SELECT cursor_value FROM miaoshou.sync_cursors "
            "WHERE credential_id = :credential_id AND resource = :resource"
        ),
        {"credential_id": credential_id, "resource": resource},
    ).scalar_one_or_none()


def _range_date(value: Any) -> date:
    return date.fromisoformat(str(value).strip()[:10])


def _link_pairs(session: Session) -> set[tuple[str, str]]:
    rows = session.execute(
        text(
            "SELECT purchase_order_sn, platform_order_sn "
            "FROM miaoshou.tiktok_purchase_order_links"
        )
    ).mappings()
    return {(row["purchase_order_sn"], row["platform_order_sn"]) for row in rows}


def test_pagination_metadata_echo_is_optional(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    today = datetime.now(SHANGHAI).date()
    orders = [
        _purchase_order(
            f"TEST_PO_NO_ECHO_{index:03d}",
            day=today,
            platform_order_sn=f"TEST_TK_NO_ECHO_{index:03d}",
        )
        for index in range(PAGE_SIZE + 1)
    ]

    def respond(
        *,
        path: Any = None,
        body: dict[str, Any] | None = None,
        query: Any = None,
        extra_headers: Any = None,
    ) -> dict[str, Any]:
        request = body or {}
        page = int(request.get("page") or 1)
        page_size = int(request.get("pageSize") or PAGE_SIZE)
        start = (page - 1) * page_size
        return _response(
            orders[start : start + page_size],
            total=len(orders),
        )

    fake_client.install(respond)

    result = _run_sync(db_session, fake_client)

    assert [call["body"]["page"] for call in fake_client.calls] == [1, 2]
    assert result["skipped"] is False
    assert result["orders_seen"] == PAGE_SIZE + 1
    assert _link_pairs(db_session) == {
        (order["purchaseOrderSn"], order["opOrderPackageList"][0]["platformOrderSn"])
        for order in orders
    }
    assert (
        _cursor_value(
            db_session,
            credential_id=miaoshou_credentials_row.id,
            resource=RESOURCE,
        )
        is not None
    )


def test_duplicate_record_across_pages_fails_without_advancing_cursor(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    credential_id = miaoshou_credentials_row.id
    today = datetime.now(SHANGHAI).date()
    old_cursor = (today - timedelta(days=3)).isoformat()
    _seed_cursor(
        db_session,
        credential_id=credential_id,
        resource=RESOURCE,
        value=old_cursor,
    )
    orders = [
        _purchase_order(
            f"TEST_PO_DUP_PAGE_{index:03d}",
            day=today,
            platform_order_sn=f"TEST_TK_DUP_PAGE_{index:03d}",
        )
        for index in range(PAGE_SIZE)
    ]
    repeated = orders[-1]

    def respond(
        *,
        path: Any = None,
        body: dict[str, Any] | None = None,
        query: Any = None,
        extra_headers: Any = None,
    ) -> dict[str, Any]:
        request = body or {}
        page = int(request.get("page") or 1)
        page_size = int(request.get("pageSize") or PAGE_SIZE)
        if page == 1:
            rows = orders
        elif page == 2:
            rows = [repeated]
        else:
            rows = []
        return _response(
            rows,
            total=PAGE_SIZE + 1,
            page=page,
            page_size=page_size,
        )

    fake_client.install(respond)

    _run_sync_expecting_failure(db_session, fake_client)

    assert (
        _cursor_value(
            db_session,
            credential_id=credential_id,
            resource=RESOURCE,
        )
        == old_cursor
    )
    assert _link_pairs(db_session) == set()


def test_split_window_leaf_total_mismatch_fails_without_advancing_cursor(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    credential_id = miaoshou_credentials_row.id
    today = datetime.now(SHANGHAI).date()
    cursor_day = today - timedelta(days=3)
    start_day = cursor_day - timedelta(days=1)
    _seed_cursor(
        db_session,
        credential_id=credential_id,
        resource=FULL_MARKER_RESOURCE,
        value=today.isoformat(),
    )
    _seed_cursor(
        db_session,
        credential_id=credential_id,
        resource=RESOURCE,
        value=cursor_day.isoformat(),
    )
    root_total = 201
    leaf_total = 100

    def window_orders(start: date, stop: date, count: int) -> list[dict[str, Any]]:
        prefix = f"TEST_PO_SPLIT_{start:%Y%m%d}_{stop:%Y%m%d}"
        return [
            _purchase_order(
                f"{prefix}_{index:03d}",
                day=start,
                platform_order_sn=f"TEST_TK_SPLIT_{start:%Y%m%d}_{stop:%Y%m%d}_{index:03d}",
            )
            for index in range(count)
        ]

    def respond(
        *,
        path: Any = None,
        body: dict[str, Any] | None = None,
        query: Any = None,
        extra_headers: Any = None,
    ) -> dict[str, Any]:
        request = body or {}
        page = int(request.get("page") or 1)
        page_size = int(request.get("pageSize") or PAGE_SIZE)
        start = _range_date(request["gmtRangeFrom"])
        stop = _range_date(request["gmtRangeTo"])
        is_root = start == start_day and stop == today
        total = root_total if is_root else leaf_total
        rows = window_orders(start, stop, total)
        offset = (page - 1) * page_size
        return _response(
            rows[offset : offset + page_size],
            total=total,
            page=page,
            page_size=page_size,
        )

    fake_client.install(respond)

    _run_sync_expecting_failure(db_session, fake_client)

    assert fake_client.calls
    assert fake_client.calls[0]["path"] == SEARCH_PATH
    first_body = fake_client.calls[0]["body"]
    assert _range_date(first_body["gmtRangeFrom"]) == start_day
    assert _range_date(first_body["gmtRangeTo"]) == today
    assert (
        _cursor_value(
            db_session,
            credential_id=credential_id,
            resource=RESOURCE,
        )
        == cursor_day.isoformat()
    )
    assert (
        _cursor_value(
            db_session,
            credential_id=credential_id,
            resource=FULL_MARKER_RESOURCE,
        )
        == today.isoformat()
    )
    assert _link_pairs(db_session) == set()


def test_non_1688_orders_missing_target_fields_are_ignored(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    today = datetime.now(SHANGHAI).date()
    target = _purchase_order(
        "TEST_PO_NON_1688_TARGET",
        day=today,
        platform_order_sn="TEST_TK_NON_1688_TARGET",
    )
    minimal_non_target = {
        "purchaseOrderSn": "TEST_PO_TAOBAO_MINIMAL",
        "purchaseOrderStatus": "finished",
        "purchasePlatformName": "taobao",
        "gmtPurchaseOrderStart": _stamp(today),
    }
    package_without_target_fields = {
        "purchaseOrderSn": "TEST_PO_TAOBAO_PACKAGE_ONLY",
        "purchaseOrderStatus": "finished",
        "purchasePlatformName": "taobao",
        "gmtPurchaseOrderStart": _stamp(today),
        "purchaseItems": [
            {"sourceTitle": "TEST PAGINATION OFFER", "sourceQuantity": "1"}
        ],
        "opOrderPackageList": [
            {
                "platform": "tiktok",
                "platformOrderSn": "TEST_TK_TAOBAO_IGNORED",
                "relateStatus": "normal",
            }
        ],
    }
    non_target_without_order_id = {
        "purchaseOrderStatus": "finished",
        "purchasePlatformName": "taobao",
        "gmtPurchaseOrderStart": _stamp(today),
    }
    orders = [
        minimal_non_target,
        package_without_target_fields,
        non_target_without_order_id,
        target,
    ]

    def respond(
        *,
        path: Any = None,
        body: dict[str, Any] | None = None,
        query: Any = None,
        extra_headers: Any = None,
    ) -> dict[str, Any]:
        request = body or {}
        page = int(request.get("page") or 1)
        page_size = int(request.get("pageSize") or PAGE_SIZE)
        offset = (page - 1) * page_size
        return _response(
            orders[offset : offset + page_size],
            total=len(orders),
            page=page,
            page_size=page_size,
        )

    fake_client.install(respond)

    result = _run_sync(db_session, fake_client)

    assert result["skipped"] is False
    assert result["orders_seen"] == len(orders)
    assert _link_pairs(db_session) == {
        ("TEST_PO_NON_1688_TARGET", "TEST_TK_NON_1688_TARGET")
    }
    assert (
        db_session.execute(
            text(
                "SELECT count(*) FROM miaoshou.sync_issues "
                "WHERE resource = 'purchase_order_links' "
                "AND issue_type = 'ORDER_LINK_PURCHASE_ID_MISSING'"
            )
        ).scalar_one()
        == 0
    )
