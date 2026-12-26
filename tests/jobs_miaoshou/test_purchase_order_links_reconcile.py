"""TDD coverage for purchase-order-link cursor and full-reconcile semantics."""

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
SHANGHAI = ZoneInfo("Asia/Shanghai")


def _job_module() -> Any:
    return importlib.import_module(MODULE_PATH)


def _recent_stamp() -> str:
    return datetime.now(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")


def _package(platform_order_sn: str) -> dict[str, Any]:
    return {
        "shopName": "TEST store",
        "platform": "tiktok",
        "relateStatus": "normal",
        "platformOrderSn": platform_order_sn,
        "purchaseItems": [{"platformItemId": "TEST_SPU"}],
    }


def _purchase_order(
    purchase_order_sn: str,
    platform_order_sns: list[str],
) -> dict[str, Any]:
    stamp = _recent_stamp()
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
                "sourceTitle": "TEST OFFER",
                "sourceSkuSubName": "TEST SKU",
                "sourceQuantity": "1",
                "sourceUnitPrice": "26.00",
            }
        ],
        "opOrderPackageList": [
            _package(platform_order_sn) for platform_order_sn in platform_order_sns
        ],
    }


def _success_page(
    rows: list[dict[str, Any]],
    *,
    total: int | str,
    page: int,
    page_size: int,
) -> dict[str, Any]:
    return {
        "result": "success",
        "code": "success",
        "message": "",
        "data": {
            "list": rows,
            "total": total,
            "page": page,
            "pageSize": page_size,
        },
    }


def _install_paged_orders(
    fake_client: Any,
    orders: list[dict[str, Any]],
) -> None:
    def respond(
        *,
        path: Any = None,
        body: dict[str, Any] | None = None,
        query: Any = None,
        extra_headers: Any = None,
    ) -> dict[str, Any]:
        request = body or {}
        page = int(request.get("page") or 1)
        page_size = max(int(request.get("pageSize") or 100), 1)
        start = (page - 1) * page_size
        return _success_page(
            list(orders[start : start + page_size]),
            total=len(orders),
            page=page,
            page_size=page_size,
        )

    fake_client.install(respond)


def _install_failing_second_page(fake_client: Any, failure_mode: str) -> None:
    def respond(
        *,
        path: Any = None,
        body: dict[str, Any] | None = None,
        query: Any = None,
        extra_headers: Any = None,
    ) -> dict[str, Any]:
        request = body or {}
        page = int(request.get("page") or 1)
        page_size = max(int(request.get("pageSize") or 100), 1)
        if page == 1:
            rows = [
                _purchase_order(
                    f"TEST_PO_FAIL_{index:03d}",
                    [f"TEST_TK_FAIL_{index:03d}"],
                )
                for index in range(page_size)
            ]
            return _success_page(
                rows,
                total=str(page_size + 1),
                page=1,
                page_size=page_size,
            )
        if failure_mode == "page_error":
            raise RuntimeError("TEST upstream pagination failure")
        return {
            "result": "success",
            "code": "success",
            "message": "",
            "data": None,
        }

    fake_client.install(respond)


def _run_sync(
    session: Session,
    fake_client: Any,
    *,
    external_account_id: str = "TEST_license_1",
    full_reconcile: bool = False,
) -> Any:
    module = _job_module()
    result = invoke_seeded_job(
        module.sync_purchase_order_links,
        session,
        client=fake_client,
        external_account_id=external_account_id,
        max_retries=0,
        full_reconcile=full_reconcile,
    )
    session.commit()
    return result


def _run_sync_expecting_failure(
    session: Session,
    fake_client: Any,
    *,
    full_reconcile: bool = False,
) -> None:
    module = _job_module()
    with pytest.raises((RuntimeError, ValueError)):
        invoke_seeded_job(
            module.sync_purchase_order_links,
            session,
            client=fake_client,
            external_account_id="TEST_license_1",
            max_retries=0,
            full_reconcile=full_reconcile,
        )


def _seed_cursor(session: Session, *, credential_id: int, value: str) -> None:
    session.execute(
        text(
            "INSERT INTO miaoshou.sync_cursors "
            "(credential_id, resource, cursor_value) "
            "VALUES (:credential_id, :resource, :cursor_value)"
        ),
        {
            "credential_id": credential_id,
            "resource": RESOURCE,
            "cursor_value": value,
        },
    )
    session.flush()


