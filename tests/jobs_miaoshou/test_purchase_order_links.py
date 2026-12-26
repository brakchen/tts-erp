"""Integration coverage for Miaoshou 1688-to-TikTok purchase order links."""

from __future__ import annotations

import importlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from tests._job_invocation import invoke_seeded_job
from tts_erp_v2.db.models.miaoshou import MiaoshouPurchaseOrderRawRecord
from tts_erp_v2.proxy.token_service import upsert_credentials

pytestmark = [pytest.mark.domain_miaoshou, pytest.mark.layer_integration]

MODULE_PATH = "tts_erp_v2.jobs.miaoshou.purchase_order_links"
LINK_TABLE_SQL = (
    "SELECT id, credential_id, raw_record_id, purchase_order_sn, platform_order_sn, "
    "active, removed_at "
    "FROM miaoshou.tiktok_purchase_order_links "
    "ORDER BY purchase_order_sn, platform_order_sn"
)
_RANGE_FIELDS = (
    "gmtPurchaseOrderStart",
    "gmtPurchaseOrderModify",
    "gmtModified",
)


def _job_module() -> Any:
    return importlib.import_module(MODULE_PATH)


def _recent_purchase_time() -> str:
    return datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")


def _package(
    platform_order_sn: str | None,
    *,
    platform: str | None = "tiktok",
    relate_status: str | None = "normal",
) -> dict[str, Any]:
    package: dict[str, Any] = {
        "shopName": "TEST store",
        "purchaseItems": [{"platformItemId": "TEST_SPU"}],
    }
    if platform is not None:
        package["platform"] = platform
    if relate_status is not None:
        package["relateStatus"] = relate_status
    if platform_order_sn is not None:
        package["platformOrderSn"] = platform_order_sn
    return package


