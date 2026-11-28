"""tiktok.logistics — tracking events for shipped orders.

Verified live on 2026-08-30 against the production shop:

* TikTok 202309 has **no** ``/order/202309/orders/shipments`` list
  endpoint — that path returns ``UpstreamHttpError: Invalid path``.
  The legacy endpoint that works is ``GET /fulfillment/202309/orders/
  {order_id}/tracking`` → ``{ code, data: { tracking: [ {action_code,
  description, update_time_millis} ] } }``.
* The orders-search payload already carries ``tracking_number`` /
  ``shipping_provider_id`` / ``packages``, so this job sources its
  targets from ``integration.raw_records`` (the raw orders payloads)
  instead of a non-existent shipments list.

Data flow
---------
1. Prioritize shipped orders without a shipment, then select recent
   ``integration.raw_records`` with a ``tracking_number`` whose order is
   not already in a terminal logistics state.
2. For each candidate: ``GET /fulfillment/202309/orders/{id}/tracking``.
3. Upsert ``fulfillment.shipments`` (one row per package) and
   ``fulfillment.tracking_events`` (one row per event; most-recent wins
   via the unique ``(shipment_id, external_event_key)`` constraint).
4. Advance the cursor watermark to the max ``update_time_millis`` seen.

Timestamps
----------
TikTok tracking events use **epoch milliseconds** (``update_time_millis``);
we convert at the boundary to UTC ``datetime`` for storage (V3 §14).
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from tts_erp_v2.db.models import (
    ChannelAccount,
    RawRecord,
    SalesOrder,
    Shipment,
    SyncIssue,
    TrackingEvent,
)
from tts_erp_v2.jobs.tiktok.shipment_stubs import extract_shipment_stub
from tts_erp_v2.sync_worker.job_runner import JobResult

JOB_NAME = "tiktok.logistics"

#: Confirmed live 2026-08-30: this path returns code 0 + data.tracking.
#: The old ``/fulfillment/202309/tracking/{tracking_number}`` shape 404s.
TRACKING_ENDPOINT_TEMPLATE = "/fulfillment/202309/orders/{order_id}/tracking"

#: Raw orders payloads carry tracking info; we source targets there.
ORDERS_ENDPOINT = "/order/202309/orders/search"

#: Terminal logistics states — tracking never changes after these.
FINAL_STATUSES: tuple[str, ...] = ("DELIVERED", "RETURNED_TO_SELLER")

#: Same cap as the legacy cron's LOGISTICS_TARGET_LIMIT.
TARGET_LIMIT = 300

#: Selection source switch. Default stays on the raw_records main path
#: so production does not flip until backfill is complete.
#: off = old path; shadow = compute both, execute old, write a report;
#: on = shipments main path (plus the original backfill fallback).
TARGET_SOURCE_ENV = "TTS_ERP_LOGISTICS_TARGET_SOURCE"
TARGET_SOURCE_MODES = ("off", "shadow", "on")
SHADOW_REPORT_ENV = "TTS_ERP_LOGISTICS_SHADOW_REPORT"

logger = logging.getLogger(__name__)
_last_shadow_report: dict[str, Any] | None = None

ProxyCall = Callable[..., dict]

#: Fetch this many raw rows before deduplicating by order id — the
#: orders job re-captures the same orders every tick, so the newest
#: ``limit`` rows contain many copies of the same payload.
_DEDUPE_OVERFETCH = 4


class UpstreamJobError(RuntimeError):
    pass


class ParseError(ValueError):
    pass


def _epoch_ms_to_utc(ms: int | None) -> datetime | None:
    if ms is None or ms <= 0:
        return None
    try:
        return datetime.fromtimestamp(int(ms) / 1000.0, tz=UTC)
    except (TypeError, ValueError, OverflowError):
        return None


def _safe_int(value: Any, default: int = 0) -> int:
    """Coerce to int without raising; ``None``/garbage → ``default``."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_event(raw: dict) -> dict:
    """Normalise one tracking event: {action_code, description,
    update_time_millis}. The event key is the description (TikTok sends
    no stable event id)."""
    ekey = raw.get("event_key") or raw.get("id") or raw.get("description")
    if not ekey:
        raise ParseError("event_key missing")
    return {
        "external_event_key": str(ekey),
        "action_code": raw.get("action_code"),
        "event_at": _epoch_ms_to_utc(raw.get("update_time_millis")),
        "description": raw.get("description"),
        "location": raw.get("location"),
    }


