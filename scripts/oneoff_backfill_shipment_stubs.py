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

Raw rows are streamed in keyset batches of ``RAW_BATCH_SIZE`` so the
process does not load every payload at once. ``sales_orders`` is
preloaded once (id / order_id / shop_pk only). Each raw page keeps only the last extract per
``(order_pk, external_package_id)`` (keyset order), batch-loads
existing shipments, and skips the write when tracking_number /
provider_id / provider_name already match that latest value, so
unchanged stubs are not UPDATE'd (no ``updated_at`` bump, no triggers). The remaining /
mismatch pass also loads shipments in batches. ``--confirm`` commits
after each raw batch; ``--dry-run`` never commits.

Writes in this script stay on its own path and do not change
``upsert_shipment_stub`` (the live order-write helper).

Usage (test DB first; never point this at tts_erp / tts_erp_prod
without an explicit later production authorization). Prefer
``python -u`` so progress is not trapped in a block-buffered pipe:

    # preview — prints the dbname, progress, and counts, writes nothing
    TTS_ERP_DB_URL_TEST=postgresql://user@host:5432/tts_erp_test \
      .venv/bin/python -u scripts/oneoff_backfill_shipment_stubs.py --dry-run

    # apply on the URL in TTS_ERP_DB_URL_TEST (or TTS_ERP_DB_URL)
    TTS_ERP_DB_URL_TEST=postgresql://user@host:5432/tts_erp_test \
      .venv/bin/python -u scripts/oneoff_backfill_shipment_stubs.py --confirm

Resume after an interrupted --confirm that already committed the first
N orders/search raw rows (exclusive keyset cursor). Do not re-scan the
prefix, because earlier batches may have written older captured_at
values that a later row should overwrite.

    # 1) read-only: locate the Nth orders/search raw row (N=51000 for
    #    the interrupted production run). Selects only captured_at and
    #    id — no payload, no backfill, no writes. Prints the cursor and
    #    exits.
    TTS_ERP_DB_URL_TEST=postgresql://user@host:5432/tts_erp_test \
      .venv/bin/python -u scripts/oneoff_backfill_shipment_stubs.py \
      --print-cursor-after-n 51000

    # 2) resume after that cursor (already-seen, exclusive: the Nth
    #    row is not processed again). Same --confirm / --dry-run rules.
    TTS_ERP_DB_URL_TEST=postgresql://user@host:5432/tts_erp_test \
      .venv/bin/python -u scripts/oneoff_backfill_shipment_stubs.py \
      --confirm \
      --after-captured-at '<captured_at from step 1>' \
      --after-id <id from step 1>
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ORDERS_SEARCH_ENDPOINT = "/order/202309/orders/search"
_PROD_SHAPED = frozenset({"tts_erp", "tts_erp_prod"})

# Raw rows pulled and (on --confirm) committed together. Named so tests
# can pass a smaller size and operators can see the cadence in logs.
RAW_BATCH_SIZE = 500


def _emit(message: str) -> None:
    """Print a line and flush immediately so a later OOM still leaves a trail."""
    print(message, flush=True)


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


