"""Daily full-reconcile gating for Miaoshou purchase-order-link sync.

The job is imported at runtime so a missing implementation reports as a test
failure instead of a collection error.
"""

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
CURSOR_RESOURCE = "purchase_order_links"
FULL_MARKER_RESOURCE = "purchase_order_links_full"
FULL_START_DATE = date(1970, 1, 1)
SHANGHAI = ZoneInfo("Asia/Shanghai")


def _job_module() -> Any:
    return importlib.import_module(MODULE_PATH)


def _recent_stamp() -> str:
    return datetime.now(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")


def _package(platform_order_sn: str) -> dict[str, Any]:
    return {
        "shopName": "TEST schedule store",
        "platform": "tiktok",
        "relateStatus": "normal",
        "platformOrderSn": platform_order_sn,
        "purchaseItems": [{"platformItemId": "TEST_SCHEDULE_SPU"}],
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
                "sourceTitle": "TEST SCHEDULE OFFER",
                "sourceSkuSubName": "TEST SCHEDULE SKU",
                "sourceQuantity": "1",
                "sourceUnitPrice": "26.00",
            }
        ],
        "opOrderPackageList": [
            _package(platform_order_sn) for platform_order_sn in platform_order_sns
        ],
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
        return {
            "result": "success",
            "code": "success",
            "message": "",
            "data": {
                "list": list(orders[start : start + page_size]),
                "total": len(orders),
                "page": page,
                "pageSize": page_size,
            },
        }

    fake_client.install(respond)


def _run_sync(
    session: Session,
    fake_client: Any,
    **kwargs: Any,
) -> Any:
    module = _job_module()
    result = invoke_seeded_job(
        module.sync_purchase_order_links,
        session,
        client=fake_client,
        external_account_id="TEST_license_1",
        max_retries=0,
        **kwargs,
    )
    session.commit()
    return result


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


def _cursor_value(
    session: Session, *, credential_id: int, resource: str
) -> str | None:
    return session.execute(
        text(
            "SELECT cursor_value FROM miaoshou.sync_cursors "
            "WHERE credential_id = :credential_id AND resource = :resource"
        ),
        {"credential_id": credential_id, "resource": resource},
    ).scalar_one_or_none()


def _value_date(value: Any) -> date:
    return date.fromisoformat(str(value).strip()[:10])


def _range_start_date(call: dict[str, Any]) -> date:
    return _value_date(call["body"]["gmtRangeFrom"])


@pytest.mark.parametrize("marker_state", ["missing", "yesterday"])
def test_default_run_full_reconciles_without_today_marker(
    db_session: Session,
    fake_client: Any,
    miaoshou_credentials_row: Any,
    marker_state: str,
) -> None:
    credential_id = miaoshou_credentials_row.id
    before = datetime.now(SHANGHAI).date()
    if marker_state == "yesterday":
        _seed_cursor(
            db_session,
            credential_id=credential_id,
            resource=FULL_MARKER_RESOURCE,
            value=(before - timedelta(days=1)).isoformat(),
        )
    _install_paged_orders(
        fake_client,
        [
            _purchase_order(
                "TEST_SCHEDULE_FULL_PO",
                ["TEST_SCHEDULE_FULL_TK"],
            )
        ],
    )

    _run_sync(db_session, fake_client)

    after = datetime.now(SHANGHAI).date()
    assert fake_client.calls
    assert fake_client.calls[0]["path"] == SEARCH_PATH
    assert _range_start_date(fake_client.calls[0]) == FULL_START_DATE
    marker = _cursor_value(
        db_session,
        credential_id=credential_id,
        resource=FULL_MARKER_RESOURCE,
    )
    assert marker is not None
    assert _value_date(marker) in {before, after}


def test_second_default_run_same_day_uses_incremental_range(
    db_session: Session,
    fake_client: Any,
    miaoshou_credentials_row: Any,
) -> None:
    credential_id = miaoshou_credentials_row.id
    orders = [
        _purchase_order(
            "TEST_SCHEDULE_SECOND_PO",
            ["TEST_SCHEDULE_SECOND_TK"],
        )
    ]
    _install_paged_orders(fake_client, orders)

    _run_sync(db_session, fake_client)

    first_run_call_count = len(fake_client.calls)
    assert first_run_call_count > 0
    assert _range_start_date(fake_client.calls[0]) == FULL_START_DATE
    cursor_text = _cursor_value(
        db_session,
        credential_id=credential_id,
        resource=CURSOR_RESOURCE,
    )
    assert cursor_text is not None
    stored_date = _value_date(cursor_text)

    _install_paged_orders(fake_client, orders)
    _run_sync(db_session, fake_client)

    second_run_calls = fake_client.calls[first_run_call_count:]
    assert second_run_calls
    assert second_run_calls[0]["path"] == SEARCH_PATH
    assert _range_start_date(second_run_calls[0]) == stored_date - timedelta(days=1)
    after = datetime.now(SHANGHAI).date()
    marker = _cursor_value(
        db_session,
        credential_id=credential_id,
        resource=FULL_MARKER_RESOURCE,
    )
    assert marker is not None
    assert _value_date(marker) in {stored_date, after}


def test_full_reconcile_true_forces_full_range_with_today_marker(
    db_session: Session,
    fake_client: Any,
    miaoshou_credentials_row: Any,
) -> None:
    credential_id = miaoshou_credentials_row.id
    today = datetime.now(SHANGHAI).date()
    _seed_cursor(
        db_session,
        credential_id=credential_id,
        resource=FULL_MARKER_RESOURCE,
        value=today.isoformat(),
    )
    _seed_cursor(
        db_session,
        credential_id=credential_id,
        resource=CURSOR_RESOURCE,
        value=(today - timedelta(days=3)).isoformat(),
    )
    _install_paged_orders(
        fake_client,
        [
            _purchase_order(
                "TEST_SCHEDULE_FORCE_PO",
                ["TEST_SCHEDULE_FORCE_TK"],
            )
        ],
    )

    _run_sync(db_session, fake_client, full_reconcile=True)

    assert fake_client.calls
    assert fake_client.calls[0]["path"] == SEARCH_PATH
    assert _range_start_date(fake_client.calls[0]) == FULL_START_DATE
