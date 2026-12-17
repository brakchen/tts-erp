"""orders/search 写入运单桩（由 test_orders_job.py 无损拆分而来）。"""


from __future__ import annotations

from sqlalchemy import select

from tests._job_invocation import invoke_seeded_job
from tests.jobs_tiktok._orders_fixtures import (
    FakeProxy,
    _make_channel_account,
    _order_payload,
)
from tts_erp_v2.db.models import (
    SalesOrder,
    Shipment,
)
from tts_erp_v2.jobs.tiktok.orders import run as run_orders
from tts_erp_v2.sync_worker.job_runner import run_with_sync_job

# ─── Shipment stubs from orders/search ────────────────────────────


def test_orders_writes_shipment_stub_from_first_package(db_session) -> None:
    """orders/search upserts a shipment stub when a tracking number is present."""
    account = _make_channel_account(db_session, external_id="TEST_TT_ORD_STUB")
    proxy = FakeProxy(
        pages=[
            {
                "code": 0,
                "message": "ok",
                "data": {
                    "orders": [
                        _order_payload(
                            order_id="5800000000000101",
                            update_time=1_700_000_100,
                            status="SHIPPED",
                            extra={
                                "id": "5800000000000101",
                                "tracking_number": "TN_STUB",
                                "shipping_provider_id": "SP_ID",
                                "shipping_provider_name": "UPS Name",
                                "shipping_provider": "MUST_NOT_USE_THIS",
                                "packages": [
                                    {"id": "PKG_FIRST"},
                                    {"id": "PKG_SECOND"},
                                ],
                            },
                        )
                    ],
                    "next_page_token": "",
                },
            }
        ]
    )
    invoke_seeded_job(
        run_with_sync_job,
        db_session,
        job_name="tiktok.orders",
        credential_id=account.credential_id,
        inner=run_orders,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    so = db_session.execute(
        select(SalesOrder).where(SalesOrder.order_id == "5800000000000101")
    ).scalar_one()
    shipments = (
        db_session.execute(select(Shipment).where(Shipment.order_pk == so.id))
        .scalars()
        .all()
    )
    assert len(shipments) == 1
    shipment = shipments[0]
    assert shipment.external_package_id == "PKG_FIRST"
    assert shipment.tracking_number == "TN_STUB"
    assert shipment.provider_id == "SP_ID"
    assert shipment.provider_name == "UPS Name"
    assert shipment.status is None


def test_orders_does_not_write_shipment_stub_without_tracking_number(
    db_session,
) -> None:
    account = _make_channel_account(db_session, external_id="TEST_TT_ORD_NO_TN")
    proxy = FakeProxy(
        pages=[
            {
                "code": 0,
                "message": "ok",
                "data": {
                    "orders": [
                        _order_payload(
                            order_id="5800000000000102",
                            update_time=1_700_000_100,
                            status="UNSHIPPED",
                            extra={
                                "shipping_provider_name": "UPS Name",
                                "packages": [{"id": "PKG_NO_TN"}],
                            },
                        )
                    ],
                    "next_page_token": "",
                },
            }
        ]
    )
    invoke_seeded_job(
        run_with_sync_job,
        db_session,
        job_name="tiktok.orders",
        credential_id=account.credential_id,
        inner=run_orders,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    so = db_session.execute(
        select(SalesOrder).where(SalesOrder.order_id == "5800000000000102")
    ).scalar_one()
    shipments = (
        db_session.execute(select(Shipment).where(Shipment.order_pk == so.id))
        .scalars()
        .all()
    )
    assert shipments == []


def test_orders_shipment_stub_synthesizes_package_id_from_order_id(
    db_session,
) -> None:
    account = _make_channel_account(db_session, external_id="TEST_TT_ORD_SYN_PKG")
    proxy = FakeProxy(
        pages=[
            {
                "code": 0,
                "message": "ok",
                "data": {
                    "orders": [
                        _order_payload(
                            order_id="5800000000000103",
                            update_time=1_700_000_100,
                            status="SHIPPED",
                            extra={"tracking_number": "TN_SYN"},
                        )
                    ],
                    "next_page_token": "",
                },
            }
        ]
    )
    invoke_seeded_job(
        run_with_sync_job,
        db_session,
        job_name="tiktok.orders",
        credential_id=account.credential_id,
        inner=run_orders,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    shipment = db_session.execute(
        select(Shipment).where(Shipment.external_package_id == "5800000000000103")
    ).scalar_one()
    assert shipment.tracking_number == "TN_SYN"
