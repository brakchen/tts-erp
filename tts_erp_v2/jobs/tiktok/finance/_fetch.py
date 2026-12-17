"""上游分页抓取：逐页 yield items，非零 code 或翻页循环按契约抛错。"""


from __future__ import annotations

import os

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
        if items_key == "statement_transactions" and os.getenv("TTS_ERP_FINANCE_PARALLEL") == "1":
            if not isinstance(data, dict) or not isinstance(data.get(items_key), list):
                raise InvalidTransactionPage("Missing or invalid finance transaction list")
            if any(not isinstance(item, dict) for item in data[items_key]):
                raise InvalidTransactionPage("Invalid finance transaction row")
        return Page(data.get(items_key) or [], data.get("next_page_token") or None)

    yield from walk_pages(fetch, UpstreamJobError, endpoint)
