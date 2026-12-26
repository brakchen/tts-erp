"""作业入口：妙手采购订单与 TikTok 订单关联的增量／全量同步。"""

from __future__ import annotations

import math
import ssl
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol
from urllib.error import URLError

from sqlalchemy.orm import Session

from tts_erp_v2.jobs.miaoshou._common import (
    miaoshou_client_factory,
    resolve_miaoshou_context,
)
from tts_erp_v2.jobs.runner import finish_job, run_job
from tts_erp_v2.proxy.errors import TransientProxyError
from tts_erp_v2.proxy.miaoshou.client import MiaoshouApiError
from tts_erp_v2.proxy.miaoshou.retry import (
    MiaoshouRetryExhausted,
    call_with_retry,
    is_retryable_miaoshou_error,
    raise_if_rate_limited_response,
)

from ._constants import (
    _CNY_PURCHASE_PLATFORMS,
    _EARLIEST_DATE,
    _MIAOSHOU_TZ,
    _RANGE_TYPE,
    ENDPOINT,
    FULL_MARKER_RESOURCE,
    JOB_NAME,
    MAX_PAGES,
    MAX_WINDOW_PAGES,
    PAGE_SIZE,
    RESOURCE,
    SEARCH_PATH,
    WINDOW_RESTARTS,
    log,
)
from ._persist import (
    _clean_text,
    _extract_pairs,
    _fingerprint,
    _load_cursors,
    _parse_purchase_time,
    _redact_secrets,
    _save_cursor,
    _schema_ready,
    persist_order,
    reconcile_order_links,
)


class _MiaoshouClientProto(Protocol):
    def _call_erp(
        self,
        *,
        path: str,
        body: dict | None = None,
        query: dict | None = None,
        extra_headers: dict | None = None,
    ) -> dict[str, Any]: ...


class _WindowChanged(RuntimeError):
    """The upstream purchase-order set changed while a window was paged."""


def _retryable(error: BaseException) -> bool:
    return (
        is_retryable_miaoshou_error(error)
        or isinstance(error, (URLError, TimeoutError, ssl.SSLEOFError, BrokenPipeError))
        or (
            isinstance(error, MiaoshouApiError)
            and error.code in (429, 500, 502, 503, 504)
        )
    )


def _parse_total(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str):
        stripped = value.strip()
        if 1 <= len(stripped) <= 20 and stripped.isascii() and stripped.isdecimal():
            return int(stripped)
    return None


def _parse_positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str):
        stripped = value.strip()
        if 1 <= len(stripped) <= 10 and stripped.isascii() and stripped.isdecimal():
            return int(stripped)
    return None


def _validate_order(row: dict[str, Any]) -> None:
    purchase_platform = _clean_text(row.get("purchasePlatformName"))
    if purchase_platform not in _CNY_PURCHASE_PLATFORMS:
        return
    items = row.get("purchaseItems")
    if items is not None and (
        not isinstance(items, list) or any(not isinstance(item, dict) for item in items)
    ):
        raise RuntimeError("invalid purchase record purchaseItems")
    packages = row.get("opOrderPackageList")
    if packages is None:
        return
    if not isinstance(packages, list) or any(
        not isinstance(package, dict) for package in packages
    ):
        raise RuntimeError("invalid purchase record opOrderPackageList")
    for package in packages:
        package_items = package.get("purchaseItems")
        if package_items is None:
            continue
        if not isinstance(package_items, list) or any(
            not isinstance(item, dict) for item in package_items
        ):
            raise RuntimeError("invalid linked package purchaseItems")


