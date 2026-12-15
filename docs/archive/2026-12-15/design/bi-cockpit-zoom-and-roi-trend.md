> 历史设计与实测，部分页面和接口使用方式已变更。参阅[现行文档](../../../design/bi-cockpit-zoom-and-roi-trend.md)。

# 经营驾驶舱：趋势图双轴缩放 + 四个 ROI 按天折线图

> 页面：`/v2/pages/bi-cockpit` · 接口：`GET /v2/bi/cockpit` · 权限点：`page:bi-cockpit`
> 关联：`docs/design/bi-cockpit.md`（现行口径与契约）。本文只描述本次增量的设计、口径一致性与验证。

## 1. 目标与非目标

**目标**

1. 「每日趋势」图的日期轴与金额轴都支持手动缩放，日期范围拉大时也能细看某几天、某个金额区间。服务端已移除 preset 与 366 天上限（`f6f4b9c5`），起止日期可单边给出、两端都不传即全历史，缩放的必要性更高。
2. 新增一张按天的四个 ROI 折线图：实际 ROI、实际保本 ROI、广告系统实际 ROI、广告系统保本 ROI，四条线画在同一张图里，同样支持双轴缩放。

**非目标**

- 不在前端计算任何财务值；四个 ROI 仍由利润引擎（`tts_erp_v2.analytics.spu_profitability`）计算，驾驶舱只做序列化。
- 不改 `read_daily_net_profit` 的现有行为与返回类型，不影响现有调用方与测试。
- 不改窗口汇总（`totals`）、店铺对比、净利前 10 SPU 的口径。
- 不做阈值告警、不做投放建议。

## 2. 需求一：每日趋势图双轴缩放

### 2.1 现状

`frontend/src/pages/bi-cockpit/CockpitTrend.tsx`：

- `echarts.use([LineChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer])`，没有注册 `DataZoomComponent`。
- option 在组件内 `useMemo` 里内联构造，测试无法直接断言。
- 固定 `height: 300`；`xAxis` 为 `type: 'category'`，标签是 `MM-DD`；左轴金额（GMV / 净利 / 广告花费），右轴订单数。

### 2.2 改动

**注册组件**：`echarts.use([...])` 增加 `DataZoomComponent`（`echarts/components`）。ECharts 6.1.0 的按需注册里 `DataZoomComponent` 同时覆盖 `inside` 与 `slider` 两种类型；实现时在 `npm ci` 后用 `tsc --noEmit` 与页面实测确认。

**缩放配置**（日期轴 + 金额轴）：

| 轴 | 配置 | 交互 |
| --- | --- | --- |
| 日期轴（x） | `{ type: 'inside', xAxisIndex: 0 }` | 滚轮缩放、拖拽平移 |
| 日期轴（x） | `{ type: 'slider', xAxisIndex: 0 }` | 底部滑块，两端手柄可手动拖 |
| 金额轴（左 y） | `{ type: 'inside', yAxisIndex: 0, filterMode: 'none' }` | 在图上滚轮缩放金额范围 |
| 金额轴（左 y） | `{ type: 'slider', yAxisIndex: 0, orient: 'vertical', filterMode: 'none' }` | 纵向滑块，手柄可手动拖 |

- `filterMode: 'none'`：超出金额范围的点只被裁剪，不从数据里剔除，曲线不断线。实现时实测确认 ECharts 6 的实际行为；若出现断线或右轴被连带过滤，退到 `weakFilter` 并在本文记录结论。
- 订单数轴（右 y，`yAxisIndex: 1`）不参与缩放，保持自动刻度。两个轴量纲不同（CNY vs 单量），联动缩放会互相误导。
- `xAxis.axisLabel` 增加 `hideOverlap: true`，范围拉到全历史（上千天）时标签不再重叠。

**可测试性**：把 option 构造抽成纯函数 `buildTrendOption(rows)`（同目录新文件 `trend-option.ts`），组件只负责渲染。缩放配置抽成共享常量/函数（`chart-zoom.ts`），趋势图与 ROI 图共用，避免两份配置漂移。

**文案**：`Card.Description` 与 `aria-label` 补一句缩放说明（"滚轮或拖动滑块可缩放日期与金额范围"）。

**空态**：`series` 为空数组时（没有任何事实、`effective_start` / `effective_end` 为空）不渲染 ECharts，显示一句"当前范围暂无每日数据"，避免出现空坐标系。趋势图与 ROI 图行为一致。

## 3. 需求二：四个 ROI 按天折线图

