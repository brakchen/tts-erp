"""Context, reporting-calendar, fee-rate, and purchase-cost resolution."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE
from tts_erp_v2.analytics.spu_profitability._sql import (
    _SQL_SHOP_FEE_RATES,
    _SQL_SHOP_FEE_TABLE_EXISTS,
)
from tts_erp_v2.analytics.spu_profitability._types import (
    CostSource,
    FxBasis,
    FxRateUnavailable,
    ShopFeeRateEntry,
    ShopFeeRateEstimate,
    UnitCost,
)
from tts_erp_v2.commerce.shop_access import (
    authorized_shop_clause,
    require_authorized_shop,
)
from tts_erp_v2.db.constants import SHOP_FEE_RATE_CALCULATION_VERSION
from tts_erp_v2.fx.rates import load_rate_map
from tts_erp_v2.reporting.purchase_cost import (
    DEFAULT_PURCHASE_UNIT_COST_CNY,
    PurchasePrice,
    load_effective_purchase_prices,
)

log = logging.getLogger(__name__)

# ═════════════════════════════════════════════════════════════════════
# §3.1 模块抽取：常量（口径见 dashboard §4 + D9/D10 实测重定）
# ═════════════════════════════════════════════════════════════════════

# K1 默认 = 40 CNY/件（D1 拍板：原 K1=30 作废；≈ $5.95/件 @0.148823）
K1_DEFAULT_CNY = DEFAULT_PURCHASE_UNIT_COST_CNY
#: 缺采购价时每个 SPU 的单位成本兜底（金额 + 来源的唯一构造点）。
DEFAULT_UNIT_COST = UnitCost(K1_DEFAULT_CNY, CostSource.DEFAULT_K1)
# 平台佣金基线 r̂（dashboard D10 2026-09-06 实测重定）
# 2026-09-29 起为兜底值：reporting.shop_fee_rate_estimates 有当前口径实测行的
# 店铺使用近 180 天费率；analytics.shop_fee_rate 每 24h 重算。无新鲜实测样本
# 的店铺回退此基线。
FEE_RATE_BASELINE = Decimal("0.308")

_RATE_Q8 = Decimal("0.00000001")

# 售后/case 完结状态白名单（与旧实现一致）
_CASE_COMPLETED_STATUSES = (
    "CANCELLATION_REQUEST_COMPLETE",
    "RETURN_OR_REFUND_REQUEST_COMPLETE",
)

_TRACK_ACTION_CODE_OVERSEAS = 38301  # "Arrived in destination country/region"
_TRACK_ACTION_CODE_RETURNED_TO_SELLER = 80101
_TRACK_ACTION_CODE_DELIVERED = 50101  # "Your package was delivered!"
_DELIVERY_TERMINAL_ORDER_STATUSES = ("DELIVERED", "COMPLETED")
_DELIVERY_TERMINAL_SHIPMENT_STATUSES = ("DELIVERED",)

#: 店铺费率快照的最大有效期（天）。超过即视为过期并回退全局基线，job 长
#: 期未跑时不应继续用陈旧费率估算未结算净额。
MAX_ESTIMATE_AGE_DAYS = 7


# ═════════════════════════════════════════════════════════════════════
# 工具函数
# ═════════════════════════════════════════════════════════════════════


def _resolve_fx_basis(sess: Session) -> FxBasis:
    """Load the mandatory database FX snapshot used by one calculation."""
    rm = load_rate_map(sess, base_code="USD")
    if rm is None or not {"VND", "CNY"} <= set(rm.rates):
        raise FxRateUnavailable(
            "USD exchange-rate snapshot must contain both VND and CNY"
        )
    cny_rate = rm.rates["CNY"]
    vnd_rate = rm.rates["VND"]
    if (
        not cny_rate.is_finite()
        or not vnd_rate.is_finite()
        or cny_rate <= 0
        or vnd_rate <= 0
    ):
        raise FxRateUnavailable(
            "USD exchange-rate snapshot must contain finite positive rates"
        )
    cny_usd = (Decimal(1) / cny_rate).quantize(_RATE_Q8, rounding=ROUND_HALF_UP)
    return FxBasis(
        snapshot_id=rm.snapshot_id,
        usd_cny=cny_rate,
        cny_usd=cny_usd,
        usd_vnd=vnd_rate,
        as_of=rm.upstream_last_update,
    )


def _vnd_per_cny(fx: FxBasis) -> Decimal:
    """VND per CNY of one FX snapshot.

    Same expression (and therefore the same Decimal) as the second element of
    :func:`_resolve_conversion_rates`, so a caller that already resolved the
    snapshot can reuse it without reading the FX tables again.
    """
    return fx.usd_vnd / fx.usd_cny


def _resolve_conversion_rates(sess: Session) -> tuple[Decimal, Decimal]:
    """Return exact USD→CNY and VND-per-CNY rates from one snapshot."""
    basis = _resolve_fx_basis(sess)
    return basis.usd_cny, _vnd_per_cny(basis)


def _shop_reporting_timezone(
    sess: Session, *, shop_pk: int | None
) -> tzinfo:
    """Use the Vietnam calendar for every scope, retaining shop authorization."""
    if shop_pk is not None:
        require_authorized_shop(sess, shop_pk=shop_pk)
    return REPORTING_TIMEZONE


def _window_dates(
    w_start: date | None,
    w_end: date | None,
    reporting_timezone: tzinfo = REPORTING_TIMEZONE,
) -> tuple[datetime | None, datetime | None]:
    """Convert inclusive local dates to half-open UTC timestamp bounds."""
    ws_dt = (
        datetime.combine(w_start, time.min, tzinfo=reporting_timezone).astimezone(UTC)
        if w_start
        else None
    )
    we_dt = (
        datetime.combine(
            w_end + timedelta(days=1), time.min, tzinfo=reporting_timezone
        ).astimezone(UTC)
        if w_end
        else None
    )
    return ws_dt, we_dt


def _ad_window_dates(
    w_start: date | None, w_end: date | None
) -> tuple[date | None, date | None]:
    """Return inclusive UI dates as half-open DATE bounds for daily ad facts."""
    return w_start, w_end + timedelta(days=1) if w_end else None


def _spu_pk_exists(sess: Session, spu_pk: int) -> bool:
    row = sess.execute(
        text(
            "SELECT 1 FROM commerce.products_spu p JOIN commerce.shops s ON s.id = p.shop_pk "
            "WHERE p.id = :pk AND " + authorized_shop_clause("s")
        ),
        {"pk": spu_pk},
    ).first()
    return row is not None


def _load_shop_fee_estimates(
    sess: Session,
) -> dict[int, ShopFeeRateEstimate]:
    """加载每店最新费率快照：``{shop_pk: ShopFeeRateEstimate}``。

    表不存在（迁移未跑）时按空 map 处理，全量回退全局基线，读路径不因
    快照表缺失而失败（存在性用 ``to_regclass`` 探测，不走异常）。
    """
    if not sess.execute(_SQL_SHOP_FEE_TABLE_EXISTS).scalar():
        log.warning(
            "reporting.shop_fee_rate_estimates missing (migration not applied?); "
            "falling back to baseline %s",
            FEE_RATE_BASELINE,
        )
        return {}
    rows = (
        sess.execute(
            _SQL_SHOP_FEE_RATES,
            {"calculation_version": SHOP_FEE_RATE_CALCULATION_VERSION},
        )
        .mappings()
        .all()
    )
    return _fee_estimates_from_rows(rows)


def _fee_estimates_from_rows(
    rows: Sequence[Mapping[str, Any]],
) -> dict[int, ShopFeeRateEstimate]:
    # 这里不再套 int()：列值是 psycopg 直接返回的 Python int/Decimal，
    # 多余的类型转换还会触发 pi-lens 的 unchecked-throwing-call-python。
    return {
        r["shop_pk"]: ShopFeeRateEstimate(
            calculated_on=r["calculated_on"],
            calculated_at=r["calculated_at"],
            lookback_days=r["lookback_days"],
            fee_rate=Decimal(r["fee_rate"]),
            kept_order_count=r["kept_order_count"],
            kept_line_gmv=Decimal(r["kept_line_gmv"]),
            window_line_gmv=Decimal(r["window_line_gmv"]),
            kept_share=Decimal(r["kept_share"]),
            total_fee=Decimal(r["total_fee"]),
            currency=r["currency"],
        )
        for r in rows
    }


def _resolve_shop_fee(
    shop_pk: int,
    *,
    shop_name: str | None,
    estimates: dict[int, ShopFeeRateEstimate],
    fresh_before: date,
) -> ShopFeeRateEntry:
    """解析单店费率：未过期实测快照 > 全局基线。"""
    estimate = estimates.get(shop_pk)
    if estimate is not None and estimate.calculated_on >= fresh_before:
        return ShopFeeRateEntry(
            shop_pk=shop_pk,
            shop_name=shop_name,
            fee_rate=estimate.fee_rate,
            source="shop_estimate",
            estimate=estimate,
        )
    return ShopFeeRateEntry(
        shop_pk=shop_pk,
        shop_name=shop_name,
        fee_rate=FEE_RATE_BASELINE,
        source="baseline",
        fallback_reason="no_estimate" if estimate is None else "stale_estimate",
    )


# ═════════════════════════════════════════════════════════════════════
# 成本批量解析
# ═════════════════════════════════════════════════════════════════════


def _resolve_costs_batch(
    sess: Session, spu_pks: list[int]
) -> dict[int, UnitCost]:
    """批量读取统一采购价；缺价时保留现有 40 CNY/件估算兜底。"""
    if not spu_pks:
        return {}
    return _costs_from_prices(load_effective_purchase_prices(sess, spu_pks), spu_pks)


def _costs_from_prices(
    prices: Mapping[int, PurchasePrice],
    spu_pks: list[int],
) -> dict[int, UnitCost]:
    out = {
        pk: UnitCost(price.unit_cost, CostSource.PURCHASE_PRICE)
        for pk, price in prices.items()
    }

    for pk in spu_pks:
        if pk not in out:
            out[pk] = DEFAULT_UNIT_COST

    return out
