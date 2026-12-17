"""GET /v2/analytics/spu-roi 价格统计（priceStats / priceCoverage）契约测试。

口径唯一真相 = docs/business/spu-profitability.md（已付款白名单、经营窗口、
退款不擦除历史成交价）+ docs/design/spu-price-statistics.md（六指标 wire 契约）。
数学内核 = tts_erp_v2/analytics/spu_profitability/_price_math.py（件数加权）。

本文件锁定（全部经真实隔离测试库 + 真实 FastAPI 路由）：
1. 六指标 purchase/originalSale/paid × mean/median 都是件数加权，不是行均值；
2. 范围 = 店铺 + 已应用 SPU 范围 + 经营窗口内已付款商品件（排除未付款/挂起/
   取消/赠品/未知赠品/非法数量/无观察），并为每个排除原因出零计数；
3. q / sort / limit / offset 只影响 items，不动 totals 与全 scope 重聚合；
4. 无样本 → null（绝不 0），显式 0 是有效观察；wire 金额四位小数字符串；
5. 同一汇率快照换算 CNY；无法验证的币种 → 503 PRICE_FX_UNAVAILABLE；
6. 后续退款/全损不擦除历史 paid 观察；payment.total_amount 与妙手价格不参与；
7. 只有最新的 canonical 观察生效，旧观察只留在审计历史；
8. spu-roi 与 scope=focused / spu_ids 口径一致。

数据隔离：共享 api conftest 只自动 wipe shops/products_spu/manual_costs/
api_keys；本模块自清其余 TEST_ 行（observations → lines → orders → raw →
miaoshou → focused），module autouse 前后各 wipe 一次。
"""


from __future__ import annotations

from tests.api._price_stats_aggregation import (
    test_price_stats_coverage_isolation_is_per_spu,
    test_price_stats_empty_scope_keeps_items_empty_and_shop_wide_totals,
    test_price_stats_exclude_unpaid_on_hold_cancelled_gift_and_unknown,
    test_price_stats_no_samples_for_missing_observation,
    test_price_stats_odd_even_median_zero_and_missing,
    test_price_stats_weighted_mean_and_median_not_row_average,
)
from tests.api._price_stats_capability import (
    FxBasis,
    PriceCoverageStatus,
    PriceStatsBasis,
    PriceStatsRequest,
    _observed_null_price_fixture,
    _price_stats,
    read_price_stats,
    test_price_stats_fields_omitted_when_observation_table_missing,
    test_price_stats_observed_null_native_price_returns_200,
    test_read_price_stats_null_native_price_is_invalid_not_observed,
)
from tests.api._price_stats_fx_observations import (
    select,
    test_later_refund_keeps_paid_price_observation,
    test_newest_canonical_observation_wins_over_older_valid_price,
    test_price_stats_fx_conversion_uses_snapshot_rates,
    test_price_stats_unverifiable_currency_returns_503,
)
from tests.api._price_stats_support import (
    _Q4,
    DAY,
    FX_SEED_TS,
    NEXT_DAY,
    NEXT_ORDER_TS,
    ORDER_TS,
    PAID_STATUS,
    ROUND_HALF_UP,
    USD_CNY,
    USD_VND,
    UTC,
    Any,
    ChannelAccount,
    ChannelProduct,
    Credentials,
    Decimal,
    ManualProductCost,
    MiaoshouPurchasePrice,
    RawRecord,
    SalesOrder,
    SalesOrderLine,
    SalesOrderLinePriceObservation,
    Session,
    _commit,
    _del_fx,
    _fx_snapshot,
    _get,
    _items,
    _metric,
    _seed_case,
    _seed_fx,
    _seed_line,
    _seed_manual_cost,
    _seed_miaoshou_price,
    _seed_observation,
    _seed_order,
    _seed_raw_record,
    _seed_shop,
    _seed_spu,
    _wipe,
    _wipe_price_rows,
    authorize_test_shop,
    datetime,
    hashlib,
    m4,
    pytest,
    pytestmark,
    text,
)
from tests.api._price_stats_window import (
    test_price_stats_follow_operating_window_by_order_time,
    test_price_stats_ignore_payment_total_and_miaoshou_prices,
    test_price_stats_invariant_under_search_sort_and_pagination,
)
from tests.api._price_stats_wire import (
    PRICE_COVERAGE_KEYS,
    PRICE_METRIC_KEYS,
    PRICE_SORTS,
    PRICE_SOURCES,
    PRICE_STATUSES,
    FocusedSpu,
    test_price_sort_identifiers_nulls_last_and_meta,
    test_price_stats_match_focused_and_exact_spu_scope,
    test_price_stats_wire_shape_types_and_enums,
)

__all__ = [
    "DAY",
    "FX_SEED_TS",
    "NEXT_DAY",
    "NEXT_ORDER_TS",
    "ORDER_TS",
    "PAID_STATUS",
    "PRICE_COVERAGE_KEYS",
    "PRICE_METRIC_KEYS",
    "PRICE_SORTS",
    "PRICE_SOURCES",
    "PRICE_STATUSES",
    "ROUND_HALF_UP",
    "USD_CNY",
    "USD_VND",
    "UTC",
    "_Q4",
    "Any",
    "ChannelAccount",
    "ChannelProduct",
    "Credentials",
    "Decimal",
    "FocusedSpu",
    "FxBasis",
    "ManualProductCost",
    "MiaoshouPurchasePrice",
    "PriceCoverageStatus",
    "PriceStatsBasis",
    "PriceStatsRequest",
    "RawRecord",
    "SalesOrder",
    "SalesOrderLine",
    "SalesOrderLinePriceObservation",
    "Session",
    "_commit",
    "_del_fx",
    "_fx_snapshot",
    "_get",
    "_items",
    "_metric",
    "_observed_null_price_fixture",
    "_price_stats",
    "_seed_case",
    "_seed_fx",
    "_seed_line",
    "_seed_manual_cost",
    "_seed_miaoshou_price",
    "_seed_observation",
    "_seed_order",
    "_seed_raw_record",
    "_seed_shop",
    "_seed_spu",
    "_wipe",
    "_wipe_price_rows",
    "authorize_test_shop",
    "datetime",
    "hashlib",
    "m4",
    "pytest",
    "pytestmark",
    "read_price_stats",
    "select",
    "test_later_refund_keeps_paid_price_observation",
    "test_newest_canonical_observation_wins_over_older_valid_price",
    "test_price_sort_identifiers_nulls_last_and_meta",
    "test_price_stats_coverage_isolation_is_per_spu",
    "test_price_stats_empty_scope_keeps_items_empty_and_shop_wide_totals",
    "test_price_stats_exclude_unpaid_on_hold_cancelled_gift_and_unknown",
    "test_price_stats_fields_omitted_when_observation_table_missing",
    "test_price_stats_follow_operating_window_by_order_time",
    "test_price_stats_fx_conversion_uses_snapshot_rates",
    "test_price_stats_ignore_payment_total_and_miaoshou_prices",
    "test_price_stats_invariant_under_search_sort_and_pagination",
    "test_price_stats_match_focused_and_exact_spu_scope",
    "test_price_stats_no_samples_for_missing_observation",
    "test_price_stats_observed_null_native_price_returns_200",
    "test_price_stats_odd_even_median_zero_and_missing",
    "test_price_stats_unverifiable_currency_returns_503",
    "test_price_stats_weighted_mean_and_median_not_row_average",
    "test_price_stats_wire_shape_types_and_enums",
    "test_read_price_stats_null_native_price_is_invalid_not_observed",
    "text",
]
