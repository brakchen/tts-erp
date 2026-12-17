"""test_logistics_job 共享的测试夹具与 payload 构造函数（由 test_logistics_job.py 无损拆分而来）。"""


from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select

from tts_erp_v2.db.models import (
    ChannelAccount,
    Credentials,
    RawRecord,
    SalesOrder,
)


def _expected_payload_hash(payload: Any) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


class FakeProxy:
    """Responds to the tracking endpoint; key by order_id."""

    def __init__(self, *, tracking_by_order: dict[str, dict] | None = None):
        self.tracking_by_order = dict(tracking_by_order or {})
        self.calls: list[tuple[str, str]] = []

    def __call__(self, method: str, path: str, body=None):
        self.calls.append((method, path))
        # path looks like /fulfillment/202309/orders/<order_id>/tracking
        for order_id, payload in self.tracking_by_order.items():
            if f"/orders/{order_id}/tracking" in path:
                return payload
        return {"code": 0, "data": {"tracking": []}}


def _make_account_with_order(
    session, *, shop_id: str = "TEST_TT_LOG_SHOP", order_id: str = "TEST_SO_L"
) -> ChannelAccount:
    cred = Credentials(
        provider="tiktok",
        external_account_id=shop_id,
        ciphertext=b"\x00" * 32,
    )
    session.add(cred)
    session.flush()
    acct = ChannelAccount(
        platform="tiktok",
        shop_id=shop_id,
        credential_id=cred.id,
        status="active",
    )
    session.add(acct)
    session.flush()
    so = SalesOrder(
        shop_pk=acct.id,
        order_id=order_id,
        status="SHIPPED",
    )
    session.add(so)
    session.flush()
    return acct


def _seed_orders_raw_record(
    session,
    *,
    order_id: str,
    tracking_number: str = "TN1",
    provider_id: str = "UPS",
    provider_name: str = "UPS",
    package_id: str | None = None,
    seed_stub: bool = True,
) -> RawRecord:
    payload: dict[str, Any] = {
        "id": order_id,
        "tracking_number": tracking_number,
        "shipping_provider_id": provider_id,
        "shipping_provider_name": provider_name,
    }
    if package_id is not None:
        payload["packages"] = [{"id": package_id}]
    rr = RawRecord(
        endpoint="/order/202309/orders/search",
        external_id=order_id,
        payload=payload,
    )
    session.add(rr)
    session.flush()
    if seed_stub:
        from tts_erp_v2.jobs.tiktok.shipment_stubs import maybe_upsert_shipment_stub

        order = session.execute(
            select(SalesOrder).where(SalesOrder.order_id == order_id)
        ).scalar_one_or_none()
        if order is not None:
            maybe_upsert_shipment_stub(
                session, order_pk=order.id, raw=payload, raw_record_id=rr.id,
            )
    return rr


def _tracking_payload(*events: dict) -> dict:
    return {"code": 0, "data": {"tracking": list(events)}}
