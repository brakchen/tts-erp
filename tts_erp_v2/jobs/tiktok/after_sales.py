"""tiktok.after_sales — returns + cancellations (the two case types).

Drives the ``after_sales.cases`` + ``after_sales.case_lines`` tables for
case_type='RETURN' and case_type='CANCEL'. Each upstream endpoint maps to
one case_type; we run them in a single job so they share the same
watermark cursor logic.

Cursor: epoch ms in ``integration.sync_cursors`` (scope=shop_id).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from tts_erp_v2.db.models import (
    Case,
    CaseLine,
    ChannelAccount,
    RawRecord,
    SalesOrder,
    SalesOrderLine,
)
from tts_erp_v2.jobs.raw_payload_hash import canonical_payload_hash
from tts_erp_v2.jobs.runner import record_sync_issue
from tts_erp_v2.sync_worker.job_runner import JobResult

log = logging.getLogger(__name__)

JOB_NAME = "tiktok.after_sales"
RETURNS_ENDPOINT = "/return_refund/202309/returns/search"
CANCELLATIONS_ENDPOINT = "/return_refund/202309/cancellations/search"
ProxyCall = Callable[..., dict]


class UpstreamJobError(RuntimeError):
    pass


class ParseError(ValueError):
    pass


def _epoch_seconds_to_utc(seconds: int | None):
    if seconds is None or seconds <= 0:
        return None
    try:
        return datetime.fromtimestamp(_safe_int(seconds), tz=UTC)
    except (TypeError, ValueError, OverflowError):
        return None


def _safe_int(value: Any, default: int = 0) -> int:
    """Coerce to int without raising; ``None``/garbage → ``default``."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# V3 §14.2（2026-09-28 修复）：永久失败的 sync_issue 自动 resolve。
# 后置理由：§14.1 改为只推成功 case 的 watermark 后，永久失败的
# case（订单永远不存在 / TikTok 永久缺字段）会卡在窗口内被无限
# 重试——API 调用白耗 + sync_issues 单条 dedup 表里挂着不增长但
# 永远 unresolved。上限：after_sales 每 15min 跑一次 → 14 天 = ~1344
# 次重试足够了（订单/退货同步通常 < 10min）；超过则标 permanent，
# 让 case 退出窗口，下次推进 watermark 时跳过。
_AUTO_RESOLVE_AFTER_DAYS = 14


def _to_decimal(v):
    if v is None or v == "":
        return None
    try:
        return Decimal(str(v))
    except Exception:  # noqa: BLE001
        return None


def _parse_case_refund(raw_refund: Any) -> tuple[Decimal | None, str | None]:
    """Extract (refund_amount, currency) from a case-level ``refund_amount`` blob.

    TikTok cancellation payloads put ``refund_amount`` at the *case* level
    (payload top-level key) with this shape::

        {"amount": "686850", "currency": "VND"}           # older API shape
        {"currency": "VND", "refund_total": "686850",     # newer API shape
         "refund_tax": "...", "refund_subtotal": "...",
         "refund_shipping_fee": "0"}

    We accept either ``amount`` (the documented field) or ``refund_total``
    (the production-observed field — TikTok is inconsistent) and pull
    ``currency`` from the same dict. A non-dict input (string, None,
    malformed list) yields (None, None) — callers handle that by leaving
    the column NULL. Strict typing defends against bad payloads;
    the audit (2026-08-31) saw a handful of cancel payloads where
    upstream returned ``"refund_amount": "0"`` as a bare string.
    """
    if not isinstance(raw_refund, dict):
        return None, None
    amount_raw = raw_refund.get("amount") or raw_refund.get("refund_total")
    currency = raw_refund.get("currency")
    return _to_decimal(amount_raw), currency if isinstance(currency, str) else None