def _cursor_value(session: Session, *, credential_id: int) -> str | None:
    return session.execute(
        text(
            "SELECT cursor_value FROM miaoshou.sync_cursors "
            "WHERE credential_id = :credential_id AND resource = :resource"
        ),
        {"credential_id": credential_id, "resource": RESOURCE},
    ).scalar_one_or_none()


def _link_rows(session: Session) -> list[Any]:
    return list(
        session.execute(
            text(
                "SELECT id, credential_id, raw_record_id, purchase_order_sn, "
                "platform_order_sn, active, removed_at "
                "FROM miaoshou.tiktok_purchase_order_links "
                "ORDER BY purchase_order_sn, platform_order_sn"
            )
        )
        .mappings()
        .all()
    )


def _value_date(value: Any) -> date:
    return date.fromisoformat(str(value).strip()[:10])


def test_search_request_has_no_status_filter_and_uses_start_range(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    _install_paged_orders(
        fake_client,
        [_purchase_order("TEST_PO_REQUEST", ["TEST_TK_REQUEST"])],
    )

    _run_sync(db_session, fake_client)

    assert len(fake_client.calls) == 1
    call = fake_client.calls[0]
    assert call["path"] == SEARCH_PATH
    body = call["body"]
    assert "purchaseOrderStatus" not in body
    assert body["gmtRangeType"] == "gmtPurchaseOrderStart"
    assert body["gmtRangeFrom"]
    assert body["gmtRangeTo"]


def test_pagination_treats_string_total_as_integer(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    def respond(
        *,
        path: Any = None,
        body: dict[str, Any] | None = None,
        query: Any = None,
        extra_headers: Any = None,
    ) -> dict[str, Any]:
        request = body or {}
        page = int(request.get("page") or 1)
        page_size = max(int(request.get("pageSize") or 100), 1)
        total_count = page_size + 1
        start = (page - 1) * page_size
        stop = min(start + page_size, total_count)
        rows = [
            _purchase_order(
                f"TEST_PO_STRING_TOTAL_{index:03d}",
                [f"TEST_TK_STRING_TOTAL_{index:03d}"],
            )
            for index in range(start, stop)
        ]
        return _success_page(
            rows,
            total=str(total_count),
            page=page,
            page_size=page_size,
        )

    fake_client.install(respond)

    _run_sync(db_session, fake_client)

    requested_pages = [call["body"]["page"] for call in fake_client.calls]
    assert requested_pages == [1, 2]
    page_size = int(fake_client.calls[0]["body"]["pageSize"])
    pairs = {
        (row["purchase_order_sn"], row["platform_order_sn"])
        for row in _link_rows(db_session)
    }
    expected_pairs = {
        (
            f"TEST_PO_STRING_TOTAL_{index:03d}",
            f"TEST_TK_STRING_TOTAL_{index:03d}",
        )
        for index in range(page_size + 1)
    }
    assert pairs == expected_pairs
    assert (
        _cursor_value(db_session, credential_id=miaoshou_credentials_row.id) is not None
    )


@pytest.mark.parametrize("failure_mode", ["page_error", "malformed_page"])
def test_pagination_or_parse_failure_does_not_advance_cursor(
    db_session: Session,
    fake_client: Any,
    miaoshou_credentials_row: Any,
    failure_mode: str,
) -> None:
    credential_id = miaoshou_credentials_row.id
    old_cursor = (datetime.now(SHANGHAI).date() - timedelta(days=3)).isoformat()
    _seed_cursor(db_session, credential_id=credential_id, value=old_cursor)
    _install_failing_second_page(fake_client, failure_mode)

    _run_sync_expecting_failure(db_session, fake_client)

    assert _cursor_value(db_session, credential_id=credential_id) == old_cursor


def test_success_advances_cursor_and_next_run_overlaps_one_calendar_day(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    credential_id = miaoshou_credentials_row.id
    before_date = datetime.now(SHANGHAI).date()
    order = _purchase_order("TEST_PO_CURSOR", ["TEST_TK_CURSOR"])
    _install_paged_orders(fake_client, [order])

    _run_sync(db_session, fake_client)

    after_date = datetime.now(SHANGHAI).date()
    cursor_text = _cursor_value(db_session, credential_id=credential_id)
    assert cursor_text is not None
    stored_date = _value_date(cursor_text)
    assert stored_date in {before_date, after_date}

    first_run_call_count = len(fake_client.calls)
    _install_paged_orders(fake_client, [order])
    _run_sync(db_session, fake_client)

    second_run_calls = fake_client.calls[first_run_call_count:]
    assert second_run_calls
    second_body = second_run_calls[0]["body"]
    assert second_body["gmtRangeType"] == "gmtPurchaseOrderStart"
    assert _value_date(second_body["gmtRangeFrom"]) == stored_date - timedelta(days=1)


def test_full_reconcile_soft_deactivates_only_removed_pair_of_returned_order(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    _install_paged_orders(
        fake_client,
        [
            _purchase_order(
                "TEST_PO_RECONCILE",
                ["TEST_TK_KEEP", "TEST_TK_REMOVED"],
            )
        ],
    )
    _run_sync(db_session, fake_client)
    removed_before = next(
        row
        for row in _link_rows(db_session)
        if row["platform_order_sn"] == "TEST_TK_REMOVED"
    )

    _install_paged_orders(
        fake_client,
        [
            _purchase_order(
                "TEST_PO_RECONCILE",
                ["TEST_TK_KEEP", "TEST_TK_ADDED"],
            )
        ],
    )
    _run_sync(db_session, fake_client, full_reconcile=True)

    rows = {
        (row["purchase_order_sn"], row["platform_order_sn"]): row
        for row in _link_rows(db_session)
    }
    kept = rows[("TEST_PO_RECONCILE", "TEST_TK_KEEP")]
    assert kept["active"] is True
    assert kept["removed_at"] is None
    added = rows[("TEST_PO_RECONCILE", "TEST_TK_ADDED")]
    assert added["active"] is True
    assert added["removed_at"] is None
    removed = rows[("TEST_PO_RECONCILE", "TEST_TK_REMOVED")]
    assert removed["id"] == removed_before["id"]
    assert removed["active"] is False
    assert removed["removed_at"] is not None


def test_full_reconcile_preserves_links_when_purchase_order_is_absent(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    _install_paged_orders(
        fake_client,
        [
            _purchase_order("TEST_PO_ABSENT", ["TEST_TK_ABSENT"]),
            _purchase_order("TEST_PO_PRESENT", ["TEST_TK_PRESENT"]),
        ],
    )
    _run_sync(db_session, fake_client)

    _install_paged_orders(
        fake_client,
        [_purchase_order("TEST_PO_PRESENT", ["TEST_TK_PRESENT"])],
    )
    _run_sync(db_session, fake_client, full_reconcile=True)

    rows = {
        (row["purchase_order_sn"], row["platform_order_sn"]): row
        for row in _link_rows(db_session)
    }
    absent = rows[("TEST_PO_ABSENT", "TEST_TK_ABSENT")]
    assert absent["active"] is True
    assert absent["removed_at"] is None
    present = rows[("TEST_PO_PRESENT", "TEST_TK_PRESENT")]
    assert present["active"] is True
    assert present["removed_at"] is None


def test_full_reconcile_incomplete_pagination_does_not_soft_deactivate(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    credential_id = miaoshou_credentials_row.id
    _install_paged_orders(
        fake_client,
        [
            _purchase_order(
                "TEST_PO_RECONCILE_PARTIAL",
                ["TEST_TK_RECONCILE_PARTIAL"],
            )
        ],
    )
    _run_sync(db_session, fake_client)
    cursor_before = _cursor_value(db_session, credential_id=credential_id)
    assert cursor_before is not None

    def respond(
        *,
        path: Any = None,
        body: dict[str, Any] | None = None,
        query: Any = None,
        extra_headers: Any = None,
    ) -> dict[str, Any]:
        request = body or {}
        page = int(request.get("page") or 1)
        page_size = max(int(request.get("pageSize") or 100), 1)
        if page == 1:
            orders = [_purchase_order("TEST_PO_RECONCILE_PARTIAL", [])]
            orders.extend(
                _purchase_order(
                    f"TEST_PO_RECONCILE_FILLER_{index:03d}",
                    [f"TEST_TK_RECONCILE_FILLER_{index:03d}"],
                )
                for index in range(max(page_size - 1, 0))
            )
            return _success_page(
                orders[:page_size],
                total=str(page_size + 1),
                page=1,
                page_size=page_size,
            )
        raise RuntimeError("TEST incomplete full reconcile page 2")

    fake_client.install(respond)

    _run_sync_expecting_failure(db_session, fake_client, full_reconcile=True)

    matching = [
        row
        for row in _link_rows(db_session)
        if row["purchase_order_sn"] == "TEST_PO_RECONCILE_PARTIAL"
    ]
    assert len(matching) == 1
    assert matching[0]["platform_order_sn"] == "TEST_TK_RECONCILE_PARTIAL"
    assert matching[0]["active"] is True
    assert matching[0]["removed_at"] is None
    assert _cursor_value(db_session, credential_id=credential_id) == cursor_before