def _resolve_order_id(session: Session, account_id: int, order_id: str) -> int | None:
    return session.execute(
        select(SalesOrder.id).where(
            SalesOrder.shop_pk == account_id,
            SalesOrder.order_id == order_id,
        )
    ).scalar_one_or_none()


def _upsert_shipment(
    session: Session, *, order_pk: int, fields: dict, raw_record_id: int
) -> int:
    now = datetime.now(tz=UTC)
    insert_values = {
        "order_pk": order_pk,
        **{k: v for k, v in fields.items() if k != "order_id"},
        "raw_record_id": raw_record_id,
        "updated_at": now,
    }
    update_cols = {k: insert_values[k] for k in fields if k != "order_id"}
    update_cols["raw_record_id"] = raw_record_id
    # Official/prod schema also has trg_fulfillment_shipments_touch, but
    # create_all test DBs may not. Always stamp updated_at so "oldest
    # update first" selection cannot starve newer orders.
    update_cols["updated_at"] = now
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


def _upsert_event(session: Session, *, shipment_id: int, fields: dict) -> None:
    session.execute(
        pg_insert(TrackingEvent)
        .values(
            shipment_id=shipment_id,
            **fields,
        )
        .on_conflict_do_update(
            index_elements=["shipment_id", "external_event_key"],
            set_={k: fields[k] for k in fields if k != "external_event_key"},
        )
    )


def resolve_target_source_mode(mode: str | None = None) -> str:
    """Return off|shadow|on; unknown values fall back to off."""
    raw = os.environ.get(TARGET_SOURCE_ENV, "off") if mode is None else mode
    value = (raw or "off").strip().lower()
    if value not in TARGET_SOURCE_MODES:
        logger.warning(
            "invalid %s=%r; falling back to off", TARGET_SOURCE_ENV, raw
        )
        return "off"
    return value


def get_last_shadow_report() -> dict[str, Any] | None:
    return _last_shadow_report


def compare_tracking_targets(
    old: list[dict[str, Any]], new: list[dict[str, Any]]
) -> dict[str, Any]:
    """Contrast old vs new target lists (set membership and order)."""
    old_ids = [t["order_id"] for t in old]
    new_ids = [t["order_id"] for t in new]
    old_set, new_set = set(old_ids), set(new_ids)
    only_in_old = [oid for oid in old_ids if oid not in new_set]
    only_in_new = [oid for oid in new_ids if oid not in old_set]
    common_old_order = [oid for oid in old_ids if oid in new_set]
    common_new_order = [oid for oid in new_ids if oid in old_set]
    return {
        "old_order_ids": old_ids,
        "new_order_ids": new_ids,
        "only_in_old": only_in_old,
        "only_in_new": only_in_new,
        "common_old_order": common_old_order,
        "common_new_order": common_new_order,
        "order_differs": common_old_order != common_new_order,
        "notes": [
            "old main path: integration.raw_records ordered by captured_at desc, after backfill priority",
            "new main path: this shop's sales_orders + non-terminal shipments with a tracking number, ordered by shipments.updated_at asc",
            "the original backfill subpath (shipped sales_orders with a TN and no shipment row) is kept in both",
            "only_in_old is expected for raw rows with no sales_order yet, or with a TN but no shipment stub (and not eligible for the backfill slice)",
            "only_in_new is expected for historical non-terminal shipments that have fallen outside the recent raw_records window",
            "sort differences are expected: captured_at desc vs shipment.updated_at asc (oldest update first)",
        ],
    }


def _write_shadow_report(report: dict[str, Any], path: str | None = None) -> None:
    global _last_shadow_report
    _last_shadow_report = report
    logger.info("tiktok.logistics target-source shadow report: %s", json.dumps(report, ensure_ascii=False))
    dest = path if path is not None else os.environ.get(SHADOW_REPORT_ENV, "").strip()
    if not dest:
        return
    out = Path(dest)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _target_from_raw_row(
    oid: Any,
    tracking: Any,
    packages: Any,
    provider_id: Any,
    provider_name: Any,
) -> dict[str, Any] | None:
    return extract_shipment_stub(
        {
            "id": oid,
            "tracking_number": tracking,
            "packages": packages,
            "shipping_provider_id": provider_id,
            "shipping_provider_name": provider_name,
        }
    )


