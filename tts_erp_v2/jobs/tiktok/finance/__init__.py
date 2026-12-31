"""tiktok.finance — payouts + statements (split, independent cursors).

Lane 2 refactor (2026-08-31). Two sub-jobs share one
``run(session, *, proxy_call, shop_id)`` entry point but own
independent watermarks:

1. **payouts**        → ``finance.payouts``                       cursor=``tiktok.finance.payouts``
2. **statements**     → ``finance.settlement_statements`` + transactions + components
                                                            cursor=``tiktok.finance.statements``

Why statements is no longer nested inside the payout loop
---------------------------------------------------------
Pre-refactor, the statements pull was driven by ``for payout in
raw_payouts: ... GET /finance/202309/statements?payment_id=PAYOUT_X``.
Two defects collided:

* The proxy_call adapter was dropping body keys for GETs (fixed by
  Lane 1), so ``payment_id`` never reached the query string and
  every call returned the full statements list.
* The outer ``for payout`` loop then upserted every returned statement
  under *that* payout's FK. With 24 payouts × 45 real statements the
  table grew to 1080 rows (24× replication). The transactions layer
  compounded this: 441 distinct transactions → 10 584 rows because
  every replicated statement pulled the same transaction set.

Post-refactor, statements is a top-level pull resolved by the upstream
``payment_id`` field on the statement payload. Each statement attaches
to exactly one payout; late statements whose owning payout no longer
updates still get picked up because the statements cursor advances
independently.

Failure semantics
-----------------
Upstream 5xx on the statements / transactions walks are no longer
swallowed (no ``except UpstreamJobError: raw_statements=[]``).
``run_with_sync_job`` will mark the run 'failed' and the watermark
stays put so the next tick re-fetches.

Statements without a payment ID retain their raw transactions. Since the
cursor tracks issuance, a bounded pass also checks previously unresolved
statements for later payment changes independently of new issuance.

Upstream pagination — page_size 100 plus a create_time window
-------------------------------------------------------------
``GET /finance/202309/payments`` **freezes its cursor** and ignores
``update_time_ge``: the endpoint hands back the *same* 244-char
``next_page_token`` on every page and page 2 repeats page 1's rows, so a
token walk can never advance. Measured live, read-only:

* 2026-11-10, page_size=50 → page 1: 50 payments + token; page 2 (that
  token): the same 50 payments + the *same* token ⇒ the walk can never
  advance. The repeated-token guard turns this into one failed tick with
  the watermark untouched.
* 2026-11-10, page_size=100 → all 76 payments in one page, no token ⇒ the
  walk ends. That is why page_size defaults to 100; the endpoint's own error
  message gives the legal range ``$this>=1 && $this<=100`` (500 / 1000 are
  rejected).
* 2026-12-31, page_size=100 with 100 payments → page 1 is the newest 100 rows
  plus a token; page 2 (with that token, with or without the time filter) is
  the same 100 rows and the *same* token. A shop reaches 100 payments and
  every later tick fails, which under ``_coverage`` blocks the whole daily
  and hourly forecast batch.

``create_time_ge`` / ``create_time_lt`` *are* honoured and rows arrive
ordered by ``create_time`` descending, so the payouts sub-job walks
``create_time`` windows (``_fetch._walk_window_pages``): the incremental
lower bound is the watermark and each page lowers the exclusive upper bound
to the oldest row it returned. A window that cannot be narrowed (more rows at
one second than one page carries) still fails the tick loudly with the
watermark untouched.

``GET /finance/202309/statements`` paginates normally at any page_size ≥ 1
(it does not share the payments defect).

The 202501 detail endpoint returns nested ``data.transactions``. We verify
all pages and reconcile them to the 202309 header before either write path.
The legacy ``_COMPONENT_COLUMNS`` source keys mirror the upstream 202309
``statement_transactions`` payload field names (same list as the archived
``migrate_finance.py``); each is expanded to a ``settlement_components`` row
with ``component_code`` = field name stripped of ``_amount`` and uppercased
(e.g. ``settlement_amount`` → ``SETTLEMENT``, ``gross_sales_amount`` →
``GROSS_SALES``) — the v3 convention ``db/models/finance.py`` documents.
Explicit zero amounts are stored too (2026-09-07, spu-roi-v7-refactor §3.5
拍板：数据完整优先，废弃 v3 的 17x-bloat 零跳过规则）——上游 53 个
``*_amount`` 字段全部显式传输（``"0"`` 字符串），显式 0 = 「该维度结算过
但金额为 0」（如全额退款单 ``settlement_amount="0"``），与字段缺失
（None，仍跳过）语义不同；「无 SETTLEMENT 行」从此唯一 = 未结算。

Audit 2026-09-06: the pre-audit allowlist used lowercase stems (``fee``,
``refund``, …) that never match upstream ``*_amount`` keys, so ONLY
``settlement_amount`` was ever written (and under the raw lowercase name,
not the documented uppercase code). The fee/gross/refund breakdown lived
only in raw payloads.
"""


