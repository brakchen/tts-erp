"""Projection scope counts and aggregation for SPU profitability."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any

from tts_erp_v2.analytics.spu_profitability import _formula_v10  # noqa: F401  # 2026-12-13 统计投影下线：公式调用注释保留，待恢复
from tts_erp_v2.analytics.spu_profitability._assembly import assemble_projection
from tts_erp_v2.analytics.spu_profitability._assembly import row_int as _row_int
from tts_erp_v2.analytics.spu_profitability._formula_v10 import (
    FormulaOutput,
    ProjectionInput,
)
from tts_erp_v2.analytics.spu_profitability._types import ShopFeeRateEntry

#: 合并投影语句的全范围行（spu_pk 为空）提供的 scope 计数列。
#: 与旧 _SQL_ROI_PROJECTION_SCOPE_COUNTS 的输出列逐条同名同义，顺序即旧顺序；
#: 只暴露这些列，合并前后消费者的键集合与取值类型完全一致。
_PROJECTION_SCOPE_COUNT_COLUMNS = (
    "projection_basis_order_count",
    "projection_terminal_basis_order_count",
    "projection_terminal_full_loss_order_count",
    "projection_completed_basis_order_count",
    "projection_completed_full_loss_order_count",
    "projection_delivered_basis_order_count",
    "projection_delivered_full_loss_order_count",
    "current_strict_full_loss_order_count",
    "current_strict_full_loss_qty",
    "current_strict_full_loss_cancelled_qty",
    "unsettled_order_count",
    "full_loss_exposure_unsettled_order_count",
    "confirmed_unsettled_full_loss_order_count",
    "confirmed_full_loss_exposure_order_count",
    "unresolved_unsettled_order_count",
    "unresolved_full_loss_exposure_order_count",
)


def _projection_scope_counts(
    rows: Iterable[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Pick the all-scope row out of the merged projection read.

    ``_SQL_ROI_PROJECTION`` groups by ``GROUPING SETS ((spu_pk), ())``: the
    per-SPU rows keep their SPU and the all-scope row has ``spu_pk IS NULL``.
    That row carries the same counters the old standalone scope-counts
    statement produced, so only the columns that statement exposed are
    returned and the consumer sees the same keys, values and types as before.
    """
    for row in rows:
        if row["spu_pk"] is None:
            return {name: row[name] for name in _PROJECTION_SCOPE_COUNT_COLUMNS}
    return None


