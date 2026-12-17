"""TDD contract tests: /v2/order-sync/* — Chrome 扩展订单/物流/结算数据同步。

端点契约：
1. POST /v2/order-sync/has-data — 批量查业务表存在性
2. POST /v2/order-sync/dumps — 接收 dump → inline 解析 → 写业务表 + plugin_logs 健康记录
3. POST /v2/order-sync/reconcile — 订单锚点与物流候选统一查询

auth 分类 = readwrite：匿名 401、readonly 403、readwrite 通过。

数据隔离：TEST_ 哨兵 shopId，autouse fixture 经 db_engine 直连清理。
"""


from __future__ import annotations


from tests.api._order_sync_auth_has_data import (
    test_dumps_anonymous_is_401 as test_dumps_anonymous_is_401,
    test_dumps_readonly_is_403 as test_dumps_readonly_is_403,
    test_has_data_400_on_invalid_domain as test_has_data_400_on_invalid_domain,
    test_has_data_anonymous_is_401 as test_has_data_anonymous_is_401,
    test_has_data_logistics_empty_db_returns_all_false as test_has_data_logistics_empty_db_returns_all_false,
    test_has_data_logistics_returns_true_after_dump as test_has_data_logistics_returns_true_after_dump,
    test_has_data_orders_empty_db_returns_all_false as test_has_data_orders_empty_db_returns_all_false,
    test_has_data_orders_returns_true_after_dump as test_has_data_orders_returns_true_after_dump,
    test_has_data_readonly_is_403 as test_has_data_readonly_is_403,
    test_has_data_statements_empty_db_returns_all_false as test_has_data_statements_empty_db_returns_all_false,
    test_has_data_statements_matches_requested_version as test_has_data_statements_matches_requested_version,
    test_has_data_statements_returns_true_after_dump as test_has_data_statements_returns_true_after_dump,
    test_reconcile_anonymous_is_401 as test_reconcile_anonymous_is_401,
    test_reconcile_readonly_is_403 as test_reconcile_readonly_is_403,
)
from tests.api._order_sync_dumps_payload import (
    test_dumps_after_sales_inserted as test_dumps_after_sales_inserted,
    test_dumps_after_sales_missing_cancellations_returns_422 as test_dumps_after_sales_missing_cancellations_returns_422,
    test_dumps_after_sales_with_malformed_cancellation_returns_422 as test_dumps_after_sales_with_malformed_cancellation_returns_422,
    test_dumps_empty_response_returns_422 as test_dumps_empty_response_returns_422,
    test_dumps_logistics_inserted as test_dumps_logistics_inserted,
    test_dumps_logistics_missing_package_list_returns_422 as test_dumps_logistics_missing_package_list_returns_422,
    test_dumps_logistics_with_malformed_package_returns_422 as test_dumps_logistics_with_malformed_package_returns_422,
    test_dumps_order_inserted as test_dumps_order_inserted,
    test_dumps_order_missing_main_orders_returns_422 as test_dumps_order_missing_main_orders_returns_422,
    test_dumps_order_with_malformed_main_order_returns_422 as test_dumps_order_with_malformed_main_order_returns_422,
    test_dumps_order_with_no_parsed_rows_is_not_reported_as_inserted as test_dumps_order_with_no_parsed_rows_is_not_reported_as_inserted,
    test_dumps_single_statement_object_inserted as test_dumps_single_statement_object_inserted,
    test_dumps_statement_list_inserted as test_dumps_statement_list_inserted,
    test_dumps_statement_missing_records_returns_422 as test_dumps_statement_missing_records_returns_422,
    test_dumps_statement_transaction_inserted as test_dumps_statement_transaction_inserted,
    test_dumps_statement_with_malformed_record_returns_422 as test_dumps_statement_with_malformed_record_returns_422,
)
from tests.api._order_sync_dumps_protocol import (
    test_dumps_400_on_invalid_domain as test_dumps_400_on_invalid_domain,
    test_dumps_400_on_malformed_json as test_dumps_400_on_malformed_json,
    test_dumps_database_failure_returns_retryable_500_envelope as test_dumps_database_failure_returns_retryable_500_envelope,
    test_dumps_health_counter_logs_failed_dump as test_dumps_health_counter_logs_failed_dump,
    test_dumps_health_counter_logs_successful_dump as test_dumps_health_counter_logs_successful_dump,
    test_dumps_invalid_domain_returns_400 as test_dumps_invalid_domain_returns_400,
    test_dumps_logistics_missing_main_order_id_returns_422 as test_dumps_logistics_missing_main_order_id_returns_422,
    test_dumps_new_order_domains_accept_explicit_empty_collections as test_dumps_new_order_domains_accept_explicit_empty_collections,
    test_dumps_new_order_domains_reject_missing_required_structures as test_dumps_new_order_domains_reject_missing_required_structures,
    test_dumps_order_history_requires_main_order_id as test_dumps_order_history_requires_main_order_id,
    test_dumps_order_idempotent_replay as test_dumps_order_idempotent_replay,
    test_dumps_parse_error_message_is_single_line_and_bounded as test_dumps_parse_error_message_is_single_line_and_bounded,
    test_dumps_parse_failure_rolls_back_partial_business_rows as test_dumps_parse_failure_rolls_back_partial_business_rows,
    test_dumps_protocol_version_1_accepts as test_dumps_protocol_version_1_accepts,
    test_dumps_protocol_version_required as test_dumps_protocol_version_required,
)
from tests.api._order_sync_reconcile import (
    _terminal_reason as _terminal_reason,
    test_logistics_terminal_rule_requires_code_or_exact_status as test_logistics_terminal_rule_requires_code_or_exact_status,
    test_reconcile_empty_db_returns_empty_orders_and_logistics as test_reconcile_empty_db_returns_empty_orders_and_logistics,
    test_reconcile_excludes_cancelled_main_order_status_from_logistics as test_reconcile_excludes_cancelled_main_order_status_from_logistics,
    test_reconcile_rejects_unknown_domain as test_reconcile_rejects_unknown_domain,
    test_reconcile_returns_order_anchors_and_terminal_logistics as test_reconcile_returns_order_anchors_and_terminal_logistics,
)
from tests.api._order_sync_support import (
    LOGISTICS_ORDER_ID as LOGISTICS_ORDER_ID,
    ORDER_ID_1 as ORDER_ID_1,
    ORDER_ID_2 as ORDER_ID_2,
    SHOP_ID as SHOP_ID,
    STATEMENT_ID_1 as STATEMENT_ID_1,
    STATEMENT_ID_2 as STATEMENT_ID_2,
    _CLEANUP_SQLS as _CLEANUP_SQLS,
    _after_sales_response as _after_sales_response,
    _cleanup_plugin_order_rows as _cleanup_plugin_order_rows,
    _dump_payload as _dump_payload,
    _logistics_response as _logistics_response,
    _order_response as _order_response,
    _order_response_with_main_status as _order_response_with_main_status,
    _statement_list_response as _statement_list_response,
    _statement_transaction_response as _statement_transaction_response,
    annotations as annotations,
    pytest as pytest,
    pytestmark as pytestmark,
    text as text,
    uuid as uuid,
)