def _resolve_case_line_key(raw_line: dict) -> tuple[str | None, str | None]:
    """Resolve (external_case_line_id, sales_order_line_key) from a raw line.

    Two return values:

    * ``external_case_line_id`` — the case-side identifier we store on
      ``after_sales.case_lines.external_case_line_id``. We prefer the
      case-side id (``cancel_line_item_id`` / ``return_line_item_id``)
      when present because it's unique per case and stable across
      re-syncs of the same payload. Falls back to the same key the
      order-side lookup uses.
    * ``sales_order_line_key`` — the value we pass to the
      ``sales_order_lines.external_line_id = ?`` lookup, OR ``None`` if
      the only available identifier is a ``sku_id`` (which requires the
      variant-snapshot path).

    The resolution chain mirrors the audit's specification:

      line_id → id → sku_id

    …plus the production-observed ``order_line_item_id`` (which is
    equivalent to ``line_id`` on the live TikTok API). When only
    ``sku_id`` is set, ``sales_order_line_key`` is ``None`` and the
    caller must resolve via ``external_variant_id_snapshot``.
    """
    case_side_id = raw_line.get("cancel_line_item_id") or raw_line.get(
        "return_line_item_id"
    )
    order_side_id = (
        raw_line.get("order_line_item_id")
        or raw_line.get("line_id")
        or raw_line.get("id")
    )
    sku_id = raw_line.get("sku_id")

    external_id = case_side_id or order_side_id or sku_id
    if external_id is None:
        return None, None
    if order_side_id is not None:
        # Order-side id resolves against sales_order_lines.external_line_id.
        return str(external_id), str(order_side_id)
    if sku_id is not None:
        # sku-only path: caller must do the variant-snapshot lookup.
        return str(external_id), None
    return str(external_id), None


def _walk_pages(proxy_call, *, endpoint: str, base_body: dict):
    """Walk every page of an after-sales endpoint, yielding items page by page.

    A generator, not a list builder: the caller consumes one page at a time,
    so the walk's memory cost is one page instead of the whole result set
    (the previous ``collected.extend(...)`` kept every item of every page
    alive until the walk ended).

    Raises :class:`UpstreamJobError` when the upstream keeps handing back a
    ``next_page_token`` we already walked: a pagination loop is an upstream
    defect and must fail loudly (one failed tick) instead of running forever.
    """
    from .pagination import Page, walk_pages

    items_seen = 0
    expected_total: int | None = None
    body = dict(base_body)

    def fetch(next_token: str | None) -> Page:
        nonlocal items_seen, expected_total
        page_body = dict(body)
        if next_token:
            page_body["next_page_token"] = next_token
        resp = proxy_call("POST", endpoint, body=page_body)
        code = resp.get("code", -1)
        if code != 0:
            raise UpstreamJobError(
                f"{endpoint} non-zero code={code} message={resp.get('message')!r}"
            )
        data = resp.get("data") or {}
        # returns/search 的列表字段在 2026-08-31 前后从 data.returns 改名为
        # data.return_orders（实测 2026-09-28：{next_page_token, return_orders,
        # total_count}）；cancellations/search 仍是 data.cancellations。
        # 两个名字都兼容，防止上游再改名时静默丢数据。
        items = (
            data.get("return_orders")
            or data.get("returns")
            or data.get("cancellations")
            or []
        )
        next_token = data.get("next_page_token") or None
        advertised = data.get("total_count")
        if isinstance(advertised, str) and advertised.isdecimal():
            advertised = int(advertised)
        if type(advertised) is not int or advertised < 0:
            advertised = None
        if advertised is not None:
            expected_total = max(expected_total or 0, advertised)
        items_seen += len(items)
        if (
            expected_total is not None
            and items_seen < expected_total
            and not next_token
        ):
            raise UpstreamJobError(
                f"{endpoint} total_count={expected_total} but only {items_seen} "
                "items returned; refusing to advance the watermark"
            )
        if not items and expected_total and next_token:
            log.warning(
                "%s returned an empty intermediate page; total_count=%s, data keys=%s",
                endpoint,
                expected_total,
                sorted(data.keys()),
            )
        return Page(items, next_token)

    yield from walk_pages(fetch, UpstreamJobError, endpoint)


# payload return_type → after_sales.cases.case_type 映射（与 2026-08 迁移数据
# 及全部分析查询过滤枚举一致）。分析查询只认 'REFUND_ONLY'/'RETURN_AND_REFUND'，
# 硬编码 'RETURN' 会让数据即使入库也被静默漏掉（2026-09-28 实测教训）。
_RETURN_TYPE_TO_CASE_TYPE = {
    "RETURN_AND_REFUND": "RETURN_AND_REFUND",
    "REFUND": "REFUND_ONLY",
    "REFUND_ONLY": "REFUND_ONLY",
}


def _resolve_case_type(raw: dict, fallback: str) -> str:
    """returns 的 case_type 从 payload return_type 映射；cancellations 用 fallback('CANCEL')。"""
    rt = raw.get("return_type")
    if rt in _RETURN_TYPE_TO_CASE_TYPE:
        return _RETURN_TYPE_TO_CASE_TYPE[rt]
    return fallback


