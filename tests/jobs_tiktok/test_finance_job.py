"""TDD tests for jobs.tiktok.finance — payouts + statements + components.

Contract under test (Lane 2 refactor, 2026-08-31)
------------------------------------------------
* ``payouts`` and ``statements`` are TWO independent sub-jobs sharing
  one ``run(session, *, proxy_call, shop_id)`` entry point. They
  maintain SEPARATE watermarks under ``tiktok.finance.payouts`` and
  ``tiktok.finance.statements`` respectively.
* ``statements`` is no longer nested inside the payout loop. Each
  statement row is upserted once, with ``payout_id`` resolved via the
  upstream ``payment_id`` field — never fanned out by iterating
  payouts. This fixes the 24× replication bug (1080 statements vs 45
  real).
* Statements whose upstream payload lacks ``payment_id`` are surfaced
  as ``SyncIssue(issue_type='STATEMENT_PAYMENT_ID_MISSING')`` and
  skipped — the cursor does NOT advance past them.
* Upstream failures on the statements / transactions walk are
  re-raised (no silent ``raw_statements=[]`` / ``raw_txns=[]``).
  ``run_with_sync_job`` will mark the run 'failed' and the watermark
  stays put.
* Late statements (whose owning payout no longer updates) still get
  picked up because the statements cursor advances independently.
"""


from __future__ import annotations

from tests.jobs_tiktok._finance_center import (
    test_bad_recheck_does_not_block_next,
    test_finance_center_parent_scopes,
    test_finance_center_read_models,
    test_finance_shipping_pair_without_reference,
    test_finance_split_shipping_statements,
    test_next_profit_readers,
    test_parallel_snapshot_replay,
    test_transactions_require_transaction_list,
)
from tests.jobs_tiktok._finance_fixtures import (
    ChannelAccount,
    Credentials,
    Decimal,
    FakeProxy,
    Payout,
    SalesOrder,
    SettlementStatement,
    SettlementTransaction,
    SyncCursor,
    _cursor_value,
    _make_account,
    _make_sales_order,
    _payout_payload,
    _payout_payload_202309,
    _statement_payload,
    _statement_transaction_payload_202309,
    _test_account_statements,
    _test_account_transactions,
    _transaction_payload,
    or_,
    select,
)
from tests.jobs_tiktok._finance_ingestion import (
    SettlementComponent,
    SyncIssue,
    SyncJob,
    finance_job,
    invoke_seeded_job,
    pytest,
    run_with_sync_job,
    test_finance_late_statement_advances_independently,
    test_finance_old_legacy_cursor_name_not_written,
    test_finance_payouts_statements_transactions_components,
    test_finance_payouts_walk_create_time_windows_past_frozen_token,
    test_finance_statement_attaches_only_to_own_payout,
    test_finance_statement_without_known_payout_raises_sync_issue,
    test_finance_statement_without_payment_id_ingested_with_null_payout,
    test_finance_statements_have_own_cursor,
    test_finance_upstream_failure_on_statements_raises,
    test_finance_upstream_failure_on_transactions_raises,
    test_finance_zero_amount_component_written,
)
from tests.jobs_tiktok._finance_payloads import (
    test_finance_components_full_breakdown_uppercase_codes,
    test_finance_job_stores_reissued_statement_once,
    test_finance_payout_nested_amount_currency_persisted,
    test_finance_reissued_statement_id_updates_one_statement,
    test_finance_reissued_statement_keeps_details_from_second_id,
    test_finance_transaction_order_pk_resolved,
    test_finance_transaction_time_from_order_create_time,
    test_finance_transaction_unresolved_order_sync_issue,
)
from tests.jobs_tiktok._finance_raw_records import (
    RawRecord,
    test_finance_payout_cursor_falls_back_to_create_time,
    test_finance_raw_records_deduped_and_hashed,
    test_store_raw_dedups_by_hash_when_payload_emptied,
    test_store_raw_does_not_match_prehash_rows_by_jsonb,
)

__all__ = [
    "ChannelAccount",
    "Credentials",
    "Decimal",
    "FakeProxy",
    "Payout",
    "RawRecord",
    "SalesOrder",
    "SettlementComponent",
    "SettlementStatement",
    "SettlementTransaction",
    "SyncCursor",
    "SyncIssue",
    "SyncJob",
    "_cursor_value",
    "_make_account",
    "_make_sales_order",
    "_payout_payload",
    "_payout_payload_202309",
    "_statement_payload",
    "_statement_transaction_payload_202309",
    "_test_account_statements",
    "_test_account_transactions",
    "_transaction_payload",
    "finance_job",
    "invoke_seeded_job",
    "or_",
    "pytest",
    "run_with_sync_job",
    "select",
    "test_bad_recheck_does_not_block_next",
    "test_finance_center_parent_scopes",
    "test_finance_center_read_models",
    "test_finance_components_full_breakdown_uppercase_codes",
    "test_finance_job_stores_reissued_statement_once",
    "test_finance_late_statement_advances_independently",
    "test_finance_old_legacy_cursor_name_not_written",
    "test_finance_payout_cursor_falls_back_to_create_time",
    "test_finance_payout_nested_amount_currency_persisted",
    "test_finance_payouts_statements_transactions_components",
    "test_finance_payouts_walk_create_time_windows_past_frozen_token",
    "test_finance_raw_records_deduped_and_hashed",
    "test_finance_reissued_statement_id_updates_one_statement",
    "test_finance_reissued_statement_keeps_details_from_second_id",
    "test_finance_shipping_pair_without_reference",
    "test_finance_split_shipping_statements",
    "test_finance_statement_attaches_only_to_own_payout",
    "test_finance_statement_without_known_payout_raises_sync_issue",
    "test_finance_statement_without_payment_id_ingested_with_null_payout",
    "test_finance_statements_have_own_cursor",
    "test_finance_transaction_order_pk_resolved",
    "test_finance_transaction_time_from_order_create_time",
    "test_finance_transaction_unresolved_order_sync_issue",
    "test_finance_upstream_failure_on_statements_raises",
    "test_finance_upstream_failure_on_transactions_raises",
    "test_finance_zero_amount_component_written",
    "test_next_profit_readers",
    "test_parallel_snapshot_replay",
    "test_store_raw_dedups_by_hash_when_payload_emptied",
    "test_store_raw_does_not_match_prehash_rows_by_jsonb",
    "test_transactions_require_transaction_list",
]


pytestmark = [pytest.mark.domain_finance, pytest.mark.layer_integration]