def _validate_page(
    payload: Any, *, page: int, start_date: date, stop_date: date
) -> tuple[list[dict[str, Any]], int]:
    if not isinstance(payload, dict) or payload.get("result") != "success":
        raise RuntimeError("invalid Miaoshou purchase API response")
    data = payload.get("data")
    if not isinstance(data, dict):
        # Response-contract failure; callers treat RuntimeError as upstream failure.
        raise RuntimeError("invalid Miaoshou purchase API response")  # noqa: TRY004
    batch = data.get("list")
    total = _parse_total(data.get("total"))
    raw_page = data.get("page")
    raw_page_size = data.get("pageSize")
    returned_page = page if raw_page is None else _parse_positive_int(raw_page)
    returned_page_size = (
        PAGE_SIZE if raw_page_size is None else _parse_positive_int(raw_page_size)
    )
    if (
        not isinstance(batch, list)
        or any(not isinstance(row, dict) for row in batch)
        or total is None
        or returned_page is None
        or returned_page_size is None
    ):
        raise RuntimeError("invalid purchase pagination metadata")
    if returned_page != page or returned_page_size != PAGE_SIZE:
        raise RuntimeError("invalid purchase pagination page metadata")
    for row in batch:
        _validate_order(row)
        purchase_at = _parse_purchase_time(row.get("gmtPurchaseOrderStart"))
        if (
            purchase_at is None
            or not start_date
            <= purchase_at.astimezone(_MIAOSHOU_TZ).date()
            <= stop_date
        ):
            raise RuntimeError("Miaoshou purchase range filter was ignored")
    return batch, total


def _is_transient_error(error: BaseException) -> bool:
    if isinstance(error, TransientProxyError):
        return True
    if isinstance(error, (URLError, TimeoutError, ssl.SSLEOFError, BrokenPipeError)):
        return True
    return isinstance(error, MiaoshouApiError) and error.code in (
        0,
        429,
        500,
        502,
        503,
        504,
        "fail",
    )


def _call_page(
    client: _MiaoshouClientProto,
    *,
    page: int,
    body: dict[str, Any],
    max_retries: int,
) -> Any:
    def _call() -> Any:
        payload = client._call_erp(path=SEARCH_PATH, body=body)
        if isinstance(payload, dict):
            raise_if_rate_limited_response(payload)
        return payload

    try:
        return call_with_retry(_call, is_retryable=_retryable, max_retries=max_retries)
    except MiaoshouRetryExhausted:
        raise
    except (
        MiaoshouApiError,
        TransientProxyError,
        URLError,
        TimeoutError,
        ssl.SSLEOFError,
        BrokenPipeError,
    ) as exc:
        code = getattr(exc, "code", None)
        safe_code = code if isinstance(code, int) else type(exc).__name__
        message = f"Miaoshou purchase API failed on page {page}: {safe_code}"
        if _is_transient_error(exc):
            raise TransientProxyError(message) from None
        raise RuntimeError(message) from None