def _parse_case(case_type: str, raw: dict) -> dict:
    cid = raw.get("return_id") or raw.get("cancel_id") or raw.get("id")
    if not cid:
        raise ParseError(f"{case_type} id missing")
    order_id = (
        raw.get("order_id")
        or raw.get("related_order_id")
        or raw.get("order", {}).get("order_id")
    )
    case_refund_amount, case_currency = _parse_case_refund(raw.get("refund_amount"))
    return {
        "case_type": _resolve_case_type(raw, case_type),
        "external_case_id": str(cid),
        "order_id": str(order_id) if order_id else None,
        "status": raw.get("status")
        or raw.get("return_status")
        or raw.get("cancel_status"),
        # reason 字段名：returns 是 return_reason/return_reason_text，
        # cancellations 是 cancel_reason/cancel_reason_text（9 月 CANCEL
        # case reason 全 NULL 就是因为只读了不存在的 reason_code）。
        "reason_code": (
            raw.get("reason_code")
            or raw.get("return_reason")
            or raw.get("cancel_reason")
        ),
        "reason_text": (
            raw.get("reason_text")
            or raw.get("return_reason_text")
            or raw.get("cancel_reason_text")
        ),
        "created_at_source": _epoch_seconds_to_utc(raw.get("create_time")),
        "updated_at_source": _epoch_seconds_to_utc(raw.get("update_time")),
        "refund_amount": case_refund_amount,
        "currency": case_currency,
    }


def _resolve_order_pk(
    session: Session, account_id: int, order_id: str | None
) -> int | None:
    if not order_id:
        return None
    return session.execute(
        select(SalesOrder.id).where(
            SalesOrder.shop_pk == account_id,
            SalesOrder.order_id == order_id,
        )
    ).scalar_one_or_none()


