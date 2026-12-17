"""TDD tests for jobs.tiktok.orders — incremental order sync.

The orders job is the canonical incremental sync:

* Reads ``integration.sync_cursors.cursor_epoch_ms`` for scope=shop_id
  (None on first run).
* POSTs ``/order/202309/orders/search`` with ``update_time_ge`` =
  watermark/1000 (the cursor stores ms; the upstream API wants s).
* Walks every page via ``next_page_token``.
* For each order:
  - Stores the raw JSON in ``integration.raw_records``.
  - Upserts ``commerce.sales_orders`` + ``commerce.sales_order_lines``.
  - On parse failure: writes ``integration.sync_issues``, continues.
* Writes the max ``update_time`` (in ms) seen back to the cursor.

The proxy layer is mocked with a :class:`FakeProxy` that returns
scripted responses keyed on the upstream page state.
"""


from __future__ import annotations

from tests.jobs_tiktok._orders_fixtures import (
    Any,
    ChannelAccount,
    Credentials,
    FakeProxy,
    _make_channel_account,
    _make_credential,
    _order_payload,
)
from tests.jobs_tiktok._orders_shipment_stubs import (
    Shipment,
    test_orders_does_not_write_shipment_stub_without_tracking_number,
    test_orders_shipment_stub_synthesizes_package_id_from_order_id,
    test_orders_writes_shipment_stub_from_first_package,
)
from tests.jobs_tiktok._orders_sync import (
    ChannelProduct,
    RawRecord,
    SalesOrder,
    SalesOrderLine,
    SyncIssue,
    SyncJob,
    invoke_seeded_job,
    orders_job,
    pytest,
    run_orders,
    run_with_sync_job,
    select,
    test_orders_empty_response_is_a_noop,
    test_orders_first_run_writes_raw_records_and_normalized_rows,
    test_orders_line_links_spu_when_catalog_known,
    test_orders_line_without_quantity_defaults_to_one,
    test_orders_non_zero_upstream_code_fails_sync_job,
    test_orders_parse_failure_writes_sync_issue_continues,
    test_orders_re_upsert_is_idempotent,
    test_orders_second_run_advances_watermark_only,
    watermarks,
)

__all__ = [
    "Any",
    "ChannelAccount",
    "ChannelProduct",
    "Credentials",
    "FakeProxy",
    "RawRecord",
    "SalesOrder",
    "SalesOrderLine",
    "Shipment",
    "SyncIssue",
    "SyncJob",
    "_make_channel_account",
    "_make_credential",
    "_order_payload",
    "invoke_seeded_job",
    "orders_job",
    "pytest",
    "run_orders",
    "run_with_sync_job",
    "select",
    "test_orders_does_not_write_shipment_stub_without_tracking_number",
    "test_orders_empty_response_is_a_noop",
    "test_orders_first_run_writes_raw_records_and_normalized_rows",
    "test_orders_line_links_spu_when_catalog_known",
    "test_orders_line_without_quantity_defaults_to_one",
    "test_orders_non_zero_upstream_code_fails_sync_job",
    "test_orders_parse_failure_writes_sync_issue_continues",
    "test_orders_re_upsert_is_idempotent",
    "test_orders_second_run_advances_watermark_only",
    "test_orders_shipment_stub_synthesizes_package_id_from_order_id",
    "test_orders_writes_shipment_stub_from_first_package",
    "watermarks",
]


pytestmark = [pytest.mark.domain_commerce, pytest.mark.layer_integration]