### 3.1 口径（`_formula_v10.py:498-521`）

| ROI | 公式 | 无解条件（返回 `null`） |
| --- | --- | --- |
| 实际 ROI `roi_real` | (净收入 − 严格全损成本) ÷ 广告消耗 | Σ广告消耗 = 0 |
| 实际保本 ROI `roi_breakeven` | (净收入 − 严格全损成本) ÷ ((净收入 − 严格全损成本) − 保留货本) | Σ广告消耗 = 0 或 分母 ≤ 0 |
| 广告系统实际 ROI `ad_system_actual_roi` | 广告归因 GMV ÷ 广告消耗 | Σ广告消耗 = 0 |
| 广告系统保本 ROI `ad_system_breakeven_roi` | 广告归因 GMV ÷ (净收入 − 全部货本) | 分母 ≤ 0 或 Σ归因 GMV ≤ 0 |

聚合规则与窗口 `totals` 同构（[日级计算](../../../../tts_erp_v2/analytics/spu_profitability/_daily.py)）：**先按天汇总分子与分母，再相除**；不得对各 SPU 的 ROI 求平均。

- 保留货本 `cogs_kept` 是**逐 (SPU, 天) 先 `max(全部货本 − 严格全损成本, 0)` 再求和**，不能在求和之后做截断，否则与窗口口径不一致。
- 广告系统实际 ROI **四处口径统一为 CNY ÷ CNY**：逐 SPU 公式（`_formula_v10.py` 的 `calculate()`，取 `ad_gmv_cny / spend_cny`）、投影路径、窗口 `totals`（`money_total["gmv_ad"] / money_total["spend"]`）、按天口径。逐 SPU 公式原先用 USD ÷ USD——与 `totals` 同为同币种相除、数学上等价，但 Decimal 在乘积超过 28 位有效数字时末位可能差 1——现已统一为 CNY 基数，与 `totals` 逐项精确相等。

### 3.2 后端改动（利润引擎内）

**拆分前的实现**：原日级读取函数 已对每个 (SPU, 天) 调用完整 v10 `calculate()`，但只保留 `net_profit_cny`；并且有两个输入被硬传 0：

- `_SQL_ROI_AD_DAILY` 已经查出 `ad_gmv_usd`，却以 `ad_gmv_usd=Decimal(0)` 传入 `FormulaInput`，导致按天的广告系统 ROI 无法得到；
- `strict_full_loss_qty=0`（`:3733`），导致按天 ROI 的分子缺严格全损成本，与窗口口径不一致。

**改法**

1. 把真实 `ad_gmv_usd`（及 `ad_orders`）从 `_SQL_ROI_AD_DAILY` 结果传入 `FormulaInput`。
2. 在 `_SQL_ROI_PROJECTION_DAILY` 的 SELECT 里补一列 `coalesce(sum(confirmed_full_loss_qty) FILTER (WHERE is_current_window), 0)`，按 `(spu_pk, report_day)` 分组，把真实 `strict_full_loss_qty` 传入 `FormulaInput`。该列与窗口 `_SQL_ROI_PROJECTION_SCOPE_COUNTS` 的 `current_strict_full_loss_qty` **定义完全相同**——两条 SQL 共用同一个 `_SQL_ROI_PROJECTION_BODY`（同一套 CTE、`line_facts`、`is_current_window`），定义不会漂移。
3. 在同一个 per-(SPU, 天) 循环里，除了 `net_profit_cny`，额外累计四个 ROI 的分子与分母：
   - `net_revenue_cny`、`strict_full_loss_cost_cny`、`cogs_kept_cny`、`spend_cny`（或 `spend_usd`）、`ad_gmv_cny`（或 `ad_gmv_usd`）、`ad_system_max_ad_spend_cny`。
4. 按天汇总后按 3.1 的公式与无解条件相除，得到四个 ROI。
5. 新增公开读函数 `read_daily_roi_in_snapshot(session, *, scope, calculated_at) -> tuple[DailyRoi, ...]`，并在 `__init__.py` 导出；新增 `DailyRoi` dataclass（`_types.py`）：

   ```python
   @dataclass(frozen=True, slots=True)
   class DailyRoi:
       day: date
       roi_real: Decimal | None
       roi_breakeven: Decimal | None
       ad_system_actual_roi: Decimal | None
       ad_system_breakeven_roi: Decimal | None
   ```

6. `read_daily_net_profit` / `read_daily_net_profit_in_snapshot` / `DailyNetProfit` **保持原样**（驾驶舱日净利继续用它）。两个函数共用同一段取数与公式调用，避免口径分叉。

