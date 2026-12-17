"""Coverage lift for ``tts_erp_v2/api/v2/commerce.py``.

Targets the previously-uncovered handler bodies (lines 114, 127,
160-165, 173-176, 187-197, 205-208, 219-220, 258-261, 272-273, 299-300
per the 2026-09-03 coverage report) plus the AGENTS.md §8 contract
that ``?shop_id=`` is silently ignored on v2 read endpoints.

Patterns reused from existing api/ tests:
- ``api_client`` / ``readonly_key`` fixtures from tests/api/conftest.py
  (FastAPI TestClient + auth header).
- TEST_-prefixed identifiers everywhere so the autouse ``_isolate_state``
  wipes them at teardown.
- Cleanup of tables the autouse doesn't cover (``products_sku``,
  ``sales_orders``, ``sales_order_lines``) goes through ``db_engine.begin()``
  directly, mirroring the analytics v2 contract test pattern.

Not in scope here: the role-gating tests already locked by
``tests/api/test_admin.py`` / ``test_spu_images.py`` — the commerce
router is all GETs classified ``readonly`` by middleware so a single
``readonly_key`` round-trip is enough.
"""

# 门面仅按原模块名字重导出子模块绑定，自别名是刻意的重导出写法（ruff: PLC0414 不适用）。
# ruff: noqa: PLC0414

from __future__ import annotations