def _as_utc(value: datetime) -> datetime:
    """Normalize a timestamp to timezone-aware UTC for keyset comparison."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def format_cursor_captured_at(value: Any) -> str:
    """Stable ISO-8601 UTC form that ``parse_cursor_captured_at`` accepts.

    ``captured_at`` is a timestamptz. Normalizing to aware UTC before
    print/parse keeps the exclusive keyset cursor on the same row.
    """
    if isinstance(value, datetime):
        return _as_utc(value).isoformat()
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def parse_cursor_captured_at(text: str) -> datetime:
    raw = text.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise SystemExit(
            f"--after-captured-at must be an ISO-8601 timestamp, got {text!r}"
        ) from exc
    return _as_utc(parsed)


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


def _preload_sales_order_index(session: Any) -> dict[str, list[tuple[int, int]]]:
    """Map order_id -> [(sales_order.id, shop_pk), ...] without ORM instances."""
    from sqlalchemy import select

    from tts_erp_v2.db.models import SalesOrder

    index: dict[str, list[tuple[int, int]]] = {}
    rows = session.execute(
        select(SalesOrder.id, SalesOrder.order_id, SalesOrder.shop_pk).execution_options(
            yield_per=2000
        )
    )
    for sales_order_id, order_id, shop_pk in rows:
        index.setdefault(order_id, []).append((int(sales_order_id), int(shop_pk)))
    return index


def _fetch_raw_batch(
    session: Any,
    *,
    batch_size: int,
    cursor: tuple[Any, int] | None,
) -> list[Any]:
    """Load one keyset page of raw id + payload + captured_at (no ORM entities)."""
    from sqlalchemy import select, tuple_

    from tts_erp_v2.db.models import RawRecord

    stmt = (
        select(RawRecord.id, RawRecord.payload, RawRecord.captured_at)
        .where(RawRecord.endpoint == ORDERS_SEARCH_ENDPOINT)
        .order_by(RawRecord.captured_at.asc(), RawRecord.id.asc())
        .limit(batch_size)
    )
    if cursor is not None:
        last_captured_at, last_id = cursor
        stmt = stmt.where(
            tuple_(RawRecord.captured_at, RawRecord.id) > tuple_(last_captured_at, last_id)
        )
    return list(session.execute(stmt).all())


def fetch_raw_cursor_after_n(session: Any, n: int) -> tuple[Any, int] | None:
    """Return ``(captured_at, id)`` of the Nth orders/search raw row.

    Rows are ordered by ``(captured_at, id)`` ascending, the same keyset
    used by the backfill. Only those two columns are selected — no
    payload. ``n`` is 1-based (``n=51000`` is the last raw row already
    committed in the interrupted production run). Returns ``None`` when
    fewer than ``n`` rows exist.
    """
    from sqlalchemy import select

    from tts_erp_v2.db.models import RawRecord

    if n < 1:
        raise ValueError("n must be >= 1")
    row = session.execute(
        select(RawRecord.captured_at, RawRecord.id)
        .where(RawRecord.endpoint == ORDERS_SEARCH_ENDPOINT)
        .order_by(RawRecord.captured_at.asc(), RawRecord.id.asc())
        .offset(n - 1)
        .limit(1)
    ).one_or_none()
    if row is None:
        return None
    return (row.captured_at, int(row.id))


def _load_shipments_by_keys(
    session: Any,
    keys: list[tuple[int, str]],
    *,
    batch_size: int,
) -> dict[tuple[int, str], tuple[str | None, str | None, str | None]]:
    """Batch-load shipment compare fields keyed by (order_pk, external_package_id)."""
    from sqlalchemy import select, tuple_

    from tts_erp_v2.db.models import Shipment

    found: dict[tuple[int, str], tuple[str | None, str | None, str | None]] = {}
    for offset in range(0, len(keys), batch_size):
        chunk = keys[offset : offset + batch_size]
        rows = session.execute(
            select(
                Shipment.order_pk,
                Shipment.external_package_id,
                Shipment.tracking_number,
                Shipment.provider_id,
                Shipment.provider_name,
            ).where(tuple_(Shipment.order_pk, Shipment.external_package_id).in_(chunk))
        ).all()
        for order_pk, package_id, tracking_number, provider_id, provider_name in rows:
            found[(int(order_pk), str(package_id))] = (
                tracking_number,
                provider_id,
                provider_name,
            )
    return found


def _stub_fields_match(
    existing: tuple[str | None, str | None, str | None],
    fields: dict[str, Any],
) -> bool:
    tracking_number, provider_id, provider_name = existing
    return (
        tracking_number == fields["tracking_number"]
        and provider_id == fields.get("provider_id")
        and provider_name == fields.get("provider_name")
    )


def _write_stub(
    session: Any,
    *,
    order_pk: int,
    fields: dict[str, Any],
    raw_record_id: int,
) -> None:
    """Insert or update stub columns without a follow-up SELECT of shipment id.

    Column set matches ``upsert_shipment_stub`` (tracking_number,
    provider_id, provider_name, raw_record_id, updated_at; no logistics
    status). Kept in this script so the live order-write helper is
    unchanged.
    """
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from tts_erp_v2.db.models import Shipment

    now = datetime.now(tz=UTC)
    insert_values: dict[str, Any] = {
        "order_pk": order_pk,
        "external_package_id": fields["external_package_id"],
        "tracking_number": fields["tracking_number"],
        "provider_id": fields.get("provider_id"),
        "provider_name": fields.get("provider_name"),
        "raw_record_id": raw_record_id,
        "updated_at": now,
    }
    update_cols = {
        "tracking_number": insert_values["tracking_number"],
        "provider_id": insert_values["provider_id"],
        "provider_name": insert_values["provider_name"],
        "raw_record_id": raw_record_id,
        "updated_at": now,
    }
    session.execute(
        pg_insert(Shipment)
        .values(**insert_values)
        .on_conflict_do_update(
            index_elements=["order_pk", "external_package_id"],
            set_=update_cols,
        )
    )


def _latest_pending_by_key(
    pending: list[tuple[int, dict[str, Any], int]],
) -> list[tuple[int, dict[str, Any], int]]:
    """Keep the last extract per ``(order_pk, external_package_id)``.

    ``pending`` is already in keyset order, so a later raw for the same
    key overwrites the earlier extract. The backfill must write that
    latest value once — never write an older extract first and then
    skip the newer one against a stale shipment snapshot.
    """
    latest: dict[tuple[int, str], tuple[int, dict[str, Any], int]] = {}
    for item in pending:
        order_pk, fields, _raw_id = item
        latest[(order_pk, str(fields["external_package_id"]))] = item
    return list(latest.values())


def _apply_pending_stubs(
    session: Any,
    pending: list[tuple[int, dict[str, Any], int]],
    *,
    batch_size: int,
) -> None:
    """Write only the latest extract per key, and only when it differs."""
    if not pending:
        return
    latest = _latest_pending_by_key(pending)
    keys = [
        (order_pk, str(fields["external_package_id"]))
        for order_pk, fields, _raw_id in latest
    ]
    existing = _load_shipments_by_keys(session, keys, batch_size=batch_size)
    for order_pk, fields, raw_id in latest:
        current = existing.get((order_pk, str(fields["external_package_id"])))
        if current is not None and _stub_fields_match(current, fields):
            continue
        _write_stub(
            session,
            order_pk=order_pk,
            fields=fields,
            raw_record_id=raw_id,
        )


def _emit_progress(counts: dict[str, int], *, batches: int) -> None:
    _emit(
        "[backfill] progress "
        + f"batches={batches} "
        + " ".join(
            f"{key}={counts[key]}"
            for key in (
                "raw_scanned",
                "upserted",
                "skipped_no_tracking",
                "skipped_no_sales_order",
                "skipped_ambiguous_shop",
            )
        )
    )


def run_backfill(
    session: Any,
    *,
    apply: bool,
    commit_batches: bool = False,
    batch_size: int = RAW_BATCH_SIZE,
    after_cursor: tuple[Any, int] | None = None,
) -> dict[str, int]:
    """Apply or preview stub upserts on an existing session.

    Used by tests (db_session) and by the CLI. Raw rows are pulled in
    ``batch_size`` keyset pages. When ``after_cursor`` is set
    (``(captured_at, id)``), scanning starts strictly after that
    already-seen cursor and does not reprocess the prefix. When
    ``apply`` and ``commit_batches`` are both true (the CLI
    ``--confirm`` path), each raw page is committed before the next
    page is loaded. Dry-run (``apply=False``) never commits; the
    caller should roll back. Existing tests can keep
    ``commit_batches=False`` so writes stay in the test session.
    ``upserted`` still counts each eligible raw row even when the
    existing stub already matches and no UPDATE is issued.
    """
    from tts_erp_v2.jobs.tiktok.shipment_stubs import extract_shipment_stub

    if batch_size < 1:
        raise ValueError("batch_size must be >= 1")

    counts: dict[str, int] = {
        "raw_scanned": 0,
        "upserted": 0,
        "skipped_no_tracking": 0,
        "skipped_no_sales_order": 0,
        "skipped_ambiguous_shop": 0,
        "raw_value_mismatches": 0,
        "remaining_with_tn_no_shipment": 0,
    }

    sales_by_order_id = _preload_sales_order_index(session)
    _emit(f"[backfill] preloaded sales_orders={sum(len(v) for v in sales_by_order_id.values())}")
    if after_cursor is not None:
        after_captured_at, after_id = after_cursor
        _emit(
            "[backfill] resume after "
            f"captured_at={format_cursor_captured_at(after_captured_at)} "
            f"id={int(after_id)}"
        )

    # Latest extract per (shop_pk, order_id): order_pk + stub fields only,
    # never the raw payload, for the post-pass comparison. Resume only
    # records orders seen in the scanned suffix.
    latest_by_order: dict[tuple[int, str], dict[str, Any]] = {}

    cursor: tuple[Any, int] | None = after_cursor
    batches = 0
    while True:
        rows = _fetch_raw_batch(session, batch_size=batch_size, cursor=cursor)
        if not rows:
            break
        batches += 1
        cursor = (rows[-1].captured_at, int(rows[-1].id))
        pending: list[tuple[int, dict[str, Any], int]] = []
        for raw_id, payload, _captured_at in rows:
            counts["raw_scanned"] += 1
            fields = extract_shipment_stub(_order_payload(payload))
            if fields is None:
                counts["skipped_no_tracking"] += 1
                continue
            matches = sales_by_order_id.get(fields["order_id"], [])
            if not matches:
                counts["skipped_no_sales_order"] += 1
                continue
            shops = {shop_pk for _sales_id, shop_pk in matches}
            if len(shops) != 1 or len(matches) != 1:
                counts["skipped_ambiguous_shop"] += 1
                continue
            sales_order_id, shop_pk = matches[0]
            latest_by_order[(shop_pk, fields["order_id"])] = {
                "order_pk": sales_order_id,
                **fields,
            }
            pending.append((sales_order_id, fields, int(raw_id)))
            counts["upserted"] += 1
        if apply:
            _apply_pending_stubs(session, pending, batch_size=batch_size)
        # Drop the page (payloads) and any Shipment instances loaded above.
        rows = []
        pending = []
        if apply and commit_batches:
            session.commit()
        session.expunge_all()
        _emit_progress(counts, batches=batches)

    if batches == 0:
        _emit_progress(counts, batches=0)

    compare_keys = [
        (int(item["order_pk"]), str(item["external_package_id"]))
        for item in latest_by_order.values()
    ]
    shipments = _load_shipments_by_keys(session, compare_keys, batch_size=batch_size)
    for item in latest_by_order.values():
        shipment = shipments.get((int(item["order_pk"]), str(item["external_package_id"])))
        if shipment is None:
            counts["remaining_with_tn_no_shipment"] += 1
            continue
        tracking_number, provider_id, provider_name = shipment
        if (
            tracking_number != item["tracking_number"]
            or provider_id != item["provider_id"]
            or provider_name != item["provider_name"]
        ):
            counts["raw_value_mismatches"] += 1

    return counts


def _emit_config(dbname: str, *, raw_batch_size: bool = True) -> None:
    _emit("[config] tip: run with python -u so progress is unbuffered")
    _emit(f"[config] database name = {dbname!r}")
    _emit(
        "[config] prod-shaped = "
        + ("yes (refuse unless ALLOW_PROD_DESTRUCTIVE=1)" if is_prod_shaped_dbname(dbname) else "no")
    )
    if raw_batch_size:
        _emit(f"[config] raw batch size = {RAW_BATCH_SIZE}")


def _print_cursor_after_n(n: int) -> int:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    if n < 1:
        raise SystemExit("--print-cursor-after-n must be >= 1")

    db_url = resolve_db_url()
    dbname = dbname_from_url(db_url)
    _emit_config(dbname, raw_batch_size=False)
    _emit(f"[cursor] locating orders/search row n={n} (captured_at, id only)")

    engine = create_engine(_normalize_sqlalchemy_url(db_url))
    try:
        with Session(engine) as session:
            cursor = fetch_raw_cursor_after_n(session, n)
            session.rollback()
    finally:
        engine.dispose()

    if cursor is None:
        _emit(f"[cursor] no orders/search raw row at n={n}")
        return 1
    captured_at, raw_id = cursor
    captured_text = format_cursor_captured_at(captured_at)
    _emit(f"[cursor] n={n} captured_at={captured_text} id={raw_id}")
    _emit(
        "[cursor] resume with "
        f"--after-captured-at {captured_text} --after-id {raw_id} "
        "(exclusive; skips the first n rows)"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Backfill fulfillment.shipments stubs from "
            "/order/202309/orders/search raw JSON. Dry-run is the default. "
            "Run with python -u so progress is flushed on a pipe."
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
    parser.add_argument(
        "--print-cursor-after-n",
        type=int,
        metavar="N",
        help=(
            "Read-only: print the (captured_at, id) of the Nth "
            "orders/search raw row in keyset order, then exit. No "
            "payloads, no writes. Use N=51000 to resume after the "
            "interrupted production --confirm."
        ),
    )
    parser.add_argument(
        "--after-captured-at",
        help=(
            "Resume after this captured_at (ISO-8601, from "
            "--print-cursor-after-n). Must be paired with --after-id. "
            "The cursor is exclusive."
        ),
    )
    parser.add_argument(
        "--after-id",
        type=int,
        help=(
            "Resume after this raw id, paired with --after-captured-at. "
            "The cursor is exclusive."
        ),
    )
    args = parser.parse_args(argv)
    if args.print_cursor_after_n is not None:
        if args.confirm or args.dry_run or args.after_captured_at is not None or args.after_id is not None:
            parser.error(
                "--print-cursor-after-n cannot be combined with "
                "--confirm, --dry-run, --after-captured-at, or --after-id"
            )
        return _print_cursor_after_n(args.print_cursor_after_n)
    if (args.after_captured_at is None) ^ (args.after_id is None):
        parser.error("--after-captured-at and --after-id must be provided together")
    if args.confirm and args.dry_run:
        parser.error("--confirm and --dry-run are mutually exclusive")
    if not args.confirm:
        args.dry_run = True

    after_cursor: tuple[Any, int] | None = None
    if args.after_captured_at is not None and args.after_id is not None:
        after_cursor = (parse_cursor_captured_at(args.after_captured_at), int(args.after_id))

    db_url = resolve_db_url()
    dbname = dbname_from_url(db_url)
    _emit_config(dbname)
    if after_cursor is not None:
        _emit(
            "[config] resume after "
            f"captured_at={format_cursor_captured_at(after_cursor[0])} "
            f"id={after_cursor[1]}"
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
            counts = run_backfill(
                session,
                apply=not args.dry_run,
                commit_batches=not args.dry_run,
                after_cursor=after_cursor,
            )
            if args.dry_run:
                session.rollback()
                _emit("[dry-run] no writes committed")
            else:
                _emit("[done] committed")
        _emit(
            "[backfill] "
            + " ".join(f"{key}={value}" for key, value in counts.items())
        )
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