**不变量（必须成立并被测试锁住）**：传入真实 `ad_gmv_usd` / `ad_orders` / `strict_full_loss_qty` 不改变日净利。依据是公式里 `net_profit = 净收入 − 全部货本 − 广告消耗`，其中全部货本 = 售出件 + 取消全损件；`ad_gmv` 只进 `ad_system_*` 与 `cpa`，`strict_full_loss_qty` 只进 `strict_full_loss_cost_cny`（进 ROI 与 `cogs_kept`，不进 `net_profit`）（`_formula_v10.py:489-521`）。实现时用一条回归测试断言：同一 scope 下改动前后 `read_daily_net_profit` 的逐日值完全相等。

**无数据日**：日读只返回有事实行的日期。驾驶舱按**有效窗口**的完整日期列表补齐（`cockpit.py` 的 `effective_start` / `effective_end`：未给的边界取事实最小/最大日），缺的日子四个 ROI 为 `null`，与现有 `series` 每天都有点的行为一致。

### 3.3 接口契约增量

`GET /v2/bi/cockpit` 响应 `series` 每点新增四个字段（其余字段与语义不变，向后兼容）：

```json
{ "date": "2026-11-07", "gmv": "...", "order_count": 0, "ad_spend": "...", "net_profit": "...",
  "roi_real": "2.3456", "roi_breakeven": "3.1200",
  "ad_system_actual_roi": "1.9800", "ad_system_breakeven_roi": null }
```

- 四个 ROI 为 4 位小数字符串或 `null`，沿用该接口"金额与比率一律 4 位小数字符串、`null` 表示无样本"的约定；序列化复用 `cockpit.py` 的 `_money()`。
- 不新增查询参数、不改日期窗口口径（保持"起止可单边、两端都不传即全历史、无跨度上限、仅 `start_date > end_date` 返 422"）、不改权限与时区口径。
- 全历史窗口下 `series` 点数可达上千（生产实测当前约 150，见 3.6）；ROI 图复用同一份 `series`，不额外发请求。

### 3.4 口径一致性（硬要求）

按天 ROI 必须与**驾驶舱同窗口 `totals`** 的四个 ROI **口径一致**：同样的事实定义、同样的公式、同样的"先汇总分子分母再相除"。不允许为了省事把某个输入传 0。

- 四个 ROI 用到的输入，按天必须全部取真实值：`net_revenue`（已结算 + 未结算估算，含已确认未结算退款）、`units_sold`、`strict_full_loss_cancelled_qty`、`strict_full_loss_qty`、`spend`、`ad_gmv`。
- 退款拆分字段（`refund_only_*` / `refund_return_*`）不参与这四个 ROI 的公式（只影响有效销售与退款率），按天不需要补。
- **验收判据**：任取一天 d，按天 ROI(d) 必须等于**驾驶舱同窗口 `totals`** 的四个 ROI，逐项精确相等（Decimal 比较，不放宽容差）；并且等于 `/v2/analytics/spu-roi?shop_pk=…&w_start=d&w_end=d` 的 `totals` 四个 ROI。测试至少覆盖三类日子：有广告消耗、无广告消耗（四个 ROI 为 `null`）、有严格全损。

**大盘与明细的 SPU 集合（硬要求）**：`totals` **完全不受任何目录过滤影响**——它的 SPU 集合是同一 `shop_pk`、同一授权范围内、窗口内有活动的全部 SPU，不限 `products_spu.status`，也不受 `spu_ids` / `scope=focused` / `q` / `include_all` / `listed_only` / `delisted_only` 收窄。目录过滤只作用于明细（`items` 与 `total`）。因此：明细加总**不保证**等于 `totals`；`total`（明细行数）与 `totals.row_count`（大盘 SPU 数）允许不相等——这是设计意图，不要"修"成相等。驾驶舱 `totals` 与按天 ROI 用同一个宽集合；授权仍然是大盘的硬边界。
- 页面**不**标注"口径不同"；广告系统保本 ROI 仍按现有约定带 `≈`（已知成本下限估算）。
- `docs/design/bi-cockpit.md` 的指标口径表补两行：按天四个 ROI 的来源，以及"与驾驶舱同窗口 `totals` 一致"。

