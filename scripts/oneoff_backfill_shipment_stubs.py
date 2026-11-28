"""One-off backfill: upsert fulfillment.shipments stubs from orders/search JSON.

Historical ``integration.raw_records`` rows for
``/order/202309/orders/search`` already carry tracking fields, but the
orders job did not persist shipment stubs. This script walks those raw
payloads and upserts stubs for orders that already have a
``commerce.sales_orders`` row. Extraction rules are identical to the
orders write path (see ``tts_erp_v2.jobs.tiktok.shipment_stubs``).

Idempotent: a second run on the same raw rows updates the same
``(order_pk, external_package_id)`` stubs and does not invent extra
rows. Other endpoints are ignored. No schema changes.

Usage (test DB first; never point this at tts_erp / tts_erp_prod
without an explicit later production authorization):

    # preview — prints the dbname and counts, writes nothing
    TTS_ERP_DB_URL_TEST=postgresql://user@host:5432/tts_erp_test \\
      .venv/bin/python scripts/oneoff_backfill_shipment_stubs.py --dry-run

    # apply on the URL in TTS_ERP_DB_URL_TEST (or TTS_ERP_DB_URL)
    TTS_ERP_DB_URL_TEST=postgresql://user@host:5432/tts_erp_test \\
      .venv/bin/python scripts/oneoff_backfill_shipment_stubs.py --confirm
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ORDERS_SEARCH_ENDPOINT = "/order/202309/orders/search"
_PROD_SHAPED = frozenset({"tts_erp", "tts_erp_prod"})


def _normalize_sqlalchemy_url(url: str) -> str:
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


def _plain_url(url: str) -> str:
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


def resolve_db_url() -> str:
    """Prefer the explicit test URL so a leftover prod .env cannot win."""
    value = (
        os.environ.get("TTS_ERP_DB_URL_TEST") or os.environ.get("TTS_ERP_DB_URL") or ""
    ).strip()
    if not value:
        raise SystemExit(
            "TTS_ERP_DB_URL_TEST or TTS_ERP_DB_URL is required. "
            "For the first run, set TTS_ERP_DB_URL_TEST to a test database."
        )
    return value


def dbname_from_url(url: str) -> str:
    parsed = urlparse(_plain_url(url))
    return (parsed.path or "").lstrip("/").split("?")[0]


def is_prod_shaped_dbname(dbname: str) -> bool:
    return dbname in _PROD_SHAPED or dbname.startswith("tts_erp_prod_")


def _order_payload(payload: Any) -> dict[str, Any]:
    """Unwrap a raw_records payload into the order object."""
    if not isinstance(payload, dict):
        return {}
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(data, dict):
        return {}
    order = data.get("order")
    if isinstance(order, dict):
        return order
    orders = data.get("orders")
    if isinstance(orders, list) and orders and isinstance(orders[0], dict):
        return orders[0]
    return data


def run_backfill(session: Any, *, apply: bool) -> dict[str, int]:
    """Apply or preview stub upserts on an existing session.

    Used by tests (db_session) and by the CLI. The session is not
    committed here; the caller commits or rolls back.
    """
    from sqlalchemy import select

    from tts_erp_v2.db.models import RawRecord, SalesOrder, Shipment
    from tts_erp_v2.jobs.tiktok.shipment_stubs import (
        extract_shipment_stub,
        upsert_shipment_stub,
    )

    counts: dict[str, int] = {
        "raw_scanned": 0,
        "upserted": 0,
        "skipped_no_tracking": 0,
        "skipped_no_sales_order": 0,
        "skipped_ambiguous_shop": 0,
        "raw_value_mismatches": 0,
        "remaining_with_tn_no_shipment": 0,
    }

    rows = session.execute(
        select(RawRecord)
        .where(RawRecord.endpoint == ORDERS_SEARCH_ENDPOINT)
        .order_by(RawRecord.captured_at.asc(), RawRecord.id.asc())
    ).scalars().all()

    # Latest extract per (shop_pk, order_id) for the post-pass comparison.
    latest_by_order: dict[tuple[int, str], dict[str, Any]] = {}

    for raw_record in rows:
        counts["raw_scanned"] += 1
        fields = extract_shipment_stub(_order_payload(raw_record.payload))
        if fields is None:
            counts["skipped_no_tracking"] += 1
            continue
        matches = session.execute(
            select(SalesOrder).where(SalesOrder.order_id == fields["order_id"])
        ).scalars().all()
        if not matches:
            counts["skipped_no_sales_order"] += 1
            continue
        shops = {row.shop_pk for row in matches}
        if len(shops) != 1 or len(matches) != 1:
            counts["skipped_ambiguous_shop"] += 1
            continue
        sales_order = matches[0]
        latest_by_order[(sales_order.shop_pk, sales_order.order_id)] = fields
        if apply:
            upsert_shipment_stub(
                session,
                order_pk=sales_order.id,
                fields=fields,
                raw_record_id=raw_record.id,
            )
        counts["upserted"] += 1

    # Remaining: latest orders/search extract has a TN, sales_order
    # exists, but no shipment row yet (dry-run, or extract failed to
    # land). Also count field mismatches vs the latest raw extract.
    for (shop_pk, order_id), fields in latest_by_order.items():
        sales_order = session.execute(
            select(SalesOrder).where(
                SalesOrder.shop_pk == shop_pk,
                SalesOrder.order_id == order_id,
            )
        ).scalar_one()
        shipment = session.execute(
            select(Shipment).where(
                Shipment.order_pk == sales_order.id,
                Shipment.external_package_id == fields["external_package_id"],
            )
        ).scalar_one_or_none()
        if shipment is None:
            counts["remaining_with_tn_no_shipment"] += 1
            continue
        if (
            shipment.tracking_number != fields["tracking_number"]
            or shipment.provider_id != fields["provider_id"]
            or shipment.provider_name != fields["provider_name"]
        ):
            counts["raw_value_mismatches"] += 1

    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Backfill fulfillment.shipments stubs from "
            "/order/202309/orders/search raw JSON. Dry-run is the default."
        )
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview only; this is the default when --confirm is omitted.",
    )
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="Required to actually write shipment stubs.",
    )
    args = parser.parse_args(argv)
    if args.confirm and args.dry_run:
        parser.error("--confirm and --dry-run are mutually exclusive")
    if not args.confirm:
        args.dry_run = True

    db_url = resolve_db_url()
    dbname = dbname_from_url(db_url)
    print(f"[config] database name = {dbname!r}")
    print(
        "[config] prod-shaped = "
        + ("yes (refuse unless ALLOW_PROD_DESTRUCTIVE=1)" if is_prod_shaped_dbname(dbname) else "no")
    )
    # The guard / is_prod_shaped_db() only read TTS_ERP_DB_URL. Assign the
    # already-resolved URL (TTS_ERP_DB_URL_TEST wins) so a leftover test-shaped
    # TTS_ERP_DB_URL cannot mask a prod-shaped TEST URL and let --confirm
    # through without ALLOW_PROD_DESTRUCTIVE=1.
    os.environ["TTS_ERP_DB_URL"] = db_url
    from tts_erp_v2.api.deps import require_destructive_script_guard

    require_destructive_script_guard(
        script_name="oneoff_backfill_shipment_stubs",
        confirmation=args.confirm,
        dangerous=args.confirm,
    )

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    engine = create_engine(_normalize_sqlalchemy_url(db_url))
    try:
        with Session(engine) as session:
            counts = run_backfill(session, apply=not args.dry_run)
            if args.dry_run:
                session.rollback()
                print("[dry-run] no writes committed")
            else:
                session.commit()
                print("[done] committed")
        print(
            "[backfill] "
            + " ".join(f"{key}={value}" for key, value in counts.items())
        )
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