def _purchase_order(
    *,
    purchase_order_sn: str | None = "TEST_PO_1",
    platform_name: str | None = "1688",
    packages: list[dict[str, Any]] | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    stamp = timestamp or _recent_purchase_time()
    order: dict[str, Any] = {
        "purchaseOrderStatus": "finished",
        "purchasePlatformName": platform_name,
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
        "opOrderPackageList": (
            packages if packages is not None else [_package("TEST_TK_1")]
        ),
    }
    if purchase_order_sn is not None:
        order["purchaseOrderSn"] = purchase_order_sn
    if platform_name is None:
        order.pop("purchasePlatformName", None)
    return order


def _convert_date_range(value: Any) -> str:
    return str(value).replace("T", " ")[:19]


def _in_range(value: Any, start: Any, stop: Any) -> bool:
    if not start and not stop:
        return True
    text_value = _convert_date_range(value)
    start_text = _convert_date_range(start) if start else ""
    stop_text = _convert_date_range(stop) if stop else ""
    if len(start_text) <= 10 or len(stop_text) <= 10:
        day = text_value[:10]
        return (not start_text or day >= start_text[:10]) and (
            not stop_text or day <= stop_text[:10]
        )
    return (not start_text or text_value >= start_text) and (
        not stop_text or text_value <= stop_text
    )


def _filter_range(
    rows: list[dict[str, Any]], body: dict[str, Any]
) -> list[dict[str, Any]]:
    start = body.get("gmtRangeFrom")
    stop = body.get("gmtRangeTo")
    if not start and not stop:
        return rows
    range_type = body.get("gmtRangeType")
    field = (
        range_type
        if range_type in _RANGE_FIELDS
        else next(
            (name for name in _RANGE_FIELDS if any(name in row for row in rows)),
            None,
        )
    )
    if field is None:
        return rows
    filtered = []
    for row in rows:
        value = row.get(field)
        if value is None or _in_range(value, start, stop):
            filtered.append(row)
    return filtered


def _install_list_client(fake_client: Any, rows: list[dict[str, Any]]) -> None:
    def respond(
        *,
        path: Any = None,
        body: dict[str, Any] | None = None,
        query: Any = None,
        extra_headers: Any = None,
    ) -> dict[str, Any]:
        request_body = body or {}
        page = int(request_body.get("page") or 1)
        page_size = int(request_body.get("pageSize") or 100)
        matching = _filter_range(list(rows), request_body)
        start = (page - 1) * page_size
        return {
            "result": "success",
            "code": "success",
            "message": "",
            "data": {
                "list": matching[start : start + page_size],
                "total": len(matching),
                "page": page,
                "pageSize": page_size,
            },
        }

    fake_client.install(respond)


def _run_sync(
    session: Session,
    client: Any,
    *,
    external_account_id: str = "TEST_license_1",
    **kwargs: Any,
) -> Any:
    module = _job_module()
    result = invoke_seeded_job(
        module.sync_purchase_order_links,
        session,
        client=client,
        external_account_id=external_account_id,
        max_retries=kwargs.pop("max_retries", 0),
        **kwargs,
    )
    session.commit()
    return result


def _link_rows(session: Session) -> list[Any]:
    return list(session.execute(text(LINK_TABLE_SQL)).mappings().all())


def _link_pairs(session: Session) -> set[tuple[str, str]]:
    return {
        (row["purchase_order_sn"], row["platform_order_sn"])
        for row in _link_rows(session)
    }


def _seed_link(
    session: Session,
    *,
    credential_id: int,
    raw_record_id: int,
    purchase_order_sn: str,
    platform_order_sn: str,
    active: bool = True,
    removed_at: datetime | None = None,
) -> int:
    return session.execute(
        text(
            "INSERT INTO miaoshou.tiktok_purchase_order_links "
            "(credential_id, raw_record_id, purchase_order_sn, platform_order_sn, "
            "active, removed_at) "
            "VALUES (:credential_id, :raw_record_id, :purchase_order_sn, "
            ":platform_order_sn, :active, :removed_at) "
            "RETURNING id"
        ),
        {
            "credential_id": credential_id,
            "raw_record_id": raw_record_id,
            "purchase_order_sn": purchase_order_sn,
            "platform_order_sn": platform_order_sn,
            "active": active,
            "removed_at": removed_at,
        },
    ).scalar_one()


def test_one_purchase_order_links_to_one_tiktok_order(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    _job_module()
    _install_list_client(
        fake_client,
        [
            _purchase_order(
                purchase_order_sn="TEST_PO_1",
                packages=[_package("TEST_TK_1")],
            )
        ],
    )

    _run_sync(db_session, fake_client)

    rows = _link_rows(db_session)
    assert len(rows) == 1
    row = rows[0]
    assert row["purchase_order_sn"] == "TEST_PO_1"
    assert row["platform_order_sn"] == "TEST_TK_1"
    assert row["credential_id"] == miaoshou_credentials_row.id
    assert row["active"] is True
    assert row["removed_at"] is None
    assert row["raw_record_id"] is not None


def test_one_purchase_order_links_to_multiple_tiktok_orders(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    _job_module()
    _install_list_client(
        fake_client,
        [
            _purchase_order(
                purchase_order_sn="TEST_PO_MULTI_TK",
                packages=[_package("TEST_TK_1"), _package("TEST_TK_2")],
            )
        ],
    )

    _run_sync(db_session, fake_client)

    assert _link_pairs(db_session) == {
        ("TEST_PO_MULTI_TK", "TEST_TK_1"),
        ("TEST_PO_MULTI_TK", "TEST_TK_2"),
    }


def test_multiple_purchase_orders_link_to_same_tiktok_order(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    _job_module()
    _install_list_client(
        fake_client,
        [
            _purchase_order(
                purchase_order_sn="TEST_PO_1",
                packages=[_package("TEST_TK_SHARED")],
            ),
            _purchase_order(
                purchase_order_sn="TEST_PO_2",
                packages=[_package("TEST_TK_SHARED")],
            ),
        ],
    )

    _run_sync(db_session, fake_client)

    assert _link_pairs(db_session) == {
        ("TEST_PO_1", "TEST_TK_SHARED"),
        ("TEST_PO_2", "TEST_TK_SHARED"),
    }


def test_many_to_many_pairs_are_not_collapsed_to_one_to_one(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    _job_module()
    _install_list_client(
        fake_client,
        [
            _purchase_order(
                purchase_order_sn="TEST_PO_A",
                packages=[_package("TEST_TK_1"), _package("TEST_TK_2")],
            ),
            _purchase_order(
                purchase_order_sn="TEST_PO_B",
                packages=[_package("TEST_TK_1"), _package("TEST_TK_2")],
            ),
        ],
    )

    _run_sync(db_session, fake_client)

    assert _link_pairs(db_session) == {
        ("TEST_PO_A", "TEST_TK_1"),
        ("TEST_PO_A", "TEST_TK_2"),
        ("TEST_PO_B", "TEST_TK_1"),
        ("TEST_PO_B", "TEST_TK_2"),
    }


def test_duplicate_package_entries_in_same_response_produce_one_link(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    _job_module()
    order = _purchase_order(
        purchase_order_sn="TEST_PO_DUP",
        packages=[_package("TEST_TK_1"), _package("TEST_TK_1")],
    )
    _install_list_client(fake_client, [order])

    _run_sync(db_session, fake_client)

    rows = _link_rows(db_session)
    assert len(rows) == 1
    assert (rows[0]["purchase_order_sn"], rows[0]["platform_order_sn"]) == (
        "TEST_PO_DUP",
        "TEST_TK_1",
    )


@pytest.mark.parametrize(
    "case",
    [
        "missing_purchase_order_sn",
        "missing_platform_order_sn",
        "missing_package_platform",
        "non_tiktok_package",
        "non_1688_platform",
    ],
)
def test_invalid_or_unrelated_records_are_ignored(
    db_session: Session,
    fake_client: Any,
    miaoshou_credentials_row: Any,
    case: str,
) -> None:
    _job_module()
    if case == "missing_purchase_order_sn":
        order = _purchase_order(purchase_order_sn=None)
    elif case == "missing_platform_order_sn":
        order = _purchase_order(packages=[_package(None)])
    elif case == "missing_package_platform":
        order = _purchase_order(packages=[_package("TEST_TK_1", platform=None)])
    elif case == "non_tiktok_package":
        order = _purchase_order(packages=[_package("TEST_TK_1", platform="shopee")])
    else:
        order = _purchase_order(platform_name="taobao")
    _install_list_client(fake_client, [order])

    _run_sync(db_session, fake_client)

    assert _link_rows(db_session) == []
    if case in {"missing_purchase_order_sn", "missing_platform_order_sn"}:
        issue_types = set(
            db_session.execute(
                text(
                    "SELECT issue_type FROM miaoshou.sync_issues "
                    "WHERE resource = 'purchase_order_links' "
                    "AND resolved_at IS NULL"
                )
            ).scalars()
        )
        assert issue_types == {
            "ORDER_LINK_PURCHASE_ID_MISSING"
            if case == "missing_purchase_order_sn"
            else "ORDER_LINK_PLATFORM_ID_MISSING"
        }


def test_replaying_same_response_is_idempotent(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    _job_module()
    order = _purchase_order(
        purchase_order_sn="TEST_PO_REPLAY",
        packages=[_package("TEST_TK_REPLAY")],
    )
    _install_list_client(fake_client, [order])

    _run_sync(db_session, fake_client)
    first = _link_rows(db_session)
    _run_sync(db_session, fake_client)
    second = _link_rows(db_session)

    assert len(first) == 1
    assert len(second) == 1
    assert second[0]["id"] == first[0]["id"]
    assert second[0]["active"] is True


def test_global_dedup_across_miaoshou_web_and_miaoshou_credentials(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    _job_module()
    legacy_credential = upsert_credentials(
        db_session,
        provider="miaoshou_web",
        external_account_id="TEST_LEGACY_WEB",
        plaintext_access_token="TEST_LEGACY_ACCESS",
        plaintext_refresh_token="TEST_LEGACY_REFRESH",
    )
    db_session.flush()
    legacy_raw = MiaoshouPurchaseOrderRawRecord(
        credential_id=legacy_credential.id,
        external_purchase_order_id="TEST_PO_GLOBAL",
        endpoint="TEST_legacy_purchase_record",
        payload={"TEST": "legacy"},
        payload_hash="TEST_LEGACY_HASH",
    )
    db_session.add(legacy_raw)
    db_session.flush()
    seeded_link_id = _seed_link(
        db_session,
        credential_id=legacy_credential.id,
        raw_record_id=legacy_raw.id,
        purchase_order_sn="TEST_PO_GLOBAL",
        platform_order_sn="TEST_TK_GLOBAL",
    )
    _install_list_client(
        fake_client,
        [
            _purchase_order(
                purchase_order_sn="TEST_PO_GLOBAL",
                packages=[_package("TEST_TK_GLOBAL")],
            )
        ],
    )

    _run_sync(db_session, fake_client)

    rows = _link_rows(db_session)
    assert len(rows) == 1
    assert rows[0]["id"] == seeded_link_id
    assert rows[0]["credential_id"] == miaoshou_credentials_row.id
    assert rows[0]["active"] is True


def test_older_captured_at_does_not_overwrite_newer_link_state(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    _job_module()
    future = datetime.now(UTC) + timedelta(days=1)
    newer_raw = MiaoshouPurchaseOrderRawRecord(
        credential_id=miaoshou_credentials_row.id,
        external_purchase_order_id="TEST_PO_OLD_CAPTURE",
        endpoint="TEST_purchase_record",
        payload={"TEST": "newer capture"},
        payload_hash="TEST_NEWER_CAPTURE_HASH",
        captured_at=future,
    )
    db_session.add(newer_raw)
    db_session.flush()
    seeded_link_id = _seed_link(
        db_session,
        credential_id=miaoshou_credentials_row.id,
        raw_record_id=newer_raw.id,
        purchase_order_sn="TEST_PO_OLD_CAPTURE",
        platform_order_sn="TEST_TK_OLD_CAPTURE",
        active=False,
        removed_at=future,
    )
    _install_list_client(
        fake_client,
        [
            _purchase_order(
                purchase_order_sn="TEST_PO_OLD_CAPTURE",
                packages=[_package("TEST_TK_OLD_CAPTURE")],
            )
        ],
    )

    _run_sync(db_session, fake_client)

    rows = _link_rows(db_session)
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == seeded_link_id
    assert row["active"] is False
    assert row["removed_at"] is not None
    assert row["raw_record_id"] == newer_raw.id


def test_raw_payload_is_redacted_and_traceable(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    _job_module()
    order = _purchase_order(
        purchase_order_sn="TEST_PO_RAW",
        packages=[_package("TEST_TK_RAW")],
    )
    order["autoLoginToken"] = "TEST_SECRET_TOKEN"
    order["metadata"] = {
        "cookie": "TEST_SECRET_COOKIE",
        "keep": "TEST_VISIBLE_VALUE",
    }
    _install_list_client(fake_client, [order])

    _run_sync(db_session, fake_client)

    rows = _link_rows(db_session)
    assert len(rows) == 1
    raw = db_session.execute(
        select(MiaoshouPurchaseOrderRawRecord).where(
            MiaoshouPurchaseOrderRawRecord.id == rows[0]["raw_record_id"]
        )
    ).scalar_one()
    assert raw.credential_id == miaoshou_credentials_row.id
    assert raw.external_purchase_order_id == "TEST_PO_RAW"
    assert "purchase_record" in raw.endpoint
    assert raw.payload is not None
    assert raw.payload["autoLoginToken"] == "***REDACTED***"
    assert raw.payload["metadata"]["cookie"] == "***REDACTED***"
    assert raw.payload["metadata"]["keep"] == "TEST_VISIBLE_VALUE"
    serialized = json.dumps(raw.payload, ensure_ascii=False)
    assert "TEST_SECRET_TOKEN" not in serialized
    assert "TEST_SECRET_COOKIE" not in serialized


def test_explicit_non_normal_relation_is_inactive(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    _install_list_client(
        fake_client,
        [
            _purchase_order(
                purchase_order_sn="TEST_PO_INACTIVE",
                packages=[_package("TEST_TK_INACTIVE", relate_status="cancelled")],
            )
        ],
    )

    _run_sync(db_session, fake_client)

    rows = _link_rows(db_session)
    assert len(rows) == 1
    assert rows[0]["active"] is False
    assert rows[0]["removed_at"] is not None


def test_missing_platform_id_issue_resolves_after_upstream_repairs_it(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    missing = _purchase_order(
        purchase_order_sn="TEST_PO_REPAIRED_ID",
        packages=[_package(None)],
    )
    _install_list_client(fake_client, [missing])
    _run_sync(db_session, fake_client)

    repaired = _purchase_order(
        purchase_order_sn="TEST_PO_REPAIRED_ID",
        packages=[_package("TEST_TK_REPAIRED_ID")],
    )
    _install_list_client(fake_client, [repaired])
    _run_sync(db_session, fake_client)

    resolved = db_session.execute(
        text(
            "SELECT resolved_at FROM miaoshou.sync_issues "
            "WHERE resource = 'purchase_order_links' "
            "AND issue_type = 'ORDER_LINK_PLATFORM_ID_MISSING' "
            "AND external_id = 'TEST_PO_REPAIRED_ID'"
        )
    ).scalar_one()
    assert resolved is not None
