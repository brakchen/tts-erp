"""Mapping coverage for Miaoshou purchase-order links to ERP shops/orders.

Only the public ``sync_purchase_order_links`` entry point and persisted table
state are used; the job module is imported at test runtime so a missing
implementation reports as a test failure instead of a collection error.
"""

from __future__ import annotations

import importlib
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests._job_invocation import invoke_seeded_job
from tts_erp_v2.db.models.commerce import ChannelAccount, SalesOrder
from tts_erp_v2.db.models.miaoshou import (
    MiaoshouPackage,
    MiaoshouPackageItem,
    MiaoshouPackageRawRecord,
    MiaoshouPurchaseOrderRawRecord,
)
from tts_erp_v2.db.models.procurement import ProcurementAccount

pytestmark = [pytest.mark.domain_miaoshou, pytest.mark.layer_integration]

MODULE_PATH = "tts_erp_v2.jobs.miaoshou.purchase_order_links"
RESOURCE = "purchase_order_links"
SHANGHAI = ZoneInfo("Asia/Shanghai")
LINK_TABLE_SQL = (
    "SELECT id, credential_id, raw_record_id, purchase_order_sn, "
    "platform_order_sn, shop_pk, order_pk, active, removed_at "
    "FROM miaoshou.tiktok_purchase_order_links "
    "ORDER BY purchase_order_sn, platform_order_sn"
)
ISSUE_TABLE_SQL = (
    "SELECT id, credential_id, resource, issue_type, external_id, details, "
    "resolved_at "
    "FROM miaoshou.sync_issues "
    "WHERE resource = :resource "
    "ORDER BY id"
)


def _job_module() -> Any:
    return importlib.import_module(MODULE_PATH)


def _recent_stamp() -> str:
    return datetime.now(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")


def _package(
    platform_order_sn: str,
    *,
    platform_item_id: str,
    shop_name: str,
) -> dict[str, Any]:
    return {
        "shopName": shop_name,
        "platform": "tiktok",
        "relateStatus": "normal",
        "platformOrderSn": platform_order_sn,
        "purchaseItems": [{"platformItemId": platform_item_id}],
    }


def _purchase_order(
    purchase_order_sn: str,
    platform_order_sn: str,
    *,
    platform_item_id: str,
    shop_name: str,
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
                "sourceTitle": "TEST MAP OFFER",
                "sourceSkuSubName": "TEST MAP SKU",
                "sourceQuantity": "1",
                "sourceUnitPrice": "26.00",
            }
        ],
        "opOrderPackageList": [
            _package(
                platform_order_sn,
                platform_item_id=platform_item_id,
                shop_name=shop_name,
            )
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
) -> Any:
    module = _job_module()
    result = invoke_seeded_job(
        module.sync_purchase_order_links,
        session,
        client=fake_client,
        external_account_id="TEST_license_1",
        max_retries=0,
        full_reconcile=False,
    )
    session.commit()
    return result


def _seed_package(
    session: Session,
    *,
    credential_id: int,
    platform_order_sn: str,
    shop_id: str,
    shop_name: str,
    platform_product_id: str,
    suffix: str,
) -> MiaoshouPackage:
    raw = MiaoshouPackageRawRecord(
        credential_id=credential_id,
        external_package_id=f"TEST_MAP_RAW_{suffix}",
        endpoint="TEST_miaoshou.package.search",
        payload={"TEST": "map"},
        payload_hash=f"TEST_MAP_HASH_{suffix}",
    )
    session.add(raw)
    session.flush()
    package = MiaoshouPackage(
        credential_id=credential_id,
        external_package_id=f"TEST_MAP_PKG_{suffix}",
        raw_record_id=raw.id,
        source_endpoint="TEST_miaoshou.package.search",
        platform="tiktok",
        site="VN",
        shop_id=shop_id,
        shop_name=shop_name,
        platform_order_sn=platform_order_sn,
        raw_payload={"TEST": "map"},
    )
    session.add(package)
    session.flush()
    session.add(
        MiaoshouPackageItem(
            package_id=package.id,
            external_package_item_id=f"TEST_MAP_ITEM_{suffix}",
            platform_product_id=platform_product_id,
            raw_payload={"TEST": "map"},
            active=True,
        )
    )
    session.flush()
    return package


