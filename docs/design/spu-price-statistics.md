# 单店 SPU 价格统计

`GET /v2/analytics/spu-roi` 在单店查询中提供 `priceStats` 与 `priceCoverage`。以接口实际返回的价格能力为准。跨店模式不沿用单店价格排序。计算基于服务端的一致快照，页面不自行估算。

## 1. 三种价格

| 字段 | 取值 |
| --- | --- |
| `purchase` | 该 SPU 当前生效的 ROI 采购单价。按合格件数加权，使用默认价时标记 `estimated`。 |
| `originalSale` | TikTok 订单行价格观测中的 `original_price`。 |
| `paid` | 同一来源的 `sale_price`。不从结算净额反推。 |

## 2. 观测与币种

### 2.1 观测来源

[订单价格采集](../../tts_erp_v2/jobs/tiktok/order_prices.py)写入 `commerce.sales_order_line_price_observations`。

### 2.2 退款与成交价格

退款不擦除原有成交价格。每个价格字段独立统计缺失、无效和有效样本。要核对实际结算金额，请查财务中心的交易和费用组件。

### 2.3 币种

支持 CNY、USD、VND。先按本次快照将观测单价转换到 CNY，币种缺失和无法换算分别记录。缺少可用汇率时还要处理接口返回的 `PRICE_FX_UNAVAILABLE`。

## 3. 样本判定

以订单行观测、件数、订单状态和赠品标记判定资格。未支付、冻结、取消及赠品不进入有效样本。未知状态、赠品标记不明、缺失观测及无效数量各有计数。件数不确定时只报行数。`priceCoverage` 描述总体分类，不能替代各字段的 `coverageRatio`。

## 4. 聚合

### 4.1 覆盖率

对每个价格字段，合格件数等于已观测、缺失、无效三项件数之和。覆盖率为已观测件数除以合格件数。例如 10 件中 8 件有实付价、2 件缺失，实付价覆盖率为 80%，均值分母是 8。无合格件时查 `status`。

### 4.2 精度与有效值

[价格统计模块](../../tts_erp_v2/analytics/spu_profitability/_price_stats.py)使用独立 Decimal 上下文处理换算。按观察到的件数加权，缺失价格不补零。

### 4.3 均值与中位数

[价格算法](../../tts_erp_v2/analytics/spu_profitability/_price_math.py)按单价分桶并累加件数。均值为金额和除以有效件数，中位数为按件排序后的中间值，偶数件取两个中间值的平均。例如 1 件 10 元、3 件 20 元，均值 17.5 元，中位数 20 元。

### 4.4 汇总、覆盖与排序

汇总基于完整范围的样本，不能对当前页各行均值再平均。三个字段各支持 Mean 和 Median 排序，例如 `paidPriceMedian`。以服务端返回的分页顺序展示。

## 5. 返回值与验证

各指标的 `mean`、`median` 为 CNY 四位小数字符串或 null。分别核对 `eligibleQuantity`、`observedQuantity`、`missingQuantity`、`invalidQuantity` 及相应行数。`status` 可区分 `complete`、`partial`、`no_samples` 和 `unavailable`。接口测试见[价格统计用例](../../tests/api/test_spu_price_stats.py)。

[原设计与回填历史](../archive/2026-12-15/design/spu-price-statistics.md)保留原始推导和迁移证据，旧页面及一次性回填步骤已过期。
