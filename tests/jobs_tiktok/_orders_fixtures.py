"""test_orders_job 共享的测试夹具与 payload 构造函数（由 test_orders_job.py 无损拆分而来）。"""


from __future__ import annotations

from typing import Any

from tts_erp_v2.db.models import (
    ChannelAccount,
    Credentials,
)

# ─── Test helpers ─────────────────────────────────────────────────


def _make_credential(session, external_id="TEST_TT_ORD_CRED") -> Credentials:
    cred = Credentials(
        provider="tiktok",
        external_account_id=external_id,
        ciphertext=b"\x00" * 32,
    )
    session.add(cred)
    session.flush()
    return cred


def _make_channel_account(session, external_id="TEST_TT_ORD_SHOP") -> ChannelAccount:
    cred = Credentials(
        provider="tiktok",
        external_account_id=external_id,
        ciphertext=b"\x00" * 32,
    )
    session.add(cred)
    session.flush()
    acct = ChannelAccount(
        platform="tiktok",
        shop_id=external_id,
        credential_id=cred.id,
    )
    session.add(acct)
    session.flush()
    return acct


def _order_payload(
    *,
    order_id: str,
    update_time: int,
    status: str = "UNSHIPPED",
    currency: str = "USD",
    lines: list[dict] | None = None,
    extra: dict | None = None,
) -> dict:
    """Construct a realistic-ish /orders/search response item.

    Matches the documented TikTok 202309 spec shape: id, status,
    payment_amount, line_items[]. Anything missing from the spec is
    tolerated by the parser (raw_records keeps the full payload).
    """
    item: dict[str, Any] = {
        "order_id": order_id,
        "order_status": status,
        "currency": currency,
        "payment_amount": {"amount": "12.50", "currency": currency},
        "update_time": update_time,
        "create_time": update_time - 60,
        "line_items": lines or [],
    }
    if extra:
        item.update(extra)
    return item


class FakeProxy:
    """Scripted stand-in for ``TiktokShopClient`` (no real HTTP).

    Pages are keyed by ``next_page_token`` injected into the request
    body. Page 0 is the first call; subsequent pages return whatever
    the test wired up under their respective ``page=`` scripts.

    Each script is a dict matching the upstream envelope shape::

        {"code": 0, "message": "ok", "data": {"orders": [...],
         "next_page_token": "..."}, "request_id": "..."}

    The recorded ``requests`` list lets tests assert on call shape
    (paths, body content, headers) without ever touching the network.
    """

    def __init__(self, pages: list[dict] | None = None) -> None:
        # pages are walked in order. page[0] is the first response.
        # Each response can declare a ``response_label`` that the next
        # request must echo back via ``next_page_token`` to receive the
        # subsequent page. If a request arrives for a label that has no
        # corresponding page, we serve the LAST page (terminal / empty)
        # to avoid infinite loops.
        self._pages = list(pages or [])
        self._page_map: dict[str, dict] = {}
        for idx, p in enumerate(self._pages):
            label = p.get("response_label")
            if label:
                self._page_map[label] = (
                    self._pages[idx + 1]
                    if idx + 1 < len(self._pages)
                    else self._pages[-1]
                )
        self._fallback = (
            self._pages[-1] if self._pages else {"code": 0, "data": {"orders": []}}
        )
        self.requests: list[dict[str, Any]] = []

    def __call__(
        self, method: str, path: str, *, body: dict | None = None, **kw: Any
    ) -> dict:
        self.requests.append({"method": method, "path": path, "body": body or {}})
        if body and "next_page_token" in body:
            return self._page_map.get(body["next_page_token"], self._fallback)
        return self._pages[0] if self._pages else {"code": 0, "data": {"orders": []}}