def _projection_scope_aggregate(
    *,
    cats: list[dict[str, Any]],
    current_by_spu: dict[int, FormulaOutput],
    shop_fee: dict[int, ShopFeeRateEntry],
    vnd_per_cny: Decimal,
    projection_map: Mapping[int, Mapping[str, Any]],
    projection_counts_row: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Aggregate the full selection using already-read facts and current formulas.

    Mature sample facts stay independent in ``projection_map`` while current
    facts and unsettled forecast targets follow the reporting dates. SPUs with
    no current activity still contribute to the mature sample.
    """
    int_fields = {
        "projection_basis_order_count",
        "projection_basis_qty",
        "projection_terminal_basis_order_count",
        "projection_terminal_full_loss_order_count",
        "projection_terminal_full_loss_qty",
        "projection_completed_basis_order_count",
        "projection_completed_full_loss_order_count",
        "projection_delivered_basis_order_count",
        "projection_delivered_full_loss_order_count",
        "unsettled_order_count",
        "confirmed_unsettled_full_loss_order_count",
        "unresolved_unsettled_order_count",
        "full_loss_exposure_unsettled_order_count",
        "confirmed_full_loss_exposure_order_count",
        "unresolved_full_loss_exposure_order_count",
    }
    sum_fields = {
        name: (0 if name in int_fields else Decimal(0))
        for name in ProjectionInput.__dataclass_fields__
    }
    sum_fields.update(
        {
            "confirmed_unsettled_full_loss_qty": Decimal(0),
            "confirmed_full_loss_exposure_qty": Decimal(0),
            "unresolved_unsettled_qty": Decimal(0),
            "unresolved_full_loss_exposure_qty": Decimal(0),
            "projection_basis_qty": Decimal(0),
            "projection_terminal_full_loss_qty": Decimal(0),
            "projection_basis_sales_cny": Decimal(0),
            "projection_basis_refund_amount_cny": Decimal(0),
            "projection_terminal_basis_sales_cny": Decimal(0),
            "projection_terminal_full_loss_sales_cny": Decimal(0),
        }
    )
    extra = {
        "full_loss_exposure_unsettled_sales_cny": Decimal(0),
        "confirmed_unsettled_refund_amount_cny": Decimal(0),
        "confirmed_full_loss_exposure_refund_amount_cny": Decimal(0),
        "unresolved_unsettled_sales_cny": Decimal(0),
    }

    for cat in cats:
        pk = int(cat["spu_pk"])
        # 原始投影行 → ProjectionInput 的转换由 _assembly 单一所有；
        # scope 口径只是把逐 SPU 输入求和后走同一个纯公式。
        assembled = assemble_projection(
            projection_map.get(pk),
            formula=current_by_spu[pk],
            fee_rate=shop_fee[int(cat["shop_pk"])].fee_rate,
            vnd_per_cny=vnd_per_cny,
        )
        for name in sum_fields:
            sum_fields[name] += getattr(assembled.input, name)
        extra["full_loss_exposure_unsettled_sales_cny"] += (
            assembled.full_loss_exposure_unsettled_sales_cny
        )
        extra["confirmed_unsettled_refund_amount_cny"] += (
            assembled.confirmed_unsettled_refund_amount_cny
        )
        extra["confirmed_full_loss_exposure_refund_amount_cny"] += (
            assembled.confirmed_full_loss_exposure_refund_amount_cny
        )
        extra["unresolved_unsettled_sales_cny"] += (
            assembled.unresolved_unsettled_sales_cny
        )

    if projection_counts_row is not None:
        for name in int_fields:
            if name in projection_counts_row:
                sum_fields[name] = _row_int(projection_counts_row[name])

    # 2026-12-13 统计投影下线（逻辑保留待恢复）：不再对聚合输入做未来损益预测，
    # 只保留未结/风险敞口等当前事实的求和与 scope 行覆盖。
    # projection = _formula_v10.calculate_projection(
    #     ProjectionInput(**cast(dict[str, Any], sum_fields))
    # )
    fields_out: dict[str, Any] = {
        # 统计投影下线：状态与预测输出键保留但置 None（ProfitabilityTotals 经
        # **fields_out 构造，键集合必须完整）。
        "projection_status": None,
        "projection_basis_order_count": sum_fields["projection_basis_order_count"],
        "projection_basis_qty": int(sum_fields["projection_basis_qty"]),
        "projection_basis_sales": sum_fields["projection_basis_sales_cny"],
        "projection_basis_refund_amount": sum_fields[
            "projection_basis_refund_amount_cny"
        ],
        "projection_terminal_basis_order_count": sum_fields[
            "projection_terminal_basis_order_count"
        ],
        "projection_terminal_basis_sales": sum_fields[
            "projection_terminal_basis_sales_cny"
        ],
        "projection_terminal_full_loss_sales": sum_fields[
            "projection_terminal_full_loss_sales_cny"
        ],
        "projection_terminal_full_loss_order_count": sum_fields[
            "projection_terminal_full_loss_order_count"
        ],
        "projection_terminal_full_loss_qty": int(
            sum_fields["projection_terminal_full_loss_qty"]
        ),
        "projection_completed_basis_order_count": sum_fields[
            "projection_completed_basis_order_count"
        ],
        "projection_completed_full_loss_order_count": sum_fields[
            "projection_completed_full_loss_order_count"
        ],
        "projection_delivered_basis_order_count": sum_fields[
            "projection_delivered_basis_order_count"
        ],
        "projection_delivered_full_loss_order_count": sum_fields[
            "projection_delivered_full_loss_order_count"
        ],
        "unsettled_order_count": sum_fields["unsettled_order_count"],
        "delivered_unsettled_order_count": max(
            0,
            sum_fields["unsettled_order_count"]
            - sum_fields["full_loss_exposure_unsettled_order_count"],
        ),
        "full_loss_exposure_unsettled_order_count": sum_fields[
            "full_loss_exposure_unsettled_order_count"
        ],
        "full_loss_exposure_unsettled_sales": extra[
            "full_loss_exposure_unsettled_sales_cny"
        ],
        "confirmed_full_loss_exposure_order_count": sum_fields[
            "confirmed_full_loss_exposure_order_count"
        ],
        "confirmed_full_loss_exposure_qty": int(
            sum_fields["confirmed_full_loss_exposure_qty"]
        ),
        "confirmed_full_loss_exposure_refund_amount": extra[
            "confirmed_full_loss_exposure_refund_amount_cny"
        ],
        "unresolved_unsettled_order_count": sum_fields[
            "unresolved_unsettled_order_count"
        ],
        "unresolved_full_loss_exposure_order_count": sum_fields[
            "unresolved_full_loss_exposure_order_count"
        ],
        "unresolved_unsettled_qty": int(sum_fields["unresolved_unsettled_qty"]),
        "unresolved_full_loss_exposure_qty": int(
            sum_fields["unresolved_full_loss_exposure_qty"]
        ),
        "unresolved_unsettled_sales": extra["unresolved_unsettled_sales_cny"],
        "confirmed_unsettled_refund_amount": extra[
            "confirmed_unsettled_refund_amount_cny"
        ],
        "confirmed_unsettled_full_loss_order_count": sum_fields[
            "confirmed_unsettled_full_loss_order_count"
        ],
        "confirmed_unsettled_full_loss_qty": int(
            sum_fields["confirmed_unsettled_full_loss_qty"]
        ),
        # 统计投影下线：成熟样本率与全部 projected_* 预测值不再产出，置 None。
        # "projection_refund_amount_rate": projection.refund_amount_rate,
        "projection_refund_amount_rate": None,
        # "completed_full_loss_rate": projection.completed_full_loss_rate,
        "completed_full_loss_rate": None,
        # "delivered_full_loss_rate": projection.delivered_full_loss_rate,
        "delivered_full_loss_rate": None,
        # "projected_future_refund_amount": projection.projected_future_refund_amount_cny,
        "projected_future_refund_amount": None,
        # "projected_terminal_refund_amount": projection.projected_terminal_refund_amount_cny,
        "projected_terminal_refund_amount": None,
        # "projected_future_full_loss_order_count": projection.projected_future_full_loss_order_count,
        "projected_future_full_loss_order_count": None,
        # "projected_future_full_loss_qty": projection.projected_future_full_loss_qty,
        "projected_future_full_loss_qty": None,
        # "projected_terminal_full_loss_qty": projection.projected_terminal_full_loss_qty,
        "projected_terminal_full_loss_qty": None,
        # "projected_full_loss_cost": projection.projected_full_loss_cost_cny,
        "projected_full_loss_cost": None,
        # "projected_unsettled_net": projection.projected_unsettled_net_cny,
        "projected_unsettled_net": None,
        # "projected_net_revenue": projection.projected_net_revenue_cny,
        "projected_net_revenue": None,
        # "projected_net_profit": projection.projected_net_profit_cny,
        "projected_net_profit": None,
        # "projected_roi_real": projection.projected_roi_real,
        "projected_roi_real": None,
        # "projected_roi_breakeven": projection.projected_roi_breakeven,
        "projected_roi_breakeven": None,
        # "projected_nc_prime": projection.projected_nc_prime_cny,
        "projected_nc_prime": None,
        # "projected_cogs_kept": projection.projected_cogs_kept_cny,
        "projected_cogs_kept": None,
        # "projected_ad_gmv": projection.projected_ad_gmv_cny,
        "projected_ad_gmv": None,
        # "projected_ad_system_actual_roi": projection.projected_ad_system_actual_roi,
        "projected_ad_system_actual_roi": None,
        # "projected_ad_system_max_ad_spend": projection.projected_ad_system_max_ad_spend_cny,
        "projected_ad_system_max_ad_spend": None,
        # "projected_ad_system_breakeven_roi": projection.projected_ad_system_breakeven_roi,
        "projected_ad_system_breakeven_roi": None,
    }
    return fields_out