**已知数学性质（不是口径差异）**：保本 ROI 分母里的保留货本 `max(全部货本 − 全损成本, 0)` 是逐 SPU 截断。按天按 (SPU, 天) 截断、窗口按 SPU 截断，所以**单日与 spu-roi 完全一致**；把多天的按天分子分母相加时，在某天出现负值的 SPU 上会与窗口值有细微出入。保持逐 (SPU, 天) 截断，不改成"汇总后再截断"——后者会让单日值与 spu-roi 单日不一致，违背上面的验收判据。生产数据里这种 SPU-天是否存在、差额多大，见 3.6 的实测。

### 3.5 前端

- `contracts.ts`：`CockpitSeriesPoint` 与 `decodeSeriesPoint` 增加四个**必填**字段，复用现有 `decimalText` 校验（接受 4 位小数字符串 / 有限数字 / `null`，否则抛"数据格式不符合约定"）。
- **解码保持严格**：缺字段同样抛错，不做"缺字段按 `null`"的宽松处理。理由：后端与前端在同一个 PR 上线，不存在前端先于后端的窗口；宽松解码会把后端漏字段的回归静默吞掉。代价是所有 `series` 夹具必须同步补四个字段（见第 5 节）。
- 新增 `CockpitRoiTrend.tsx`：一张折线图四条线，**共用一个纵轴**（ROI 是无单位比值，四个可直接比较）；图例可点击隐藏/显示；tooltip 显示 4 位小数，`ad_system_breakeven_roi` 带 `≈`；缩放配置与趋势图共用（日期轴 + 纵轴，同 `chart-zoom.ts`）。
- option 同样抽成纯函数 `buildRoiOption(rows)`，便于 vitest 断言。
- `index.tsx`：在「每日趋势」卡片下方新增一张卡片「四个 ROI 每日趋势」，数据直接用 `payload.series`，不额外发请求。

### 3.6 生产实测（2026-12-07，只读）

3.4 的"已知数学性质"在生产数据上到底会不会发生，用两个只读探针量过一遍。脚本已入库：

- `scripts/probe_cockpit_kept_cogs.py`：量化逐 (SPU, 天) 截断与逐 SPU 窗口截断的差额。判定只用件数——单位成本是每 SPU 常数，所以 `全部货本 < 全损成本` 等价于 `units_sold + fl_cancelled_qty < fl_qty`。SQL 直接复用引擎的 `_SQL_ROI_PROJECTION_BODY` 与 `_SQL_ROI_SALES_DAILY`，定义不与引擎漂移。
- `scripts/probe_cockpit_data_range.py`：量「全历史」窗口在生产库上的实际边界。

两个脚本都只发 SELECT，并在事务上 `SET default_transaction_read_only = on`；不写任何表，不打印连接串或凭据。输出首行带 `db=`（`current_database()`）。

**复现**（生产机 `/opt/tts-erp`，`EnvironmentFile=/opt/tts-erp/.env`）：

```bash
cd /opt/tts-erp && set -a && . ./.env && set +a
./.venv/bin/python scripts/probe_cockpit_data_range.py
PROBE_DAYS=365  ./.venv/bin/python scripts/probe_cockpit_kept_cogs.py
PROBE_DAYS=3650 ./.venv/bin/python scripts/probe_cockpit_kept_cogs.py
```

**结果**（`db=tts_erp`，全店铺、`reporting_timezone=UTC`、窗口止于昨天）：

| 项 | 365 天窗口（2025-12-07~2026-12-06） | 3650 天窗口（2016-12-09~2026-12-06） |
| --- | --- | --- |
| `selected_spus` / `sellers` | 779 / 6 | 779 / 6 |
| `sales_rows` / `projection_rows` | 1651 / 2020 | 1651 / 2020 |
| `spu_day_pairs` / `pairs_with_full_loss` | 2020 / 550 | 2020 / 550 |
| **`VIOLATIONS(cogs_all < full_loss_cost)`** | **0** | **0** |
| **`kept_cogs_gap_spus` / `kept_cogs_gap_cny`** | **0 / 0** | **0 / 0** |

数据边界（`probe_cockpit_data_range.py`）：

| 项 | 值 |
| --- | --- |
| `orders` | 5905（`first=2026-07-14 12:03:07+00:00`，`last=2026-12-07 13:31:55+00:00`） |
| `ad_daily_rows` | 161064（`first_day=2026-07-01`，`last_day=2026-12-06`） |
| `products_spu` | 1020 |

**结论**

