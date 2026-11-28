"""Shared shipment-stub helpers for TikTok order payloads.

Orders-search (and, when the fields are actually present, order detail)
already carries ``tracking_number`` / ``shipping_provider_id`` /
``shipping_provider_name`` / ``packages``. Logistics used to rediscover
those values by scanning ``integration.raw_records``. The write path
and the one-off backfill now persist a ``fulfillment.shipments`` stub
so later tracking refresh can start from the business tables.

Rules (must stay aligned with tiktok.logistics):

* Only the first ``packages`` item is used.
* When that item has no id, ``external_package_id`` falls back to the
  order id.
* ``provider_name`` is ``shipping_provider_name``, never
  ``shipping_provider``.
* No tracking number means no stub row.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from tts_erp_v2.db.models import Shipment

ORDERS_SEARCH_ENDPOINT = "/order/202309/orders/search"


def extract_shipment_stub(raw: Any) -> dict[str, Any] | None:
    """Return stub fields from an order payload, or ``None`` if no TN.

    The returned dict is ready for :func:`upsert_shipment_stub` and also
    includes ``order_id`` for callers that need it. ``upsert_shipment_stub``
    ignores ``order_id``.
    """
    if not isinstance(raw, dict):
        return None
    order_id = raw.get("order_id") or raw.get("id")
    if not order_id:
        return None
    tracking = raw.get("tracking_number")
    if tracking is not None:
        tracking = str(tracking).strip()
    if not tracking:
        return None
    order_id = str(order_id)
    packages = raw.get("packages")
    pkg_id = None
    if isinstance(packages, list) and packages and isinstance(packages[0], dict):
        pkg_id = packages[0].get("id")
    provider_id = raw.get("shipping_provider_id")
    provider_name = raw.get("shipping_provider_name")
    return {
        "order_id": order_id,
        "tracking_number": tracking,
        "external_package_id": str(pkg_id) if pkg_id else order_id,
        "provider_id": None if provider_id is None else str(provider_id),
        "provider_name": None if provider_name is None else str(provider_name),
    }


def upsert_shipment_stub(
    session: Session,
    *,
    order_pk: int,
    fields: dict[str, Any],
    raw_record_id: int | None = None,
) -> int:
    """Insert or update a shipment stub; do not touch logistics status."""
    now = datetime.now(tz=UTC)
    insert_values: dict[str, Any] = {
        "order_pk": order_pk,
        "external_package_id": fields["external_package_id"],
        "tracking_number": fields["tracking_number"],
        "provider_id": fields.get("provider_id"),
        "provider_name": fields.get("provider_name"),
        "updated_at": now,
    }
    if raw_record_id is not None:
        insert_values["raw_record_id"] = raw_record_id
    update_cols = {
        "tracking_number": insert_values["tracking_number"],
        "provider_id": insert_values["provider_id"],
        "provider_name": insert_values["provider_name"],
        "updated_at": now,
    }
    if raw_record_id is not None:
        update_cols["raw_record_id"] = raw_record_id
    session.execute(
        pg_insert(Shipment)
        .values(**insert_values)
        .on_conflict_do_update(
            index_elements=["order_pk", "external_package_id"],
            set_=update_cols,
        )
    )
    row = session.execute(
        select(Shipment).where(
            Shipment.order_pk == order_pk,
            Shipment.external_package_id == fields["external_package_id"],
        )
    ).scalar_one()
    return row.id


def maybe_upsert_shipment_stub(
    session: Session,
    *,
    order_pk: int,
    raw: Any,
    raw_record_id: int | None = None,
) -> int | None:
    """Upsert a stub when the payload actually carries a tracking number."""
    fields = extract_shipment_stub(raw)
    if fields is None:
        return None
    return upsert_shipment_stub(
        session,
        order_pk=order_pk,
        fields=fields,
        raw_record_id=raw_record_id,
    )


__all__ = [
    "ORDERS_SEARCH_ENDPOINT",
    "extract_shipment_stub",
    "maybe_upsert_shipment_stub",
    "upsert_shipment_stub",
]