def _seed_store_chain(
    session: Session,
    *,
    shop_id: str,
    shop_name: str,
    channel_shop_id: str,
    order_ids: list[str],
) -> tuple[int, list[int]]:
    session.add(
        ProcurementAccount(
            provider="miaoshou",
            external_account_id=shop_id,
            account_name=shop_name,
        )
    )
    shop = ChannelAccount(
        platform="tiktok",
        shop_id=channel_shop_id,
        account_name=shop_name,
    )
    session.add(shop)
    session.flush()
    order_pks: list[int] = []
    for order_id in order_ids:
        order = SalesOrder(
            shop_pk=shop.id,
            order_id=order_id,
            status="COMPLETED",
            currency="VND",
        )
        session.add(order)
        session.flush()
        order_pks.append(int(order.id))
    return int(shop.id), order_pks


def _link_rows(session: Session) -> list[Any]:
    return list(session.execute(text(LINK_TABLE_SQL)).mappings().all())


def _issue_rows(session: Session) -> list[Any]:
    return list(
        session.execute(text(ISSUE_TABLE_SQL), {"resource": RESOURCE}).mappings().all()
    )


def _assert_unresolved_resource_issue(
    session: Session,
    *,
    credential_id: int,
) -> None:
    issues = _issue_rows(session)
    unresolved = [issue for issue in issues if issue["resolved_at"] is None]
    assert unresolved, "expected an unresolved purchase_order_links sync issue"
    assert all(issue["resource"] == RESOURCE for issue in unresolved)
    assert all(issue["credential_id"] == credential_id for issue in unresolved)