def _process_one_type(
    session: Session,
    *,
    proxy_call: ProxyCall,
    account_id: int,
    case_type: str,
    endpoint: str,
    raw_cases: Iterable[dict],
) -> tuple[list[bool], int, int, int, int | None]:
    """Process one case_type batch.

    ``raw_cases`` is consumed lazily (the caller's page generator): the
    cases of one page are processed before the next page is fetched, so a
    long window never has to fit in memory at once. ``total`` is counted
    while walking because a generator has no ``len()``.

    Returns ``(ok_flags, total, inserted, failed, max_update_ms)`` where
    ``ok_flags[i]`` indicates whether ``raw_cases[i]`` was successfully
    inserted/updated in this run. ``max_update_ms`` is the newest
    ``update_time`` **among the successfully-resolved items only** — it is
    computed here, while the raw items are still in hand, so the caller
    never has to walk the (now consumed) generator a second time.

    历史教训（2026-09-28）：原版 ``return total, inserted, failed`` 让
    调用方被前置条件 ``max_update_ms`` 推过失败 case → UNKNOWN_ORDER
    case 永远卡在 watermark 后面被丢（典型 case：after_sales 15min/次
    早于 orders 10min/次，case 先到订单未到，订单到后已过水位线）。
    """
    total = 0
    ok_flags: list[bool] = []
    inserted = 0
    failed = 0
    max_update_ms: int | None = None
    for raw in raw_cases:
        total += 1
        with session.begin():
            ext_case_id = str(
                raw.get("id")
                or raw.get("return_id")
                or raw.get("cancel_id")
                or "<unknown>"
            )
            try:
                fields = _parse_case(case_type, raw)
            except ParseError as exc:
                failed += 1
                ok_flags.append(False)
                record_sync_issue(
                    session,
                    job_name=JOB_NAME,
                    issue_type="PARSE_ERROR",
                    external_id=ext_case_id,
                    details={"error": str(exc), "case_type": case_type},
                )
                continue

            so_id = _resolve_order_pk(session, account_id, fields["order_id"])
            if so_id is None:
                # V3 §14 — surface unknown order as a sync_issue, not silent drop.
                # ``record_sync_issue`` dedups on (job_name, issue_type,
                # external_id, resolved_at IS NULL) so the same failing order
                # does not accumulate a fresh row every 15-min tick.
                record_sync_issue(
                    session,
                    job_name=JOB_NAME,
                    issue_type="UNKNOWN_ORDER",
                    external_id=fields["external_case_id"],
                    details={"order_id": fields["order_id"]},
                )
                failed += 1
                ok_flags.append(False)
                continue

            raw_row = RawRecord(
                endpoint=endpoint,
                external_id=fields["external_case_id"],
                payload=raw,
                payload_hash=canonical_payload_hash(raw),
            )
            session.add(raw_row)
            session.flush()

            insert_values = {
                "shop_pk": account_id,
                "order_pk": so_id,
                **{k: v for k, v in fields.items() if k != "order_id"},
                "raw_record_id": raw_row.id,
            }
            update_cols = {k: insert_values[k] for k in fields if k != "order_id"}
            update_cols["raw_record_id"] = raw_row.id
            session.execute(
                pg_insert(Case)
                .values(**insert_values)
                .on_conflict_do_update(
                    index_elements=["shop_pk", "external_case_id"],
                    set_=update_cols,
                )
            )
            case_row = session.execute(
                select(Case).where(
                    Case.shop_pk == account_id,
                    Case.external_case_id == fields["external_case_id"],
                )
            ).scalar_one()

            for raw_line in (
                raw.get("return_line_items") or raw.get("cancel_line_items") or []
            ):
                external_case_line_id, order_line_key = _resolve_case_line_key(raw_line)
                if external_case_line_id is None:
                    failed += 1
                    # Truly nothing usable on the line. Should be rare now
                    # that we accept sku_id as a last resort, but guard anyway.
                    record_sync_issue(
                        session,
                        job_name=JOB_NAME,
                        issue_type="PARSE_ERROR",
                        external_id=f"{fields['external_case_id']}:<line>",
                        details={"error": "line_id missing"},
                    )
                    continue
                line_values = {
                    "case_id": case_row.id,
                    "external_case_line_id": external_case_line_id,
                    "quantity": _to_decimal(raw_line.get("quantity")),
                    "refund_amount": _to_decimal(
                        (raw_line.get("refund_amount") or {}).get("amount")
                        or (raw_line.get("refund_amount") or {}).get("refund_total")
                    ),
                    "currency": (raw_line.get("refund_amount") or {}).get("currency"),
                    "should_replenish_stock": raw_line.get("restock"),
                }
                # Resolve sales_order_line_id (NOT NULL FK on case_lines).
                # Two paths depending on which id the payload surfaced:
                #   1. order_line_key set → lookup sales_order_lines.external_line_id
                #      = order_line_key AND order_pk = so_id
                #   2. order_line_key is None → the only id we have is a
                #      sku_id, so look up via external_variant_id_snapshot.
                if order_line_key is not None:
                    sol_id = session.execute(
                        select(SalesOrderLine.id).where(
                            SalesOrderLine.order_pk == so_id,
                            SalesOrderLine.external_line_id == order_line_key,
                        )
                    ).scalar_one_or_none()
                    lookup_path = "external_line_id"
                    lookup_value = order_line_key
                else:
                    sol_id = session.execute(
                        select(SalesOrderLine.id).where(
                            SalesOrderLine.order_pk == so_id,
                            SalesOrderLine.external_variant_id_snapshot
                            == raw_line.get("sku_id"),
                        )
                    ).scalar_one_or_none()
                    lookup_path = "external_variant_id_snapshot"
                    lookup_value = raw_line.get("sku_id")
                if sol_id is None:
                    failed += 1
                    # The case's line references a sales_order_line that
                    # hasn't been synced yet — surface as a sync_issue and
                    # skip rather than crash the page.
                    record_sync_issue(
                        session,
                        job_name=JOB_NAME,
                        issue_type="UNKNOWN_LINE",
                        external_id=f"{fields['external_case_id']}:{external_case_line_id}",
                        details={
                            "order_pk": so_id,
                            "lookup_path": lookup_path,
                            "lookup_value": str(lookup_value)
                            if lookup_value is not None
                            else None,
                        },
                    )
                    continue
                line_values["sales_order_line_id"] = sol_id
                session.execute(
                    pg_insert(CaseLine)
                    .values(**line_values)
                    .on_conflict_do_update(
                        index_elements=["case_id", "external_case_line_id"],
                        set_={k: line_values[k] for k in line_values if k != "case_id"},
                    )
                )
            inserted += 1
            ok_flags.append(True)
            # Watermark fact: the newest update_time among the items that
            # actually resolved. Failed items are deliberately excluded — they
            # stay inside the watermark window so the next run retries them.
            ts = _epoch_seconds_to_utc(raw.get("update_time"))
            if ts:
                ms = _safe_int(ts.timestamp() * 1000)
                if max_update_ms is None or ms > max_update_ms:
                    max_update_ms = ms

    return ok_flags, total, inserted, failed, max_update_ms