1. 生产数据里**不存在**「某天全部货本 < 全损成本」的 (SPU, 天)：550 个有严格全损的 (SPU, 天) 全部满足 `units_sold + fl_cancelled_qty >= fl_qty`。因此逐 (SPU, 天) 截断与逐 SPU 窗口截断在当前数据上**完全等价**（差额 0 个 SPU、0 元），按天分子分母跨天相加等于窗口值。
2. 两个窗口（365 天 / 3650 天）结果一致，因为订单事实最早只到 2026-07-14，更早的窗口没有事实行。
3. **不要把结论 1 当成可以不写测试的理由**：这是当前数据的状态，不是口径保证。数据继续积累后可能出现负值 (SPU, 天)，第 4 节的"逐 (SPU, 天) 截断"单测仍必须写。
4. 「全历史」在生产上目前约 5 个月（订单 2026-07-14 起、广告 2026-07-01 起），日序列点数约 150 量级，不是上千。3.3 与第 6 节里"可达上千"是按数据增长后的上限估的，不是实测值。

## 4. 验证

**后端**

- `tests/api/test_bi_cockpit.py`：
  - `series` 每点含四个 ROI 字段；值为 4 位小数字符串或 `null`；
  - 无广告消耗的日子四个 ROI 为 `null`（或对应无解条件成立时为 `null`）；
  - 原有 totals / 日净利 / 店铺汇总断言不变。
- 口径一致性测试（硬要求）：选三类日子（有广告消耗 / 无广告消耗 / 有严格全损），断言按天四个 ROI 与**驾驶舱同窗口 `totals`** 逐项精确相等（Decimal 比较，不放宽容差），并断言与 `/v2/analytics/spu-roi` 同店铺同日 `totals` 也逐项相等；测试数据要含一个「已停用但当日仍有销售」的 SPU，断言它计入两侧 `totals` 而不出现在默认明细里。
- 引擎侧单测（`tests/analytics/test_spu_profitability_formula.py` 或同目录新文件）：构造两天的假事实，断言按天 ROI 等于"Σ分子 ÷ Σ分母"，并断言 `cogs_kept` 是逐 SPU 截断后求和；**回归不变量**：同一 scope 下 `read_daily_net_profit` 的逐日值与改动前完全相等（证明传入真实 `ad_gmv_usd` 不影响日净利）。

**前端**

- vitest：`buildTrendOption` 与 `buildRoiOption` 的 `dataZoom` 同时包含 x 轴与左 y 轴两组（inside + slider），`filterMode: 'none'`；ROI 图渲染四条 series；`decodeSeriesPoint` 对四个新字段的合法/非法输入分别通过/抛错（含"缺字段"必须抛错）。
- `CockpitTrend.test.tsx` 的 `vi.mock('echarts/components', ...)` 必须补 `DataZoomComponent: {}`，否则 Vitest 报 `No "DataZoomComponent" export is defined on the mock`；该文件的 `rows` 字面量与 `index.test.tsx` 的 `series` 夹具都要补四个 ROI 字段，否则 `tsc --noEmit` 与严格解码都会失败。
- 空态：`series: []` 时两张图不渲染 ECharts，显示空态文案。
- 现有断言（趋势图四条 series、x 轴 `MM-DD` 标签、图例可切换）保持不变。

**手工**

- 同一店铺同一窗口：把趋势图与 ROI 图都放大到某几天，核对 tooltip 数值与未缩放时一致；金额轴放大后曲线不断线、右轴订单数不被连带过滤。
- 日期范围拉到 90 天与全历史（两端都不填）：x 轴标签不重叠，滑块可拖到单日。
- 页面新增字段不影响「净利前 10 SPU」深链与错误重试。

## 5. 涉及文件

