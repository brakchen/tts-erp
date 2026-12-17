"""SPU ROI 测试共享口径常量、清理/时钟 fixture 与在线汇率种子（由 tests/api/test_spu_roi_api.py 无损拆分而来）。"""


from __future__ import annotations

from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

import pytest

# 2026-12-13 统计投影下线（逻辑保留待恢复）：event 仅被注释保留的查询计数用例使用，
# 恢复时改回 `from sqlalchemy import event, text`。
from sqlalchemy import text

from tts_erp_v2.analytics.spu_profitability import _snapshot as profitability_snapshot

# ─── 口径常量(v7,与实现对齐；期望值推导用)─────────────────────────────
USD_VND = Decimal(26330)


USD_CNY = Decimal("6.7686473")


K1_CNY = Decimal(40)  # v7 D1: 原 30 → 40


FEE_BASELINE = Decimal("0.308")  # D10 实测重定


_Q4 = Decimal("0.0001")


_Q2 = Decimal("0.01")


# v7 框架常量（与实现一致）
RUBRIC_VERSION = "v10"


FEE_NOTE_V7 = (
    "平台佣金=平台从销售额直接扣除的全部费用(抽佣/联盟/运费类)；"
    "v7 已结算=实到账(SETTLEMENT，已含扣费)；未结算=sales×r̂×(1−spu退款率)(D5)；"
    "M19 纯信息列，不进净利"
)


Q = "TEST_ROI_SPU"  # 搜索范围:只命中本模块 TEST SPU


PAID_ORDER_STATUS = "DELIVERED"


DAY = "2026-09-01"


def m4(v: Decimal) -> str:
    return format(v.quantize(_Q4, rounding=ROUND_HALF_UP), ".4f")


def m2(v: Decimal) -> str:
    return format(v.quantize(_Q2, rounding=ROUND_HALF_UP), ".2f")


def cny4_from_usd(value: str | Decimal) -> str:
    """Return the CNY wire amount for a native/legacy USD amount."""
    return m4(Decimal(value) * USD_CNY)


def scenario_a_net_revenue_cny() -> Decimal:
    sales_cny = Decimal(2_633_000) / (USD_VND / USD_CNY)
    return sales_cny * Decimal("0.692") * Decimal("0.8")


def scenario_a_max_ad_spend_cny() -> Decimal:
    return scenario_a_net_revenue_cny() - Decimal(5) * K1_CNY


def scenario_a_net_profit_cny() -> Decimal:
    return scenario_a_max_ad_spend_cny() - Decimal(10) * USD_CNY


# ─── 清理(module autouse)────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _wipe_spu_roi_rows(db_engine, _isolate_state):
    """Setup + teardown 都清 TEST_ 行。

    依赖 tests/api/conftest.py 的 _isolate_state:两个 autouse 同 scope 时
    fixture 依赖保证 setup 顺序(_isolate_state 先)与 teardown 顺序(本 fixture
    先),即本模块先删 订单/case/ad_raw 子表行,conftest 再删 products/shops。
    """
    _wipe(db_engine)
    yield
    _wipe(db_engine)


# ─── 冻结投影时钟 ───
# 投影样本窗口由 consistent_read_snapshot 的 datetime.now(UTC) 滚动推导
# ([now-37d, now-8d]，与 w_start/w_end 无关)。种子订单钉死在 2026-09-01，
# 真实时间越过 2026-10-08 后种子滑出窗口 → 投影字段全 0（时间炸弹）。
# 冻结 calculated_at 到本文件最后全绿日 2026-10-06，让投影窗口永久覆盖种子。
# 先例：tests/publishing/test_owner_seams.py 的 SkewedDateTime monkeypatch。
_PROJECTION_FROZEN_NOW = datetime(2026, 10, 6, tzinfo=UTC)


class _FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return _PROJECTION_FROZEN_NOW.astimezone(tz) if tz else _PROJECTION_FROZEN_NOW


@pytest.fixture(autouse=True)
def _freeze_projection_clock(monkeypatch):
    """冻结投影窗口的滚动时钟，让钉死的种子日期永久落在投影样本窗内。"""
    monkeypatch.setattr(profitability_snapshot, "datetime", _FrozenDateTime)


def _wipe(db_engine) -> None:
    with db_engine.begin() as conn:
        # pi-lens-ignore: python-sql-injection
        conn.execute(
            text("DELETE FROM miaoshou.purchase_prices "
                 "WHERE spu_id = 'TEST_ROI_PURCHASE_COST'")
        )
        # pi-lens-ignore: python-sql-injection
        conn.execute(
            text("DELETE FROM integration.credentials "
                 "WHERE provider = 'miaoshou' "
                 "AND external_account_id = 'TEST_ROI_PURCHASE_APP'")
        )
        # pi-lens-ignore: python-sql-injection
        conn.execute(text("DELETE FROM plugin.ad_daily WHERE seller_id LIKE 'TEST_%'"))
        conn.execute(
            text(
                "DELETE FROM finance.settlement_components WHERE transaction_id IN ("
                "SELECT id FROM finance.settlement_transactions "
                "WHERE external_transaction_id LIKE 'TEST_%')"
            )
        )
        conn.execute(
            text(
                "DELETE FROM finance.settlement_transactions "
                "WHERE external_transaction_id LIKE 'TEST_%'"
            )
        )
        conn.execute(
            text(
                "DELETE FROM finance.settlement_statements "
                "WHERE external_statement_id LIKE 'TEST_%'"
            )
        )
        # pi-lens-ignore: python-sql-injection
        conn.execute(
            text(
                "DELETE FROM after_sales.case_lines "
                "WHERE case_id IN ("
                "  SELECT id FROM after_sales.cases c "
                "  WHERE c.shop_pk IN ("
                "    SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_%'"
                "  )"
                ")"
            )
        )
        # pi-lens-ignore: python-sql-injection
        conn.execute(
            text(
                "DELETE FROM after_sales.cases c "
                "WHERE c.shop_pk IN ("
                "  SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_%'"
                ")"
            )
        )
        # pi-lens-ignore: python-sql-injection
        conn.execute(
            text(
                "DELETE FROM fulfillment.tracking_events "
                "WHERE shipment_id IN ("
                "  SELECT sh.id FROM fulfillment.shipments sh "
                "  WHERE sh.order_pk IN ("
                "    SELECT id FROM commerce.sales_orders "
                "    WHERE shop_pk IN ("
                "      SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_%'"
                "    )"
                "  )"
                ")"
            )
        )
        # pi-lens-ignore: python-sql-injection
        conn.execute(
            text(
                "DELETE FROM fulfillment.shipments "
                "WHERE order_pk IN ("
                "  SELECT id FROM commerce.sales_orders "
                "  WHERE shop_pk IN ("
                "    SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_%'"
                "  )"
                ")"
            )
        )
        # pi-lens-ignore: python-sql-injection
        conn.execute(
            text(
                "DELETE FROM commerce.sales_order_lines "
                "WHERE order_pk IN ("
                "  SELECT id FROM commerce.sales_orders "
                "  WHERE shop_pk IN ("
                "    SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_%'"
                "  )"
                ")"
            )
        )
        # pi-lens-ignore: python-sql-injection
        conn.execute(
            text(
                "DELETE FROM commerce.sales_orders "
                "WHERE shop_pk IN ("
                "  SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_%'"
                ")"
            )
        )