from tests.api._commerce_endpoints import Decimal as Decimal
from tests.api._commerce_endpoints import (
    authorized_shop_clause as authorized_shop_clause,
)
from tests.api._commerce_endpoints import (
    test_channel_account_order_stats_empty as test_channel_account_order_stats_empty,
)
from tests.api._commerce_endpoints import (
    test_channel_account_order_stats_unknown_shop_is_404 as test_channel_account_order_stats_unknown_shop_is_404,
)
from tests.api._commerce_endpoints import (
    test_channel_account_order_stats_with_data as test_channel_account_order_stats_with_data,
)
from tests.api._commerce_endpoints import (
    test_get_channel_account_200_with_row as test_get_channel_account_200_with_row,
)
from tests.api._commerce_endpoints import (
    test_get_channel_account_404 as test_get_channel_account_404,
)
from tests.api._commerce_endpoints import (
    test_get_channel_product_200 as test_get_channel_product_200,
)
from tests.api._commerce_endpoints import (
    test_get_channel_product_404 as test_get_channel_product_404,
)
from tests.api._commerce_endpoints import (
    test_get_sales_order_200 as test_get_sales_order_200,
)
from tests.api._commerce_endpoints import (
    test_get_sales_order_404 as test_get_sales_order_404,
)
from tests.api._commerce_endpoints import (
    test_list_products_sku_empty as test_list_products_sku_empty,
)
from tests.api._commerce_endpoints import (
    test_list_products_sku_with_data as test_list_products_sku_with_data,
)
from tests.api._commerce_endpoints import (
    test_list_products_spu_filter_by_account as test_list_products_spu_filter_by_account,
)
from tests.api._commerce_endpoints import (
    test_list_products_spu_includes_cost_and_image_fields as test_list_products_spu_includes_cost_and_image_fields,
)
from tests.api._commerce_endpoints import (
    test_list_products_spu_search_is_backend_scoped as test_list_products_spu_search_is_backend_scoped,
)
from tests.api._commerce_endpoints import (
    test_list_products_spu_shop_id_is_silently_ignored as test_list_products_spu_shop_id_is_silently_ignored,
)
from tests.api._commerce_endpoints import (
    test_list_products_spu_with_data as test_list_products_spu_with_data,
)
from tests.api._commerce_endpoints import (
    test_list_sales_order_lines_empty as test_list_sales_order_lines_empty,
)
from tests.api._commerce_endpoints import (
    test_list_sales_order_lines_with_data as test_list_sales_order_lines_with_data,
)
from tests.api._commerce_endpoints import (
    test_list_sales_orders_filter_by_status as test_list_sales_orders_filter_by_status,
)
from tests.api._commerce_endpoints import (
    test_list_sales_orders_shop_id_is_silently_ignored as test_list_sales_orders_shop_id_is_silently_ignored,
)
from tests.api._commerce_endpoints import (
    test_list_sales_orders_with_data as test_list_sales_orders_with_data,
)
from tests.api._commerce_endpoints import (
    test_list_shops_filter_by_platform as test_list_shops_filter_by_platform,
)
from tests.api._commerce_endpoints import (
    test_list_shops_reports_backend_total as test_list_shops_reports_backend_total,
)
from tests.api._commerce_endpoints import (
    test_list_shops_shop_id_is_silently_ignored as test_list_shops_shop_id_is_silently_ignored,
)
from tests.api._commerce_endpoints import (
    test_list_shops_with_data as test_list_shops_with_data,
)
from tests.api._commerce_endpoints import (
    test_shops_anonymous_is_401 as test_shops_anonymous_is_401,
)
from tests.api._commerce_harness import Session as Session
from tests.api._commerce_harness import _seed_spu as _seed_spu
from tests.api._commerce_harness import _wipe as _wipe
from tests.api._commerce_harness import annotations as annotations
from tests.api._commerce_harness import authorize_test_shop as authorize_test_shop
from tests.api._commerce_harness import pytest as pytest
from tests.api._commerce_harness import pytestmark as pytestmark
from tests.api._commerce_harness import seed_commerce_rows as seed_commerce_rows
from tests.api._commerce_harness import text as text
from tests.api._commerce_products import _STATUS_SPUS as _STATUS_SPUS
from tests.api._commerce_products import _products_for_status as _products_for_status
from tests.api._commerce_products import _sort_products as _sort_products
from tests.api._commerce_products import seed_spu_one_ordered as seed_spu_one_ordered
from tests.api._commerce_products import seed_spus_statuses as seed_spus_statuses
from tests.api._commerce_products import seed_spus_with_times as seed_spus_with_times
from tests.api._commerce_products import (
    test_channel_products_exposes_total_count_header as test_channel_products_exposes_total_count_header,
)
from tests.api._commerce_products import (
    test_channel_products_filter_by_status as test_channel_products_filter_by_status,
)
from tests.api._commerce_products import (
    test_channel_products_filter_by_status_all_statuses_present as test_channel_products_filter_by_status_all_statuses_present,
)
from tests.api._commerce_products import (
    test_channel_products_filter_missing_manual_cost_on_server as test_channel_products_filter_missing_manual_cost_on_server,
)
from tests.api._commerce_products import (
    test_channel_products_has_orders_default_returns_all as test_channel_products_has_orders_default_returns_all,
)
from tests.api._commerce_products import (
    test_channel_products_has_orders_true_only_sold as test_channel_products_has_orders_true_only_sold,
)
from tests.api._commerce_products import (
    test_channel_products_sort_created_at_asc as test_channel_products_sort_created_at_asc,
)
from tests.api._commerce_products import (
    test_channel_products_sort_created_at_desc as test_channel_products_sort_created_at_desc,
)
from tests.api._commerce_products import (
    test_channel_products_sort_rejects_unknown_field as test_channel_products_sort_rejects_unknown_field,
)
from tests.api._commerce_products import (
    test_channel_products_sort_status_asc as test_channel_products_sort_status_asc,
)
from tests.api._commerce_products import (
    test_channel_products_sort_status_desc as test_channel_products_sort_status_desc,
)
from tests.api._commerce_products import (
    test_channel_products_sort_unit_cost_asc as test_channel_products_sort_unit_cost_asc,
)
from tests.api._commerce_products import (
    test_channel_products_sort_unit_cost_desc as test_channel_products_sort_unit_cost_desc,
)
from tests.api._commerce_products import (
    test_channel_products_sort_updated_at_desc as test_channel_products_sort_updated_at_desc,
)