| 文件 | 改动 |
| --- | --- |
| `tts_erp_v2/analytics/spu_profitability/_types.py` | 新增 `DailyRoi` |
| `tts_erp_v2/analytics/spu_profitability/_daily.py` | 日读传入真实 `ad_gmv_usd`；累计分子分母；新增按天 ROI 计算 |
| `tts_erp_v2/analytics/spu_profitability/__init__.py` | 导出 `DailyRoi` 与 `read_daily_roi_in_snapshot` |
| `tts_erp_v2/analytics/cockpit.py` | `series` 每点序列化四个 ROI |
| `frontend/src/pages/bi-cockpit/CockpitTrend.tsx` | 注册 `DataZoomComponent`；双轴缩放；改用纯函数 option |
| `frontend/src/pages/bi-cockpit/trend-option.ts`（新） | `buildTrendOption` |
| `frontend/src/pages/bi-cockpit/chart-zoom.ts`（新） | 共享缩放配置 |
| `frontend/src/pages/bi-cockpit/CockpitRoiTrend.tsx`（新） | 四个 ROI 折线图 |
| `frontend/src/pages/bi-cockpit/roi-option.ts`（新） | `buildRoiOption` |
| `frontend/src/pages/bi-cockpit/contracts.ts` | 四个 ROI 字段与解码 |
| `frontend/src/pages/bi-cockpit/index.tsx` | 新增 ROI 卡片（不写口径差异说明） |
| `docs/design/bi-cockpit.md` | 接口契约示例与口径表补充 |
| `frontend/src/pages/bi-cockpit/CockpitTrend.test.tsx` | mock 补 `DataZoomComponent: {}`；`rows` 夹具补四个 ROI 字段；缩放断言 |
| `frontend/src/pages/bi-cockpit/index.test.tsx` | `series` 夹具补四个 ROI 字段；ROI 卡片与空态断言 |
| `frontend/src/pages/bi-cockpit/CockpitRoiTrend.test.tsx`（新） | 四条 series、缩放、`≈` 标记、空态 |
| `tests/api/test_bi_cockpit.py` | 见第 4 节 |
| `tests/analytics/test_spu_profitability_formula.py`（或同目录新文件） | 按天 ROI 聚合、`cogs_kept` 截断、`read_daily_net_profit` 不变量 |
| `scripts/probe_cockpit_kept_cogs.py`（新） | 只读量化逐 (SPU, 天) 截断与窗口截断的差额（见 3.6） |
| `scripts/probe_cockpit_data_range.py`（新） | 只读量全历史窗口的实际数据边界（见 3.6） |

## 6. 风险

- **金额轴缩放行为**：ECharts 6 对 `yAxisIndex` + `filterMode: 'none'` 的实际渲染行为需实测；若不满足"曲线不断、右轴不受影响"，退到 `weakFilter` 并在本文记录。
- **跨天相加不等于窗口**：见 3.4 的已知数学性质（`cogs_kept` 逐 SPU 截断）。单日与驾驶舱 `totals` 一致是硬要求；跨天相加不保证等于窗口值，属预期行为，不要当成 bug 修。生产实测当前差额为 0（3.6），但这不改变性质本身。
- **性能**：日读已按 (SPU, 天) 跑公式，按天 ROI 只多留几个 Decimal 累加。**不需要额外索引**（沿用 `line_facts` 的既有扫描），但「不新增查询语句」这句话已经不准了，实际改动分三类：(1) **新增的查询语句**：宽集合目录读 `wide_spu_query`（`_selection.py` 的 `_SQL_WIDE_CATALOG`）——按天 ROI 与窗口 `totals` 必须用同一个「大盘集合」（授权范围内全部 SPU，不受目录过滤影响），窗口读路径在原有 listing 目录读之外多发一条宽集合目录读，每个请求多一次目录读（它与其它 preflight 查询在同一条 pipeline 里，不额外增加往返）；日读路径则把原来的 listing 目录读换成宽集合目录读，语句条数不变。(2) **给已有 SQL 补列**：按天投影 SQL（`_SQL_ROI_PROJECTION_DAILY`）的 SELECT 补一列 `strict_full_loss_qty`，仍复用同一个 `_SQL_ROI_PROJECTION_BODY` 与同一张 `line_facts` 扫描。(3) **预聚合路径（Task 9）**：迁移 `0102` 给 `analytics.bi_shop_daily` 加五个按天 ROI 的分子分母分量列，写入侧 INSERT 与读侧 `_PREAGG_ROWS_SQL` 的 SELECT 都补上这五列——同样是给已有 SQL 补列，查询语句条数没有增加，也没有新增索引。按天净利与按天 ROI 必须共用一次取数，驾驶舱不得为同一窗口把日事实 SQL 跑两遍：预聚合路径下两者都来自指标表的同一批行（一次 `_preagg_rows` 取回净利与五个分量，跨店先对分量求和再相除）；回退路径下两者都来自同一次引擎日读 `read_daily_profit_and_roi_in_snapshot`（引擎侧 `_read_daily_net_profit` 转发到同一个读取器，与四个 ROI 共用一次 `_read_daily_facts`）。全历史窗口下 `series` 点数随数据增长可达上千（当前实测约 150，见 3.6），前端只多画一张图，不新增请求。
- **回滚**：接口为新增字段，前端为新增卡片与缩放配置；回滚只需还原前端组件与后端序列化，引擎改动可独立保留。
