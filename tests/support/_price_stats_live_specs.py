"""口径常量、期望值 oracle 与造数规格（由 tests/support/spu_price_stats_live.py 无损拆分）。"""


from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, localcontext
from pathlib import Path
from typing import Literal

# 会话 cookie 名以 app 常量为唯一来源（生产与测试同为 tts_erp_session）。


REPO_ROOT = Path(__file__).resolve().parents[2]


# ─── 口径常量（与 tts_erp_v2/analytics/spu_profitability 同源）─────────

_Q4 = Decimal("0.0001")


USD_CNY = Decimal("6.5")


USD_VND = Decimal(26000)


VND_RATE = USD_CNY / USD_VND  # 0.00025，与 native_to_cny_rates 同式


NATIVE_TO_CNY = {"CNY": Decimal(1), "USD": USD_CNY, "VND": VND_RATE}


DEFAULT_K1_CNY = Decimal(40)  # _context.K1_DEFAULT_CNY


PAID_STATUS = "DELIVERED"  # PAID_SALES_ORDER_STATUSES 成员


# 远未来：确保是本库最新汇率快照（同 `tests/api/test_spu_price_stats.py` 口径）
FX_SEED_TS = "2099-12-31T00:00:00+00:00"


FX_NEXT_UPDATE_TS = "2100-01-01T00:00:00+00:00"


API_KEY_PLAINTEXT = "ttserp_readonly_price_e2e"


API_KEY_NAME = "TEST_PRICE_E2E_READONLY"


# 造数前缀：所有 DELETE 都以它为准，绝不碰非本 lane 的行。
PREFIX_TEST = "TEST_PRICE_E2E"


# 登录 leg 的 TEST 用户：`USERNAME_RE` 只接受小写，所以库里存的是小写形态。
LOGIN_USERNAME = f"{PREFIX_TEST}_LOGIN".lower()  # test_price_e2e_login


LOGIN_CREDENTIAL = "Pricee2e1"  # 满足密码策略（≥6 位 + 大写 + 小写 + 数字）


LOGIN_ROLE = "viewer"  # readonly tier + page:spu-roi / page:focused-spus 权限


# 确定性测试 Fernet key（与 tests/conftest.py 的测试默认值同源，非生产凭据）。
TEST_FERNET_KEY = "YWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWE="


AuthMode = Literal["api_key", "session"]


DAY_D1 = "2026-09-01"


DAY_D2 = "2026-09-10"


DAY_EMPTY_START = "2026-11-01"


DAY_EMPTY_END = "2026-11-02"


SPU_A1 = f"{PREFIX_TEST}_SPU_A1"


SPU_A2 = f"{PREFIX_TEST}_SPU_A2"


SPU_B1 = f"{PREFIX_TEST}_SPU_B1"


SPU_B2 = f"{PREFIX_TEST}_SPU_B2"


SPU_B3 = f"{PREFIX_TEST}_SPU_B3"


SHOP_A_SELLER = f"{PREFIX_TEST}_SELLER_A"


SHOP_B_SELLER = f"{PREFIX_TEST}_SELLER_B"


# 页面上价格六指标的 DOM 契约（价格列的 data-field）。
PRICE_FIELDS = (
    "priceStats.purchase.mean",
    "priceStats.purchase.median",
    "priceStats.originalSale.mean",
    "priceStats.originalSale.median",
    "priceStats.paid.mean",
    "priceStats.paid.median",
)


_METRIC_ATTRS = {"purchase": "purchase", "originalSale": "original_sale", "paid": "paid"}


_METRICS = ("purchase", "originalSale", "paid")


# ─── 期望值 oracle（独立算，不读 API）────────────────────────────────


def q4(value: Decimal) -> str:
    """四位小数字符串（与 wire `_fmt(..., _MONEY_Q)` 同口径）。"""
    return format(value.quantize(_Q4, rounding=ROUND_HALF_UP), "f")


@dataclass(frozen=True)
class MetricStat:
    """一个价格指标在某个 scope/window 上的件数加权统计。"""

    mean: str | None
    median: str | None
    observed_quantity: int
    eligible_quantity: int
    estimated: bool = False

    @property
    def status(self) -> str:
        if self.observed_quantity <= 0:
            return "no_samples"
        if self.observed_quantity < self.eligible_quantity:
            return "partial"
        return "complete"

    def display(self, metric: str, kind: str) -> str:
        """页面呈现：空样本 → `—`；采购价估算样本加 `≈`；小数展示两位。"""
        value = self.mean if kind == "mean" else self.median
        if value is None:
            return "—"
        prefix = "≈" if metric == "purchase" and self.estimated else ""
        with localcontext() as ctx:
            ctx.prec = 80
            display_value = Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if display_value.is_zero():
                display_value = abs(display_value)
            return prefix + format(display_value, "f")


@dataclass(frozen=True)
class ScopeStats:
    """purchase / originalSale / paid 三指标 = 页面上六个价格格。"""

    purchase: MetricStat
    original_sale: MetricStat
    paid: MetricStat

    def metric(self, name: str) -> MetricStat:
        return getattr(self, _METRIC_ATTRS[name])

    def cells(self) -> dict[str, str]:
        return {
            f"{metric}.{kind}": self.metric(metric).display(metric, kind)
            for metric in _METRICS
            for kind in ("mean", "median")
        }

    def summary_status(self) -> str:
        """`#price-summary-status` 的完整文案（与 page kernel 同式）。"""
        return "已加载"


def _price_at_rank(buckets: dict[Decimal, int], rank: int) -> Decimal:
    cumulative = 0
    for price in sorted(buckets):
        cumulative += buckets[price]
        if rank <= cumulative:
            return price
    raise AssertionError("median rank exceeded observed quantity")