def test_unique_shop_and_order_mapping_writes_shop_and_order_pks(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    credential_id = int(miaoshou_credentials_row.id)
    _seed_package(
        db_session,
        credential_id=credential_id,
        platform_order_sn="TEST_MAP_TK_UNIQUE",
        shop_id="TEST_MAP_MS_SHOP_UNIQUE",
        shop_name="TEST MAP STORE UNIQUE",
        platform_product_id="TEST_MAP_SPU_UNIQUE",
        suffix="UNIQUE",
    )
    shop_pk, order_pks = _seed_store_chain(
        db_session,
        shop_id="TEST_MAP_MS_SHOP_UNIQUE",
        shop_name="TEST MAP STORE UNIQUE",
        channel_shop_id="TEST_MAP_CH_SHOP_UNIQUE",
        order_ids=["TEST_MAP_TK_UNIQUE"],
    )
    order_pk = order_pks[0]
    _install_paged_orders(
        fake_client,
        [
            _purchase_order(
                "TEST_MAP_PO_UNIQUE",
                "TEST_MAP_TK_UNIQUE",
                platform_item_id="TEST_MAP_SPU_UNIQUE",
                shop_name="TEST MAP STORE UNIQUE",
            )
        ],
    )

    _run_sync(db_session, fake_client)

    rows = _link_rows(db_session)
    assert len(rows) == 1
    row = rows[0]
    assert row["purchase_order_sn"] == "TEST_MAP_PO_UNIQUE"
    assert row["platform_order_sn"] == "TEST_MAP_TK_UNIQUE"
    assert row["credential_id"] == credential_id
    assert row["raw_record_id"] is not None
    assert row["active"] is True
    assert row["removed_at"] is None
    assert row["shop_pk"] == shop_pk
    assert row["order_pk"] == order_pk
    assert [
        issue for issue in _issue_rows(db_session) if issue["resolved_at"] is None
    ] == []


@pytest.mark.parametrize(
    "ambiguity",
    ["two_package_shops", "duplicate_channel_account_name"],
)
def test_cross_shop_ambiguity_keeps_external_links_and_records_issue(
    db_session: Session,
    fake_client: Any,
    miaoshou_credentials_row: Any,
    ambiguity: str,
) -> None:
    credential_id = int(miaoshou_credentials_row.id)
    platform_order_sn = "TEST_MAP_TK_AMBIG"
    if ambiguity == "two_package_shops":
        _seed_package(
            db_session,
            credential_id=credential_id,
            platform_order_sn=platform_order_sn,
            shop_id="TEST_MAP_MS_AMBIG_A",
            shop_name="TEST MAP AMBIG STORE A",
            platform_product_id="TEST_MAP_SPU_AMBIG",
            suffix="AMBIG_A",
        )
        _seed_package(
            db_session,
            credential_id=credential_id,
            platform_order_sn=platform_order_sn,
            shop_id="TEST_MAP_MS_AMBIG_B",
            shop_name="TEST MAP AMBIG STORE B",
            platform_product_id="TEST_MAP_SPU_AMBIG",
            suffix="AMBIG_B",
        )
        _seed_store_chain(
            db_session,
            shop_id="TEST_MAP_MS_AMBIG_A",
            shop_name="TEST MAP AMBIG STORE A",
            channel_shop_id="TEST_MAP_CH_AMBIG_A",
            order_ids=[platform_order_sn],
        )
        _seed_store_chain(
            db_session,
            shop_id="TEST_MAP_MS_AMBIG_B",
            shop_name="TEST MAP AMBIG STORE B",
            channel_shop_id="TEST_MAP_CH_AMBIG_B",
            order_ids=[platform_order_sn],
        )
    else:
        _seed_package(
            db_session,
            credential_id=credential_id,
            platform_order_sn=platform_order_sn,
            shop_id="TEST_MAP_MS_DUP",
            shop_name="TEST MAP DUP STORE",
            platform_product_id="TEST_MAP_SPU_AMBIG",
            suffix="DUP_SHOP",
        )
        db_session.add(
            ProcurementAccount(
                provider="miaoshou",
                external_account_id="TEST_MAP_MS_DUP",
                account_name="TEST MAP DUP STORE",
            )
        )
        for channel_shop_id in (
            "TEST_MAP_CH_DUP_1",
            "TEST_MAP_CH_DUP_2",
        ):
            shop = ChannelAccount(
                platform="tiktok",
                shop_id=channel_shop_id,
                account_name="TEST MAP DUP STORE",
            )
            db_session.add(shop)
            db_session.flush()
            db_session.add(
                SalesOrder(
                    shop_pk=shop.id,
                    order_id=platform_order_sn,
                    currency="VND",
                )
            )
        db_session.flush()
    _install_paged_orders(
        fake_client,
        [
            _purchase_order(
                "TEST_MAP_PO_AMBIG",
                platform_order_sn,
                platform_item_id="TEST_MAP_SPU_AMBIG",
                shop_name="TEST MAP AMBIG STORE A",
            )
        ],
    )

    _run_sync(db_session, fake_client)

    rows = _link_rows(db_session)
    assert len(rows) == 1
    row = rows[0]
    assert row["purchase_order_sn"] == "TEST_MAP_PO_AMBIG"
    assert row["platform_order_sn"] == platform_order_sn
    assert row["credential_id"] == credential_id
    assert row["raw_record_id"] is not None
    assert row["active"] is True
    assert row["removed_at"] is None
    assert row["shop_pk"] is None
    assert row["order_pk"] is None
    _assert_unresolved_resource_issue(db_session, credential_id=credential_id)


def test_missing_sales_order_keeps_external_links_and_records_issue(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    credential_id = int(miaoshou_credentials_row.id)
    platform_order_sn = "TEST_MAP_TK_NO_ORDER"
    _seed_package(
        db_session,
        credential_id=credential_id,
        platform_order_sn=platform_order_sn,
        shop_id="TEST_MAP_MS_SHOP_NO_ORDER",
        shop_name="TEST MAP STORE NO ORDER",
        platform_product_id="TEST_MAP_SPU_NO_ORDER",
        suffix="NO_ORDER",
    )
    _seed_store_chain(
        db_session,
        shop_id="TEST_MAP_MS_SHOP_NO_ORDER",
        shop_name="TEST MAP STORE NO ORDER",
        channel_shop_id="TEST_MAP_CH_SHOP_NO_ORDER",
        order_ids=[],
    )
    _install_paged_orders(
        fake_client,
        [
            _purchase_order(
                "TEST_MAP_PO_NO_ORDER",
                platform_order_sn,
                platform_item_id="TEST_MAP_SPU_NO_ORDER",
                shop_name="TEST MAP STORE NO ORDER",
            )
        ],
    )

    _run_sync(db_session, fake_client)

    rows = _link_rows(db_session)
    assert len(rows) == 1
    row = rows[0]
    assert row["purchase_order_sn"] == "TEST_MAP_PO_NO_ORDER"
    assert row["platform_order_sn"] == platform_order_sn
    assert row["credential_id"] == credential_id
    assert row["raw_record_id"] is not None
    assert row["active"] is True
    assert row["removed_at"] is None
    assert row["shop_pk"] is None
    assert row["order_pk"] is None
    _assert_unresolved_resource_issue(db_session, credential_id=credential_id)


def test_package_shop_name_resolves_without_legacy_procurement_account(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    credential_id = int(miaoshou_credentials_row.id)
    _seed_package(
        db_session,
        credential_id=credential_id,
        platform_order_sn="TEST_MAP_TK_DIRECT",
        shop_id="TEST_MAP_MS_SHOP_DIRECT",
        shop_name="TEST MAP STORE DIRECT",
        platform_product_id="TEST_MAP_SPU_DIRECT",
        suffix="DIRECT",
    )
    shop = ChannelAccount(
        platform="tiktok",
        shop_id="TEST_MAP_CH_SHOP_DIRECT",
        account_name="TEST MAP STORE DIRECT",
    )
    db_session.add(shop)
    db_session.flush()
    order = SalesOrder(
        shop_pk=shop.id,
        order_id="TEST_MAP_TK_DIRECT",
        currency="VND",
    )
    db_session.add(order)
    db_session.flush()
    _install_paged_orders(
        fake_client,
        [
            _purchase_order(
                "TEST_MAP_PO_DIRECT",
                "TEST_MAP_TK_DIRECT",
                platform_item_id="TEST_MAP_SPU_DIRECT",
                shop_name="TEST MAP STORE DIRECT",
            )
        ],
    )

    _run_sync(db_session, fake_client)

    row = _link_rows(db_session)[0]
    assert row["shop_pk"] == shop.id
    assert row["order_pk"] == order.id


def test_temporary_mapping_failure_preserves_confirmed_internal_links(
    db_session: Session, fake_client: Any, miaoshou_credentials_row: Any
) -> None:
    credential_id = int(miaoshou_credentials_row.id)
    shop = ChannelAccount(
        platform="tiktok",
        shop_id="TEST_MAP_CH_SHOP_EXISTING",
        account_name="TEST MAP STORE EXISTING",
    )
    db_session.add(shop)
    db_session.flush()
    order = SalesOrder(
        shop_pk=shop.id,
        order_id="TEST_MAP_TK_EXISTING",
        currency="VND",
    )
    db_session.add(order)
    raw = MiaoshouPurchaseOrderRawRecord(
        credential_id=credential_id,
        external_purchase_order_id="TEST_MAP_PO_EXISTING",
        endpoint="TEST_existing",
        payload={"TEST": "existing"},
        payload_hash="TEST_MAP_EXISTING_HASH",
    )
    db_session.add_all([order, raw])
    db_session.flush()
    db_session.execute(
        text(
            "INSERT INTO miaoshou.tiktok_purchase_order_links "
            "(credential_id, raw_record_id, purchase_order_sn, platform_order_sn, "
            "shop_pk, order_pk) VALUES (:credential_id, :raw_record_id, "
            "'TEST_MAP_PO_EXISTING', 'TEST_MAP_TK_EXISTING', :shop_pk, :order_pk)"
        ),
        {
            "credential_id": credential_id,
            "raw_record_id": raw.id,
            "shop_pk": shop.id,
            "order_pk": order.id,
        },
    )
    _install_paged_orders(
        fake_client,
        [
            _purchase_order(
                "TEST_MAP_PO_EXISTING",
                "TEST_MAP_TK_EXISTING",
                platform_item_id="TEST_MAP_SPU_NOT_YET_SYNCED",
                shop_name="TEST MAP STORE EXISTING",
            )
        ],
    )

    _run_sync(db_session, fake_client)

    row = _link_rows(db_session)[0]
    assert row["shop_pk"] == shop.id
    assert row["order_pk"] == order.id
    _assert_unresolved_resource_issue(db_session, credential_id=credential_id)