def run(
    session: Session,
    *,
    proxy_call: ProxyCall,
    shop_id: str,
    page_size: int = 50,
    scope: str | None = None,
) -> JobResult:
    from tts_erp_v2.sync_worker import watermarks

    started_ms = int(datetime.now(UTC).timestamp() * 1000)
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
    base_body: dict[str, Any] = {"page_size": page_size}
    if watermark_ms:
        base_body["update_time_ge"] = _safe_int(watermark_ms) // 1000

    returns = _walk_pages(proxy_call, endpoint=RETURNS_ENDPOINT, base_body=base_body)
    cancellations = _walk_pages(
        proxy_call, endpoint=CANCELLATIONS_ENDPOINT, base_body=base_body
    )

    _r_ok, r_total, r_ins, r_fail, r_max_ms = _process_one_type(
        session,
        proxy_call=proxy_call,
        account_id=account_id,
        case_type="RETURN",
        endpoint=RETURNS_ENDPOINT,
        raw_cases=returns,
    )
    _c_ok, c_total, c_ins, c_fail, c_max_ms = _process_one_type(
        session,
        proxy_call=proxy_call,
        account_id=account_id,
        case_type="CANCEL",
        endpoint=CANCELLATIONS_ENDPOINT,
        raw_cases=cancellations,
    )

    total = r_total + c_total
    inserted = r_ins + c_ins
    failed = r_fail + c_fail

    # Watermark: advance ONLY over successfully-resolved items.
    # V3 §14.1（2026-09-28 修复）：原版把 max_update_ms 在成功+失败 case 上
    # 都累加 → 失败 case（典型 UNKNOWN_ORDER：case 早于订单 15min/10min
    # 时序差到达）一旦被算进 max，watermark 就跨过去了，下轮自然
    # 不再 fetch → case 永久丢失。改为只算 ok=True 的 update_time：
    # 失败的留在水位线内，下轮自动重抓（order 同步通常 10min 内到
    # → 重试成功）。永久失败的 case 走 §14.2 的 auto-resolve 兜底。
    #
    # 每个 case_type 各自算出自己那批成功项的最新 update_time（见
    # _process_one_type），这里取两者的较大值 —— 不再回头遍历已消费的
    # 分页生成器。
    max_update_ms: int | None = None
    for candidate_ms in (r_max_ms, c_max_ms):
        if candidate_ms is not None and (
            max_update_ms is None or candidate_ms > max_update_ms
        ):
            max_update_ms = candidate_ms

    new_cursor_ms: int | None = None
    with session.begin():
        if not failed and cursor_scope == shop_id:
            watermarks.set_cursor(
                session, job_name=JOB_NAME + ".success", scope=shop_id, cursor_epoch_ms=started_ms
            )
        if (
            not failed
            and max_update_ms is not None
            and inserted > 0
            and (watermark_ms is None or max_update_ms > _safe_int(watermark_ms))
        ):
            watermarks.set_cursor(
                session,
                job_name=JOB_NAME,
                scope=cursor_scope,
                cursor_epoch_ms=max_update_ms,
            )
            new_cursor_ms = max_update_ms

        # V3 §14.2（2026-09-28）：永久失败的 sync_issue 自动 resolve。
        # 仅限本 job：超过 _AUTO_RESOLVE_AFTER_DAYS 天仍未恢复的，标 permanent
        # 让 watermark 可以推过。dedup 表里单条不动但 resolved_at IS NOT NULL。
        _auto_resolve_stale_issues(session, JOB_NAME, _AUTO_RESOLVE_AFTER_DAYS)

    return JobResult(
        rows_total=total,
        rows_inserted=inserted,
        rows_failed=failed,
        cursor=new_cursor_ms,
    )


def _auto_resolve_stale_issues(session: Session, job_name: str, days: int) -> int:
    """把超过 ``days`` 天仍未解决的同 job_name sync_issue 标 resolved。

    目的：§14.1 让永久失败的 case 留在 watermark 窗口内重试，但
    永久失败（订单/数据永远拿不到）的 case 不能无限重试——超期
    后标 resolved 让下轮推 watermark 时跳过。返回 resolve 行数（供
    JobResult 监控可见）。
    """
    from datetime import UTC, datetime, timedelta

    cutoff = datetime.now(UTC) - timedelta(days=days)
    try:
        rows = session.execute(
            text(
                "UPDATE integration.sync_issues "
                "SET resolved_at = :now "
                "WHERE job_name = :job "
                "  AND resolved_at IS NULL "
                "  AND detected_at < :cutoff"
            ),
            {"now": datetime.now(UTC), "job": job_name, "cutoff": cutoff},
        ).rowcount
        return int(rows or 0)
    except Exception:  # noqa: BLE001 -- best-effort issue cleanup must not fail sync
        # never let safeguard failure break the main job
        return 0


__all__ = [
    "CANCELLATIONS_ENDPOINT",
    "JOB_NAME",
    "RETURNS_ENDPOINT",
    "ParseError",
    "ProxyCall",
    "UpstreamJobError",
    "run",
]
