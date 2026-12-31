"""上游分页抓取：逐页 yield items，非零 code 或翻页循环按契约抛错。"""


from __future__ import annotations

from ._constants import (
    _SORT_FIELDS,
    _TXN_SORT_FIELD,
    InvalidTransactionPage,
    UpstreamJobError,
)


def _walk_pages(
    proxy_call,
    *,
    endpoint: str,
    base_body: dict,
    items_key: str,
    method: str = "GET",
):
    """Walk every page of a finance endpoint, **yielding items page by page**.

    TikTok 202309 finance endpoints are GETs returning a top-level list
    under ``data.<items_key>`` plus ``data.next_page_token``. sort_field
    is required per endpoint (36009004 otherwise); we inject the default.

    This is a generator, not a list builder: the caller consumes one page
    at a time, so the walk's memory cost is one page instead of the whole
    result set. The previous ``collected.extend(...)`` kept every item of
    every page alive until the walk ended — on a runaway window that is
    what pushed the worker into the cgroup OOM killer (anon-rss ~1.9 GB
    against MemoryMax=2G).

    Raises :class:`UpstreamJobError` on any non-zero ``code`` — callers
    must NOT swallow this. Per the Lane 2 contract, a failed pull MUST
    propagate to ``run_with_sync_job`` so the tick is marked 'failed'
    and the watermark stays put.

    Raises :class:`UpstreamJobError` when the upstream keeps handing back
    a ``next_page_token`` we already walked: a pagination loop is an
    upstream defect, and it must fail loudly (one failed tick) instead of
    running forever.
    """
    from .pagination import Page, walk_pages

    body = dict(base_body)
    if "sort_field" not in body:
        if "statement_transactions" in endpoint:
            body["sort_field"] = _TXN_SORT_FIELD
        elif endpoint in _SORT_FIELDS:
            body["sort_field"] = _SORT_FIELDS[endpoint]

    def fetch(next_token: str | None) -> Page:
        page_body = dict(body)
        if next_token:
            page_body["page_token"] = next_token
        resp = proxy_call(method, endpoint, body=page_body)
        code = resp.get("code", -1)
        if code != 0:
            raise UpstreamJobError(
                f"{endpoint} non-zero code={code} message={resp.get('message')!r}"
            )
        data = resp.get("data") or {}
        if items_key == "statement_transactions":
            if not isinstance(data, dict) or not isinstance(data.get(items_key), list):
                raise InvalidTransactionPage("Missing or invalid finance transaction list")
            if any(not isinstance(item, dict) for item in data[items_key]):
                raise InvalidTransactionPage("Invalid finance transaction row")
        return Page(data.get(items_key) or [], data.get("next_page_token") or None)

    yield from walk_pages(fetch, UpstreamJobError, endpoint)


def _walk_window_pages(
    proxy_call,
    *,
    endpoint: str,
    base_body: dict,
    items_key: str,
    time_key: str,
    since_seconds: int | None,
):
    """Walk a finance endpoint one ``<time_key>`` window at a time.

    ``/finance/202309/payments`` ignores ``update_time_ge`` and freezes its
    ``next_page_token`` once a shop holds a full page of payments: every
    request answers with the newest page again and the same 244-char token
    (measured read-only 2026-12-31 on a shop with 100 payments — page 2
    repeated page 1), so the shared token walk can only raise. The endpoint
    does honour ``<time_key>_ge`` / ``<time_key>_lt`` and returns rows ordered
    by ``<time_key>`` descending, so this walk steps the window backwards:
    each page lowers the exclusive upper bound to the oldest row it handed
    back. Rows sharing that second stay inside the next window (``+1``) and
    are yielded only once.

    Raises :class:`UpstreamJobError` on a non-zero ``code``, a page token
    without a usable time stamp, or a window that cannot be narrowed — a
    second holding more rows than one page stays a loud failure, never a
    silent gap.
    """
    body = dict(base_body)
    if "sort_field" not in body:
        if "statement_transactions" in endpoint:
            body["sort_field"] = _TXN_SORT_FIELD
        elif endpoint in _SORT_FIELDS:
            body["sort_field"] = _SORT_FIELDS[endpoint]
    upper: int | None = None
    seen: set[str] = set()
    while True:
        page_body = dict(body)
        if since_seconds is not None:
            page_body[f"{time_key}_ge"] = since_seconds
        if upper is not None:
            page_body[f"{time_key}_lt"] = upper
        response = proxy_call("GET", endpoint, body=page_body)
        code = response.get("code", -1)
        if code != 0:
            raise UpstreamJobError(
                f"{endpoint} non-zero code={code} message={response.get('message')!r}"
            )
        data = response.get("data") or {}
        if not isinstance(data, dict):
            raise UpstreamJobError("invalid finance response")
        items = data.get(items_key) or []
        if not isinstance(items, list):
            raise UpstreamJobError("invalid finance page")
        stamps: list[int] = []
        fresh: list[dict] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                stamp = int(item.get(time_key) or 0)
            except (TypeError, ValueError):
                stamp = 0
            if stamp:
                stamps.append(stamp)
            row_id = str(item.get("payment_id") or item.get("id") or "")
            if row_id and row_id in seen:
                continue
            if row_id:
                seen.add(row_id)
            fresh.append(item)
        yield from fresh
        if not data.get("next_page_token"):
            return
        if not stamps:
            raise UpstreamJobError(
                f"{endpoint} page token without a usable {time_key} bound"
            )
        oldest = min(stamps)
        next_upper = oldest + 1
        if upper is not None and next_upper >= upper:
            raise UpstreamJobError(
                f"{endpoint} cannot lower {time_key} below {oldest}: "
                "more rows share that second than one page holds"
            )
        upper = next_upper
