"""TDD tests for jobs.tiktok.logistics — tracking events for shipped orders.

The job sources targets from ``fulfillment.shipments`` and pulls the per-order tracking list from
``GET /fulfillment/202309/orders/{order_id}/tracking``. Response shape
follows the legacy v1 contract:

    {"code": 0, "data": {"tracking": [{"action_code", "description",
                                        "update_time_millis", ...}]}}
"""


from __future__ import annotations

from tests.jobs_tiktok._logistics_fixtures import (
    Any,
    ChannelAccount,
    Credentials,
    FakeProxy,
    RawRecord,
    SalesOrder,
    _expected_payload_hash,
    _make_account_with_order,
    _seed_orders_raw_record,
    _tracking_payload,
    hashlib,
    json,
    select,
)
from tests.jobs_tiktok._logistics_full_sweep import (
    pytest,
    test_batch_accounting,
    test_full_sweep_publishes_after_last_order,
    test_invalid_tracking_never_publishes,
    test_logistics_status_write_explicitly_touches_updated_at,
    test_rate_limit_audit,
    test_reconciliation_rejects_wrong_membership,
    test_replacement_tracking_and_unstubbed_siblings_require_fetch,
    test_snapshot_cancellation_requires_all_evidence,
    test_targets_are_oldest_first_and_deduplicated_by_order,
    test_terminal_recheck_and_new_membership,
    test_three_shop_missing_to_partial_to_full,
    test_tracking_always_uses_shipments,
)
from tests.jobs_tiktok._logistics_tracking import (
    UTC,
    Shipment,
    SyncIssue,
    TrackingEvent,
    datetime,
    invoke_seeded_job,
    logistics_job,
    run_with_sync_job,
    test_logistics_classifies_delivered_status,
    test_logistics_dedupes_duplicate_raw_records,
    test_logistics_excludes_other_shops_orders,
    test_logistics_excludes_terminal_status_orders,
    test_logistics_fetch_events_disabled_skips_tracking,
    test_logistics_ignores_raw_orders_without_a_sales_order,
    test_logistics_skips_orders_without_tracking_number,
    test_logistics_synthesizes_package_id_from_order_id,
    test_logistics_writes_shipment_and_tracks_watermark,
    test_select_does_not_read_payload_for_unstubbed_orders,
    test_select_from_shipments_excludes_terminal_and_other_shops,
    test_select_tracking_targets_does_not_load_full_raw_record,
    test_select_tracking_targets_does_not_read_unstubbed_payload,
    test_upsert_shipment_explicitly_touches_updated_at,
    watermarks,
)

__all__ = [
    "UTC",
    "Any",
    "ChannelAccount",
    "Credentials",
    "FakeProxy",
    "RawRecord",
    "SalesOrder",
    "Shipment",
    "SyncIssue",
    "TrackingEvent",
    "_expected_payload_hash",
    "_make_account_with_order",
    "_seed_orders_raw_record",
    "_tracking_payload",
    "datetime",
    "hashlib",
    "invoke_seeded_job",
    "json",
    "logistics_job",
    "pytest",
    "run_with_sync_job",
    "select",
    "test_batch_accounting",
    "test_full_sweep_publishes_after_last_order",
    "test_invalid_tracking_never_publishes",
    "test_logistics_classifies_delivered_status",
    "test_logistics_dedupes_duplicate_raw_records",
    "test_logistics_excludes_other_shops_orders",
    "test_logistics_excludes_terminal_status_orders",
    "test_logistics_fetch_events_disabled_skips_tracking",
    "test_logistics_ignores_raw_orders_without_a_sales_order",
    "test_logistics_skips_orders_without_tracking_number",
    "test_logistics_status_write_explicitly_touches_updated_at",
    "test_logistics_synthesizes_package_id_from_order_id",
    "test_logistics_writes_shipment_and_tracks_watermark",
    "test_rate_limit_audit",
    "test_reconciliation_rejects_wrong_membership",
    "test_replacement_tracking_and_unstubbed_siblings_require_fetch",
    "test_select_does_not_read_payload_for_unstubbed_orders",
    "test_select_from_shipments_excludes_terminal_and_other_shops",
    "test_select_tracking_targets_does_not_load_full_raw_record",
    "test_select_tracking_targets_does_not_read_unstubbed_payload",
    "test_snapshot_cancellation_requires_all_evidence",
    "test_targets_are_oldest_first_and_deduplicated_by_order",
    "test_terminal_recheck_and_new_membership",
    "test_three_shop_missing_to_partial_to_full",
    "test_tracking_always_uses_shipments",
    "test_upsert_shipment_explicitly_touches_updated_at",
    "watermarks",
]


pytestmark = [pytest.mark.domain_logistics, pytest.mark.layer_integration]