def _fetch_all_pages(
    client: _MiaoshouClientProto,
    *,
    start_date: date,
    stop_date: date,
    max_retries: int,
) -> tuple[list[dict[str, Any]], int, int]:
    pages_walked = 0
    root_advertised_total: int | None = None
    leaf_advertised_total = 0

    def scan_window(
        start: date, stop: date, *, is_root: bool
    ) -> dict[str, dict[str, Any]] | None:
        nonlocal pages_walked, root_advertised_total, leaf_advertised_total
        rows: dict[str, dict[str, Any]] = {}
        seen_pages: set[tuple[str, ...]] = set()
        total: int | None = None
        page_count = 1
        for page in range(1, MAX_PAGES + 1):
            body = {
                "page": page,
                "pageSize": PAGE_SIZE,
                "gmtRangeType": _RANGE_TYPE,
                "gmtRangeFrom": f"{start.isoformat()} 00:00:00",
                "gmtRangeTo": f"{stop.isoformat()} 23:59:59",
                "sortType": "gmtPurchaseOrderStartDesc",
            }
            payload = _call_page(client, page=page, body=body, max_retries=max_retries)
            pages_walked += 1
            batch, advertised = _validate_page(
                payload, page=page, start_date=start, stop_date=stop
            )
            if total is None:
                total = advertised
                if is_root and page == 1:
                    root_advertised_total = advertised
                page_count = max(1, math.ceil(total / PAGE_SIZE))
                if page_count > MAX_WINDOW_PAGES and start < stop:
                    return None
                if page_count > MAX_PAGES:
                    raise RuntimeError("purchase pagination exceeds safety cap")
            if total != advertised:
                raise _WindowChanged("purchase total changed during pagination")
            expected = min(PAGE_SIZE, total - (page - 1) * PAGE_SIZE)
            if len(batch) != expected:
                raise RuntimeError("purchase pagination incomplete")
            fingerprints = tuple(_fingerprint(_redact_secrets(row)) for row in batch)
            page_signature = tuple(sorted(fingerprints))
            if page_signature in seen_pages:
                raise _WindowChanged("purchase pagination repeated a page")
            seen_pages.add(page_signature)
            for fingerprint, row in zip(fingerprints, batch, strict=True):
                rows[fingerprint] = row
            if page == page_count:
                if len(rows) != total:
                    raise _WindowChanged("purchase pagination repeated records")
                leaf_advertised_total += total
                return rows
        raise RuntimeError("purchase pagination exceeds safety cap")

    def fetch_window(
        start: date, stop: date, *, is_root: bool = False
    ) -> dict[str, dict[str, Any]]:
        split = False
        for _ in range(WINDOW_RESTARTS + 1):
            try:
                rows = scan_window(start, stop, is_root=is_root)
            except _WindowChanged:
                split = True
                continue
            if rows is not None:
                return rows
            split = True
            break
        span_days = (stop - start).days
        if split and span_days > 0:
            middle = start + timedelta(days=span_days // 2)
            left = fetch_window(start, middle)
            right = fetch_window(middle + timedelta(days=1), stop)
            left.update(right)
            return left
        raise RuntimeError("purchase total changed during pagination")

    rows = fetch_window(start_date, stop_date, is_root=True)
    if (
        root_advertised_total is not None
        and root_advertised_total != leaf_advertised_total
    ):
        raise RuntimeError("purchase total changed across date windows")
    advertised = (
        root_advertised_total
        if root_advertised_total is not None
        else leaf_advertised_total
    )
    return list(rows.values()), pages_walked, advertised or len(rows)


def _cursor_date(value: str | None) -> date | None:
    if value is None:
        return None
    raw = value.strip()
    if len(raw) < 10:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _skipped_result(reason: str) -> dict[str, Any]:
    return {
        "skipped": True,
        "reason": reason,
        "full_reconcile": False,
        "pages_walked": 0,
        "orders_seen": 0,
        "links": 0,
        "links_created": 0,
        "links_updated": 0,
        "links_skipped_stale": 0,
        "links_deactivated": 0,
        "issues": 0,
    }


def sync_purchase_order_links(
    session: Session,
    *,
    client: _MiaoshouClientProto | None = None,
    external_account_id: str | None = None,
    max_retries: int = 3,
    full_reconcile: bool = False,
) -> dict[str, Any]:
    """Synchronize Miaoshou purchase-order ↔ TikTok-order links."""
    with run_job(session, job_name=JOB_NAME) as job:
        with session.begin():
            if not _schema_ready(session):
                reason = "miaoshou purchase_order_links migration not applied"
                finish_job(session, job, status="skipped", extra={"reason": reason})
                return _skipped_result(reason)
        context = resolve_miaoshou_context(session, license_id=external_account_id)
        if context is None:
            reason = "Miaoshou Open Platform credentials not configured"
            with session.begin():
                finish_job(session, job, status="skipped", extra={"reason": reason})
            return _skipped_result(reason)
        credential_id = int(context.credentials.id)
        if client is None:
            client = miaoshou_client_factory(context)

        today = datetime.now(_MIAOSHOU_TZ).date()
        with session.begin():
            cursors = _load_cursors(
                session,
                credential_id=credential_id,
                resources=(RESOURCE, FULL_MARKER_RESOURCE),
            )
        marker_date = _cursor_date(cursors.get(FULL_MARKER_RESOURCE))
        run_full = bool(full_reconcile) or marker_date != today
        if run_full:
            start_date = _EARLIEST_DATE
        else:
            cursor_date = _cursor_date(cursors.get(RESOURCE))
            if cursor_date is None:
                start_date = _EARLIEST_DATE
            else:
                start_date = max(_EARLIEST_DATE, cursor_date - timedelta(days=1))
        stop_date = today
        start_date = min(start_date, stop_date)

        run_observed_at = datetime.now(UTC)
        orders, pages_walked, advertised_total = _fetch_all_pages(
            client,
            start_date=start_date,
            stop_date=stop_date,
            max_retries=max_retries,
        )

        totals = {
            "links": 0,
            "links_created": 0,
            "links_updated": 0,
            "links_skipped_stale": 0,
            "issues": 0,
        }
        seen_pairs: dict[str, set[str]] = {}
        for order in orders:
            if not isinstance(order, dict):
                continue
            order_sn = _clean_text(order.get("purchaseOrderSn"))
            if order_sn is not None:
                purchase_platform = _clean_text(order.get("purchasePlatformName"))
                if purchase_platform in _CNY_PURCHASE_PLATFORMS:
                    seen_pairs.setdefault(order_sn, set()).update(
                        _extract_pairs(order).keys()
                    )
            with session.begin():
                counts = persist_order(
                    session,
                    order=order,
                    credential_id=credential_id,
                    captured_at=run_observed_at,
                    source_endpoint=ENDPOINT,
                )
            totals["links"] += counts["links"]
            totals["links_created"] += counts["links_created"]
            totals["links_updated"] += counts["links_updated"]
            totals["links_skipped_stale"] += counts["links_skipped_stale"]
            totals["issues"] += counts["issues"]

        links_deactivated = 0
        if run_full:
            for order_sn in sorted(seen_pairs):
                with session.begin():
                    links_deactivated += reconcile_order_links(
                        session,
                        purchase_order_sn=order_sn,
                        current_platform_order_sns=seen_pairs[order_sn],
                        observed_at=run_observed_at,
                    )

        with session.begin():
            _save_cursor(
                session,
                credential_id=credential_id,
                resource=RESOURCE,
                value=today.isoformat(),
            )
            if run_full:
                _save_cursor(
                    session,
                    credential_id=credential_id,
                    resource=FULL_MARKER_RESOURCE,
                    value=today.isoformat(),
                )

        job.rows_total = len(orders)
        job.rows_inserted = totals["links_created"]
        job.rows_updated = totals["links_updated"]
        job.rows_failed = totals["issues"]
        job.extra = {
            "full_reconcile": run_full,
            "pages_walked": pages_walked,
            "advertised_total": advertised_total,
            "range_from": start_date.isoformat(),
            "range_to": stop_date.isoformat(),
            "links": totals["links"],
            "links_created": totals["links_created"],
            "links_updated": totals["links_updated"],
            "links_skipped_stale": totals["links_skipped_stale"],
            "links_deactivated": links_deactivated,
            "issues": totals["issues"],
            "finished_at_iso": datetime.now(UTC).isoformat(),
        }
        log.info(
            "miaoshou.purchase_order_links synced full=%s orders=%d links=%d",
            run_full,
            len(orders),
            totals["links"],
        )
        return {
            "skipped": False,
            "reason": None,
            "full_reconcile": run_full,
            "pages_walked": pages_walked,
            "orders_seen": len(orders),
            "links": totals["links"],
            "links_created": totals["links_created"],
            "links_updated": totals["links_updated"],
            "links_skipped_stale": totals["links_skipped_stale"],
            "links_deactivated": links_deactivated,
            "issues": totals["issues"],
        }


__all__ = ["sync_purchase_order_links"]