def _mean_and_median(buckets: dict[Decimal, int]) -> tuple[str | None, str | None]:
    """件数加权均值/中位数（与 `_price_math.summarize_weighted_prices` 同定义）。

    `localcontext(prec=80)` 与 `_price_math` 对齐：长小数价（原生币种换算）在
    默认 28 位精度下会先被截断再取整，oracle 会与 API 分歧。
    """
    total = sum(buckets.values())
    if total <= 0:
        return None, None
    with localcontext() as context:
        context.prec = 80
        weighted = sum((price * qty for price, qty in buckets.items()), Decimal(0))
        median = _price_at_rank(buckets, total // 2 + 1)
        if total % 2 == 0:
            median = (_price_at_rank(buckets, total // 2) + median) / 2
        return q4(weighted / Decimal(total)), q4(median)


# ─── 造数规格 ───────────────────────────────────────────────────────


@dataclass(frozen=True)
class SeedLine:
    """一行商品的价格事实；`observed=False` 表示只有订单行、没有价格观察。"""

    spu_id: str
    day: str
    quantity: int
    currency: str
    unit_cost_cny: Decimal | None  # None → 无人工成本 → K1(40 CNY) 估算
    original_native: Decimal | None
    paid_native: Decimal | None
    observed: bool = True


@dataclass(frozen=True)
class SeedShop:
    name: str
    seller: str
    account_name: str
    region: str
    lines: tuple[SeedLine, ...]
    focused: bool = False


SHOP_A = SeedShop(
    name="A",
    seller=SHOP_A_SELLER,
    account_name=f"{PREFIX_TEST} 价格店 A",
    region="VN",
    # 设计文档 §7.1 加权 oracle：10×1 + 40×9 → 大盘均值 37、中位数 40（行均值=25）。
    # A2 用 VND 原生价 → 证明价格确实经 FX 快照换算（200000 VND × 0.00025 = 50 CNY）。
    # A2 的行排在前：两行 spend 均为 0 → roi_real 无效 → 服务端默认序按 spu_pk 升序
    # [A2, A1]，与价格升序 [A1, A2]（10 < K1 40）相反，asc 断言才证明行序真的反了。
    lines=(
        SeedLine(SPU_A2, DAY_D1, 9, "VND", None, Decimal(200000), Decimal(180000)),
        SeedLine(SPU_A1, DAY_D1, 1, "CNY", Decimal(10), Decimal(20), Decimal(18)),
        SeedLine(SPU_A1, DAY_D2, 1, "CNY", Decimal(10), Decimal(880), Decimal(800)),
    ),
    focused=True,
)


SHOP_B = SeedShop(
    name="B",
    seller=SHOP_B_SELLER,
    account_name=f"{PREFIX_TEST} 价格店 B",
    region="VN",
    # B1 无观察 → 六格全 `—`（绝不 0）；B3 只有 paid 有价 → originalSale 两格 `—`。
    lines=(
        SeedLine(SPU_B1, DAY_D1, 2, "CNY", Decimal(20), None, None, observed=False),
        SeedLine(SPU_B2, DAY_D1, 1, "CNY", Decimal(30), Decimal(100), Decimal(90)),
        SeedLine(SPU_B2, DAY_D1, 1, "CNY", Decimal(30), None, Decimal(200)),
        SeedLine(SPU_B3, DAY_D1, 1, "CNY", Decimal(30), None, Decimal(70)),
    ),
)


@dataclass(frozen=True)
class SeededShop:
    """已落库的店铺 + 造数规格，可按窗口/SPU 独立推出期望值。"""

    pk: int
    spec: SeedShop

    @property
    def name(self) -> str:
        return self.spec.name

    def lines(self, days: Iterable[str], spu_id: str | None = None) -> list[SeedLine]:
        wanted = set(days)
        return [
            line
            for line in self.spec.lines
            if line.day in wanted and (spu_id is None or line.spu_id == spu_id)
        ]

    def stats(self, days: Iterable[str], spu_id: str | None = None) -> ScopeStats:
        eligible = [line for line in self.lines(days, spu_id) if line.observed]
        eligible_quantity = sum(line.quantity for line in eligible)

        cost_buckets: dict[Decimal, int] = {}
        cost_estimated = False
        for line in eligible:
            cost = line.unit_cost_cny
            if cost is None:
                cost = DEFAULT_K1_CNY
                cost_estimated = True
            cost_buckets[cost] = cost_buckets.get(cost, 0) + line.quantity
        purchase_mean, purchase_median = _mean_and_median(cost_buckets)

        def field_stat(attr: str) -> MetricStat:
            buckets: dict[Decimal, int] = {}
            observed = 0
            for line in eligible:
                native = getattr(line, attr)
                if native is None:
                    continue
                value = native * NATIVE_TO_CNY[line.currency]
                buckets[value] = buckets.get(value, 0) + line.quantity
                observed += line.quantity
            mean, median = _mean_and_median(buckets)
            return MetricStat(mean, median, observed, eligible_quantity)

        return ScopeStats(
            purchase=MetricStat(
                purchase_mean,
                purchase_median,
                eligible_quantity,
                eligible_quantity,
                estimated=cost_estimated,
            ),
            original_sale=field_stat("original_native"),
            paid=field_stat("paid_native"),
        )


@dataclass(frozen=True)
class PriceScene:
    """真实库里的价格场景（两家店 + 汇率快照 + 只读 API key）。"""

    shop_a: SeededShop
    shop_b: SeededShop
    fx_snapshot_id: int
    api_key: str
    login_username: str
    login_credential: str

    def shop(self, name: str) -> SeededShop:
        return {"A": self.shop_a, "B": self.shop_b}[name]
