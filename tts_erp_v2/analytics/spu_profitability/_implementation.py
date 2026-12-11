"""Private PostgreSQL implementation for the v10 SPU profitability module.

This file owns fact queries, normalization, global order-level deduplication,
and evidence reads.  The pure business formula lives in
``_formula_v10.py``; request-level snapshot ownership lives in ``_snapshot.py``.
HTTP routes and wire formatting are intentionally absent.

The stable ``/v2/analytics/spu-roi`` name remains only in the adapter because it
is an existing client contract.  The canonical business rubric is
``docs/business/spu-profitability.md`` v10.
"""

from __future__ import annotations

from tts_erp_v2.analytics.spu_profitability import (
    _daily,
    _query_reader,  # noqa: F401 — re-export
)
from tts_erp_v2.analytics.spu_profitability._calendar import (  # noqa: F401 — re-export
    REPORTING_TIMEZONE,
)
from tts_erp_v2.analytics.spu_profitability._context import (
    _CASE_COMPLETED_STATUSES,  # noqa: F401 — re-export
    _DELIVERY_TERMINAL_ORDER_STATUSES,  # noqa: F401 — re-export
    _DELIVERY_TERMINAL_SHIPMENT_STATUSES,  # noqa: F401 — re-export
    _RATE_Q8,  # noqa: F401 — re-export
    _TRACK_ACTION_CODE_DELIVERED,  # noqa: F401 — re-export
    _TRACK_ACTION_CODE_OVERSEAS,  # noqa: F401 — re-export
    _TRACK_ACTION_CODE_RETURNED_TO_SELLER,  # noqa: F401 — re-export
    FEE_RATE_BASELINE,  # noqa: F401 — re-export
    K1_DEFAULT_CNY,  # noqa: F401 — re-export
    MAX_ESTIMATE_AGE_DAYS,  # noqa: F401 — re-export
    _ad_window_dates,  # noqa: F401 — re-export
    _costs_from_prices,  # noqa: F401 — re-export
    _fee_estimates_from_rows,  # noqa: F401 — re-export
    _load_shop_fee_estimates,  # noqa: F401 — re-export
    _resolve_conversion_rates,  # noqa: F401 — re-export
    _resolve_costs_batch,  # noqa: F401 — re-export
    _resolve_fx_basis,  # noqa: F401 — re-export
    _resolve_shop_fee,  # noqa: F401 — re-export
    _shop_reporting_timezone,  # noqa: F401 — re-export
    _spu_pk_exists,  # noqa: F401 — re-export
    _vnd_per_cny,  # noqa: F401 — re-export
    _window_dates,  # noqa: F401 — re-export
)
from tts_erp_v2.analytics.spu_profitability._daily_facts import (
    _daily_aggregates,  # noqa: F401 — re-export
    _daily_profit_rows,  # noqa: F401 — re-export
    _DailyAggregates,  # noqa: F401 — re-export
    _DailyFacts,  # noqa: F401 — re-export
    _read_daily_facts,  # noqa: F401 — re-export
    _read_daily_net_profit,  # noqa: F401 — re-export
    _read_daily_profit_and_roi,  # noqa: F401 — re-export
    _read_daily_roi,  # noqa: F401 — re-export
    _read_formula_constants,  # noqa: F401 — re-export
    _read_shop_daily_scope_counts,  # noqa: F401 — re-export
    _read_spu_daily_facts,  # noqa: F401 — re-export
    read_daily_scope_catalog,  # noqa: F401 — re-export
    read_wide_catalog,  # noqa: F401 — re-export
)
from tts_erp_v2.analytics.spu_profitability._formula_v10 import (
    calculate,  # noqa: F401 — re-export
    calculate_projection,  # noqa: F401 — re-export
)
from tts_erp_v2.analytics.spu_profitability._projection_scope import (
    _PROJECTION_SCOPE_COUNT_COLUMNS,  # noqa: F401 — re-export
    _projection_scope_aggregate,  # noqa: F401 — re-export
    _projection_scope_counts,  # noqa: F401 — re-export
)
from tts_erp_v2.analytics.spu_profitability._query_reader import (  # noqa: F401 — re-export
    ReadQuery,
)
from tts_erp_v2.analytics.spu_profitability._selection import (
    selected_spu_query,  # noqa: F401 — re-export
    wide_spu_query,  # noqa: F401 — re-export
)
from tts_erp_v2.analytics.spu_profitability._shop_daily import (
    ShopDailyProfitInputs,  # noqa: F401 — re-export
    _shop_daily_forecasts,  # noqa: F401 — re-export
    shop_daily_profit_inputs,  # noqa: F401 — re-export
)
from tts_erp_v2.analytics.spu_profitability._sql import (
    _AD_DELIVERY_NONE,  # noqa: F401 — re-export
    _RESOLVED_SHOP_FACTS,  # noqa: F401 — re-export
    _SQL_CURRENT_FULL_LOSS,  # noqa: F401 — re-export
    _SQL_CURRENT_FULL_LOSS_COLUMNS,  # noqa: F401 — re-export
    _SQL_ROI_AD,  # noqa: F401 — re-export
    _SQL_ROI_AD_DAILY,  # noqa: F401 — re-export
    _SQL_ROI_AD_STATUS,  # noqa: F401 — re-export
    _SQL_ROI_DATA_WINDOW,  # noqa: F401 — re-export
    _SQL_ROI_ORDER_SCOPE,  # noqa: F401 — re-export
    _SQL_ROI_ORDER_SCOPE_COLUMNS,  # noqa: F401 — re-export
    _SQL_ROI_ORDER_SCOPE_DAILY,  # noqa: F401 — re-export
    _SQL_ROI_ORDER_SCOPE_DAILY_SELECT_DAY,  # noqa: F401 — re-export
    _SQL_ROI_ORDER_SCOPE_FROM,  # noqa: F401 — re-export
    _SQL_ROI_ORDER_SCOPE_SELECT,  # noqa: F401 — re-export
    _SQL_ROI_PROJECTION,  # noqa: F401 — re-export
    _SQL_ROI_PROJECTION_BODY,  # noqa: F401 — re-export
    _SQL_ROI_PROJECTION_DAILY,  # noqa: F401 — re-export
    _SQL_ROI_PROJECTION_SCOPE_COUNTS_DAILY,  # noqa: F401 — re-export
    _SQL_ROI_PROJECTION_TAIL,  # noqa: F401 — re-export
    _SQL_ROI_REFUND_SCOPE,  # noqa: F401 — re-export
    _SQL_ROI_REFUND_SCOPE_DAILY,  # noqa: F401 — re-export
    _SQL_ROI_REFUND_SCOPE_FROM,  # noqa: F401 — re-export
    _SQL_ROI_REFUNDS,  # noqa: F401 — re-export
    _SQL_ROI_REFUNDS_COLUMNS,  # noqa: F401 — re-export
    _SQL_ROI_REFUNDS_DAILY,  # noqa: F401 — re-export
    _SQL_ROI_REFUNDS_DAILY_SELECT_DAY,  # noqa: F401 — re-export
    _SQL_ROI_REFUNDS_FROM,  # noqa: F401 — re-export
    _SQL_ROI_REFUNDS_SELECT,  # noqa: F401 — re-export
    _SQL_ROI_ROW_STATUS,  # noqa: F401 — re-export
    _SQL_ROI_ROW_STATUS_DAILY,  # noqa: F401 — re-export
    _SQL_ROI_SALES,  # noqa: F401 — re-export
    _SQL_ROI_SALES_AGGREGATES,  # noqa: F401 — re-export
    _SQL_ROI_SALES_BODY,  # noqa: F401 — re-export
    _SQL_ROI_SALES_DAILY,  # noqa: F401 — re-export
    _SQL_ROI_SALES_DAILY_DAY_COLUMN,  # noqa: F401 — re-export
    _SQL_ROI_SALES_DAILY_SELECT_DAY,  # noqa: F401 — re-export
    _SQL_ROI_SALES_DAILY_SO_JOIN,  # noqa: F401 — re-export
    _SQL_ROI_SALES_LINES_FROM,  # noqa: F401 — re-export
    _SQL_ROI_SALES_LINES_TAIL,  # noqa: F401 — re-export
    _SQL_ROI_SALES_SELECT,  # noqa: F401 — re-export
    _SQL_ROI_UNATTRIBUTED,  # noqa: F401 — re-export
    _SQL_ROI_WINDOW,  # noqa: F401 — re-export
    _SQL_SHOP_FEE_RATES,  # noqa: F401 — re-export
    _SQL_SHOP_FEE_TABLE_EXISTS,  # noqa: F401 — re-export
)
from tts_erp_v2.analytics.spu_profitability._window_query import (
    _query_spu_roi,  # noqa: F401 — re-export
    _scope_catalog_flags,  # noqa: F401 — re-export
)

# ═════════════════════════════════════════════════════════════════════
# 日维度事实读取（cockpit 日预聚合表的取数侧）
#
# 引擎仍然是公式的唯一所有者：这里只输出可加总的原生事实（日维度），
# 读取侧把同一 SPU 的日事实求和后仍调用本模块的 calculate()。
# ═════════════════════════════════════════════════════════════════════


# 窗口/投影参数构造、目录集合、(spu, day) 对齐与原生字段归一化已收口到
# 共享日事实核心 `_daily.py`；以下别名保持 impl 命名空间稳定（测试与
# 本模块既有调用点仍经 impl._* 访问），定义只有一份。
_scope_reporting_timezone = _daily.scope_reporting_timezone
_daily_scope_catalog = _daily.daily_scope_catalog
_wide_scope_catalog = _daily.wide_scope_catalog
_counting_scope_pks = _daily.counting_scope_pks
_daily_projection_params = _daily.daily_projection_params