from __future__ import annotations

from ._constants import (
    _COMPONENT_COLUMNS,
    JOB_NAME,
    PAYOUTS_ENDPOINT,
    PAYOUTS_JOB_NAME,
    STATEMENT_TRANSACTIONS_TEMPLATE,
    STATEMENTS_ENDPOINT,
    STATEMENTS_JOB_NAME,
    ParseError,
    ProxyCall,
    UpstreamJobError,
)
from ._constants import _RECHECK_LIMIT as _RECHECK_LIMIT
from ._constants import _RECHECK_PADDING as _RECHECK_PADDING
from ._constants import _RECHECK_SCOPE as _RECHECK_SCOPE
from ._constants import _SORT_FIELDS as _SORT_FIELDS
from ._constants import _TXN_SORT_FIELD as _TXN_SORT_FIELD
from ._constants import Callable as Callable
from ._constants import InvalidTransactionPage as InvalidTransactionPage
from ._constants import annotations as annotations
from ._fetch import _walk_pages as _walk_pages
from ._fetch import _walk_window_pages as _walk_window_pages
from ._parse import UTC as UTC
from ._parse import Any as Any
from ._parse import Decimal as Decimal
from ._parse import _epoch_seconds_to_utc as _epoch_seconds_to_utc
from ._parse import _money_of as _money_of
from ._parse import _parse_payout as _parse_payout
from ._parse import _parse_statement as _parse_statement
from ._parse import _parse_transaction as _parse_transaction
from ._parse import _safe_int as _safe_int
from ._parse import _to_decimal as _to_decimal
from ._parse import datetime as datetime
from ._payouts import JobResult as JobResult
from ._payouts import _sync_payouts as _sync_payouts
from ._payouts import snapshots as snapshots
from ._persist import Payout as Payout
from ._persist import RawRecord as RawRecord
from ._persist import Session as Session
from ._persist import SettlementComponent as SettlementComponent
from ._persist import SettlementStatement as SettlementStatement
from ._persist import SettlementTransaction as SettlementTransaction
from ._persist import SyncIssue as SyncIssue
from ._persist import _save_statement_header as _save_statement_header
from ._persist import _store_raw as _store_raw
from ._persist import _upsert_payout as _upsert_payout
from ._persist import _upsert_statement as _upsert_statement
from ._persist import _upsert_transaction as _upsert_transaction
from ._persist import _write_components as _write_components
from ._persist import func as func
from ._persist import hashlib as hashlib
from ._persist import json as json
from ._persist import load_only as load_only
from ._persist import pg_insert as pg_insert
from ._persist import select as select
from ._run import ChannelAccount as ChannelAccount
from ._run import run
from ._statements import Iterable as Iterable
from ._statements import SalesOrder as SalesOrder
from ._statements import _apply_statements as _apply_statements
from ._statements import (
    _persist_statement_transactions as _persist_statement_transactions,
)
from ._statements import _recheck_feed as _recheck_feed
from ._statements import _sync_statements as _sync_statements
from ._statements import case as case
from ._statements import or_ as or_

__all__ = [
    "JOB_NAME",
    "PAYOUTS_ENDPOINT",
    "PAYOUTS_JOB_NAME",
    "STATEMENTS_ENDPOINT",
    "STATEMENTS_JOB_NAME",
    "STATEMENT_TRANSACTIONS_TEMPLATE",
    "_COMPONENT_COLUMNS",
    "ParseError",
    "ProxyCall",
    "UpstreamJobError",
    "run",
]