def _merge_targets(*groups: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    targets: list[dict[str, Any]] = []
    seen: set[str] = set()
    for group in groups:
        for target in group:
            oid = target.get("order_id")
            if not oid:
                continue
            oid = str(oid)
            if oid in seen:
                continue
            seen.add(oid)
            # extract_shipment_stub includes order_id; keep the logistics shape.
            targets.append(
                {
                    "order_id": oid,
                    "tracking_number": target["tracking_number"],
                    "external_package_id": target["external_package_id"],
                    "provider_id": target.get("provider_id"),
                    "provider_name": target.get("provider_name"),
                }
            )
            if len(targets) >= limit:
                return targets
    return targets


def _select_tracking_targets_backfill(
    session: Session, *, account_id: int, limit: int
) -> list[dict[str, Any]]:
    """Shipped sales_orders that still have no shipment row.

    Kept as a safety net after the write path / one-off backfill land
    stubs, matching the original subpath (canonical raw_record JSON).
    """
    payload = RawRecord.payload
    backfill_limit = min(limit, 100)
    rows = session.execute(
        select(
            SalesOrder.order_id,
            payload["tracking_number"].astext,
            payload["packages"],
            payload["shipping_provider_id"].astext,
            payload["shipping_provider_name"].astext,
        )
        .join(RawRecord, RawRecord.id == SalesOrder.raw_record_id)
        .where(SalesOrder.shop_pk == account_id)
        .where(SalesOrder.shipped_at.is_not(None))
        .where(payload["tracking_number"].astext.is_not(None))
        .where(~select(Shipment.id).where(Shipment.order_pk == SalesOrder.id).exists())
        .order_by(SalesOrder.id)
        .limit(backfill_limit)
    ).all()
    targets: list[dict[str, Any]] = []
    for row in rows:
        target = _target_from_raw_row(*row)
        if target is not None:
            targets.append(target)
    return targets


def _select_tracking_targets_from_raw(
    session: Session, *, account_id: int, limit: int
) -> list[dict[str, Any]]:
    """Original main path: recent orders/search raw_records with a TN."""
    terminal_orders = (
        select(SalesOrder.order_id)
        .join(Shipment, Shipment.order_pk == SalesOrder.id)
        .where(Shipment.status.in_(FINAL_STATUSES))
    )
    own_order = (
        select(SalesOrder.id)
        .where(SalesOrder.order_id == RawRecord.payload["id"].astext)
        .where(SalesOrder.shop_pk == account_id)
        .exists()
    )
    foreign_order = (
        select(SalesOrder.id)
        .where(SalesOrder.order_id == RawRecord.payload["id"].astext)
        .where(SalesOrder.shop_pk != account_id)
        .exists()
    )
    overfetch = max(limit, limit * _DEDUPE_OVERFETCH)
    # Project only the tracking fields. Loading the RawRecord entity pulls
    # the whole order JSON (line items, addresses, payment) into the
    # identity map every 10 minutes and the long-lived worker never
    # returns that heap to the OS.
    payload = RawRecord.payload
    rows = session.execute(
        select(
            func.coalesce(payload["id"].astext, payload["order_id"].astext),
            payload["tracking_number"].astext,
            payload["packages"],
            payload["shipping_provider_id"].astext,
            payload["shipping_provider_name"].astext,
        )
        .where(RawRecord.endpoint == ORDERS_ENDPOINT)
        .where(payload["id"].astext.not_in(terminal_orders))
        # Keep the order if it is ours or known to nobody yet (genuine
        # "orders job hasn't synced it" signal); drop it only when it
        # belongs exclusively to a different shop.
        .where((~foreign_order) | own_order)
        .order_by(RawRecord.captured_at.desc(), RawRecord.id.desc())
        .limit(overfetch)
    ).all()
    targets: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        target = _target_from_raw_row(*row)
        if target is None:
            continue
        oid = target["order_id"]
        if oid in seen:
            continue
        seen.add(oid)
        targets.append(target)
        if len(targets) >= limit:
            break
    return targets


def _select_tracking_targets_from_shipments(
    session: Session, *, account_id: int, limit: int
) -> list[dict[str, Any]]:
    """New main path: this shop's non-terminal shipments that have a TN."""
    rows = session.execute(
        select(
            SalesOrder.order_id,
            Shipment.tracking_number,
            Shipment.external_package_id,
            Shipment.provider_id,
            Shipment.provider_name,
        )
        .join(Shipment, Shipment.order_pk == SalesOrder.id)
        .where(SalesOrder.shop_pk == account_id)
        .where(Shipment.tracking_number.is_not(None))
        .where(Shipment.tracking_number != "")
        .where(
            or_(
                Shipment.status.is_(None),
                Shipment.status.notin_(FINAL_STATUSES),
            )
        )
        .order_by(Shipment.updated_at.asc(), Shipment.id.asc())
        .limit(limit)
    ).all()
    return [
        {
            "order_id": str(oid),
            "tracking_number": tracking,
            "external_package_id": external_package_id,
            "provider_id": provider_id,
            "provider_name": provider_name,
        }
        for oid, tracking, external_package_id, provider_id, provider_name in rows
        if oid and tracking
    ]


def _select_tracking_targets(
    session: Session,
    *,
    account_id: int,
    limit: int = TARGET_LIMIT,
    mode: str | None = None,
    shadow_report_path: str | None = None,
) -> list[dict]:
    """Select this shop's orders that need a tracking refresh.

    Default (``TTS_ERP_LOGISTICS_TARGET_SOURCE=off``) keeps the original
    main path: ``integration.raw_records`` orders/search payloads that
    carry ``tracking_number`` / ``shipping_provider_id`` / ``packages``.
    Canonical order raw records without a shipment still get first
    priority (the backfill subpath), including historical orders
    outside the recent raw-record window. Orders already in a terminal
    logistics state are excluded (their tracking never changes).

    When the switch is ``on``, the main path reads this shop's
    ``commerce.sales_orders`` plus non-terminal ``fulfillment.shipments``
    that have a tracking number (scoped by ``shop_pk``; no raw scan).
    The original backfill subpath is retained as a fallback. ``shadow``
    computes both lists, writes a comparison report, and still executes
    the old list.

    Two filters keep the *old* target list honest (2026-10-03 fix):

    * **Cross-shop pollution** — ``raw_records`` has NO shop/credential
      column (``_store_raw`` never sets it), so both shops' order
      payloads share the ``ORDERS_ENDPOINT`` key. Without filtering,
      every run resolved the OTHER shop's orders to ``None`` and
      recorded bogus ``UNKNOWN_ORDER`` issues (23 500 in 48 h — 100 %
      of them belong to a real shop). Orders that exist under a
      *different* ``shop_pk`` are now excluded up front; genuinely
      unknown orders (orders job lag) are kept so the signal survives.
    * **Duplicate suppression** — the orders job re-captures the same
      recent orders every tick, so the newest N raw rows contain many
      copies of one order. We over-fetch, keep the latest record per
      order id, and cap at ``limit`` distinct orders.
    """
    chosen = resolve_target_source_mode(mode)
    backfill = _select_tracking_targets_backfill(
        session, account_id=account_id, limit=limit
    )
    if chosen == "on":
        # Do not scan the raw_records main path; that was the performance
        # goal. The original backfill subpath stays as a fallback.
        new_main = _select_tracking_targets_from_shipments(
            session, account_id=account_id, limit=limit
        )
        return _merge_targets(backfill, new_main, limit=limit)

    old_main = _select_tracking_targets_from_raw(
        session, account_id=account_id, limit=limit
    )
    old_targets = _merge_targets(backfill, old_main, limit=limit)
    if chosen == "off":
        return old_targets

    # shadow: compute both, report, still execute the old list.
    new_main = _select_tracking_targets_from_shipments(
        session, account_id=account_id, limit=limit
    )
    new_targets = _merge_targets(backfill, new_main, limit=limit)
    _write_shadow_report(
        compare_tracking_targets(old_targets, new_targets),
        path=shadow_report_path,
    )
    return old_targets


def _classify_status(action_codes: list[int | None]) -> str | None:
    """Derive a shipment status from the tracking event action codes.

    Mirrors the legacy classification in tts_erp.py (5-digit action codes
    only; 6-digit special codes like 110101/cancel are ignored).
    """
    codes = [c for c in action_codes if isinstance(c, int) and 10000 <= c <= 99999]
    if not codes:
        return None
    if 50101 in codes:
        return "DELIVERED"
    if 80101 in codes:
        return "RETURNED_TO_SELLER"
    if any(70000 <= c <= 79999 for c in codes):
        return "DELIVERY_FAILED"
    if any(38301 <= c <= 39999 for c in codes) or any(
        40000 <= c <= 49999 for c in codes
    ):
        return "ARRIVED_DEST"
    if any(34301 <= c <= 38299 for c in codes):
        return "CROSS_BORDER"
    if any(30201 <= c <= 34299 for c in codes):
        return "IN_ORIGIN"
    if 20101 in codes:
        return "AWAITING_PICKUP"
    return "PRE_PICKUP"


def run(
    session: Session,
    *,
    proxy_call: ProxyCall,
    shop_id: str,
    page_size: int = 100,
    scope: str | None = None,
    fetch_events: bool = True,
) -> JobResult:
    """Sync tracking events for shipped orders of one shop.

    Args:
        session: SQLAlchemy session (the helper commits it).
        proxy_call: callable doing signed GET + token injection.
        shop_id: TikTok shop id (shop_id).
        page_size: cap on how many orders to process this tick
            (mapped to TARGET_LIMIT).
        scope: cursor scope (defaults to ``shop_id``).
        fetch_events: when False, only upsert the shipment rows from the
            order payload without calling the tracking endpoint.

    Returns:
        :class:`JobResult` with rows_total / rows_inserted / rows_failed
        and the max event watermark (epoch ms).
    """
    from tts_erp_v2.sync_worker import watermarks

    cursor_scope = scope or shop_id
    with session.begin():
        account = session.execute(
            select(ChannelAccount).where(
                ChannelAccount.platform == "tiktok",
                ChannelAccount.shop_id == shop_id,
            )
        ).scalar_one_or_none()
        if account is None:
            raise UpstreamJobError(f"shops row missing for tiktok shop_id={shop_id!r}")
        account_id = account.id

        watermark_ms = watermarks.get_cursor(
            session, job_name=JOB_NAME, scope=cursor_scope
        )
        limit = page_size if page_size and page_size > 0 else TARGET_LIMIT
        targets = _select_tracking_targets(session, account_id=account_id, limit=limit)

    total = 0
    inserted = 0
    failed = 0
    events_written = 0
    max_update_ms: int | None = None

    # Phase 1: short target reads, then transaction-free HTTP. Phase 2 writes
    # one complete shipment/events unit at a time, with no network row locks.
    plan: list[tuple[int, dict, list[dict]]] = []
    for target in targets:
        total += 1
        oid = target["order_id"]
        with session.begin():
            so_id = _resolve_order_id(session, account_id, oid)
        if so_id is None:
            with session.begin():
                session.add(
                    SyncIssue(
                        job_name=JOB_NAME,
                        issue_type="UNKNOWN_ORDER",
                        external_id=target["external_package_id"],
                        details={"order_id": oid},
                    )
                )
            failed += 1
            continue

        raw_tracking: list[dict] = []
        if fetch_events:
            try:
                resp = proxy_call(
                    "GET",
                    TRACKING_ENDPOINT_TEMPLATE.format(order_id=oid),
                    body=None,
                )
                if resp.get("code") == 0:
                    raw_tracking = (resp.get("data") or {}).get("tracking") or []
                else:
                    failed += 1
                    with session.begin():
                        session.add(
                            SyncIssue(
                                job_name=JOB_NAME,
                                issue_type="UPSTREAM_NONZERO",
                                external_id=target["external_package_id"],
                                details={
                                    "error": f"code={resp.get('code')} "
                                    f"msg={resp.get('message')!r}",
                                    "section": "tracking",
                                },
                            )
                        )
                    continue
            except UpstreamJobError as e:
                with session.begin():
                    session.add(
                        SyncIssue(
                            job_name=JOB_NAME,
                            issue_type="UPSTREAM_NONZERO",
                            external_id=target["external_package_id"],
                            details={"error": str(e), "section": "tracking"},
                        )
                    )
                failed += 1
                continue
        plan.append((so_id, target, raw_tracking))

    # Phase 2 — write burst in deterministic order: ascending
    # sales_orders.id means any two concurrent runs (scheduler tick vs
    # operator "run now", or two shops' fan-out) acquire FK/row locks in
    # the SAME order, which removes the AB-BA cycle behind the deadlock.
    plan.sort(key=lambda item: item[0])

    for so_id, target, raw_tracking in plan:
        with session.begin():
            oid = target["order_id"]
            event_times_ms: list[int] = []
            action_codes: list[int | None] = []

            raw_row = RawRecord(
                endpoint=TRACKING_ENDPOINT_TEMPLATE.format(order_id=oid),
                external_id=target["external_package_id"],
                payload=raw_tracking,
            )
            session.add(raw_row)
            session.flush()

            s_fields = {
                "external_package_id": target["external_package_id"],
                "order_id": oid,
                "tracking_number": target["tracking_number"],
                "provider_id": target["provider_id"],
                "provider_name": target["provider_name"],
                "status": None,
                "shipped_at": None,
                "delivered_at": None,
            }
            shipment_id = _upsert_shipment(
                session,
                order_pk=so_id,
                fields=s_fields,
                raw_record_id=raw_row.id,
            )

            for raw_e in raw_tracking:
                try:
                    e_fields = _parse_event(raw_e)
                except ParseError as e:
                    failed += 1
                    session.add(
                        SyncIssue(
                            job_name=JOB_NAME,
                            issue_type="PARSE_ERROR",
                            external_id=f"{target['external_package_id']}:<event>",
                            details={"error": str(e), "section": "tracking_events"},
                        )
                    )
                    continue
                _upsert_event(session, shipment_id=shipment_id, fields=e_fields)
                events_written += 1
                action_codes.append(e_fields.get("action_code"))
                if e_fields.get("event_at") is not None:
                    event_times_ms.append(
                        _safe_int(e_fields["event_at"].timestamp() * 1000)
                    )

            # Derive + persist the shipment status from the events we just
            # wrote (most-recent-event semantics are covered by the upsert).
            status = _classify_status(action_codes)
            if status is not None:
                now = datetime.now(tz=UTC)
                session.execute(
                    pg_insert(Shipment)
                    .values(
                        order_pk=so_id,
                        external_package_id=target["external_package_id"],
                        status=status,
                        updated_at=now,
                    )
                    .on_conflict_do_update(
                        index_elements=["order_pk", "external_package_id"],
                        set_={"status": status, "updated_at": now},
                    )
                )

            inserted += 1
            for ms in event_times_ms:
                if max_update_ms is None or ms > max_update_ms:
                    max_update_ms = ms

    new_cursor_ms: int | None = None
    with session.begin():
        if (
            not failed
            and max_update_ms is not None
            and (watermark_ms is None or max_update_ms > _safe_int(watermark_ms))
        ):
            watermarks.set_cursor(
                session,
                job_name=JOB_NAME,
                scope=cursor_scope,
                cursor_epoch_ms=max_update_ms,
            )
            new_cursor_ms = max_update_ms

    return JobResult(
        rows_total=total,
        rows_inserted=inserted,
        rows_failed=failed,
        cursor=new_cursor_ms,
    )


__all__ = [
    "FINAL_STATUSES",
    "JOB_NAME",
    "SHADOW_REPORT_ENV",
    "TARGET_LIMIT",
    "TARGET_SOURCE_ENV",
    "TARGET_SOURCE_MODES",
    "TRACKING_ENDPOINT_TEMPLATE",
    "ParseError",
    "ProxyCall",
    "UpstreamJobError",
    "compare_tracking_targets",
    "get_last_shadow_report",
    "resolve_target_source_mode",
    "run",
]
