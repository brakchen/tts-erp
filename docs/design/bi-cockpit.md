# 经营驾驶舱

[经营驾驶舱](../../frontend/src/pages/bi-cockpit/index.tsx)位于 `/v2/pages/bi-cockpit`。站点用户需要 readonly 及以上和 `page:bi-cockpit`。经营概览按经营日看趋势，未结清利润按收盘日和估值批次复盘。

## 经营概览的读取顺序

1. 先确定店铺与日期。[快捷日期](../../frontend/src/pages/bi-cockpit/comparison.ts)默认「最近 7 日」，包括越南今天。「最近一个月」取含今天的 30 日。「全部时间」省略日期边界。快捷日期点击后立即应用并并行读取，只替换日期条件，沿用已生效店铺，不提交其他未应用草稿；相同条件重复点击也会重查。店铺与手工输入仍只更新草稿，由「查询」提交。自定义查询须同时提供起止日期，且开始不晚于结束。
2. 页面并行请求 `GET /v2/bi/business` 与 `GET /v2/bi/roi-daily`，共用可选 `shop_pk` 和成对的 `start_date`、`end_date`。例如核对 12 月 14 日单店数据时，在两个请求上都使用 `?shop_pk=7&start_date=2026-12-14&end_date=2026-12-14`，将 7 换成目标店铺内部主键。
3. 两个接口各自使用只读事务。比较前核对响应中的 `range`、`calculated_at` 和数据来源，不能假设跨请求共享同一快照。接口状态码和字段见[概览契约](../api/external-api.md#经营驾驶舱概览)。
4. 店铺对比取 `business.comparison`，每日趋势取 `business.series`，四个 ROI 取 `roi-daily` 的 `series`。日期均按 `Asia/Ho_Chi_Minh`，首尾两天都包含。快捷日期在点击时按当时越南日历换算，已应用区间不随零点自动重查，手动区间保持固定。

筛选卡片和图表不重复展示日期范围、时区、公式、缩放说明或历史快照时间。预测批次、广告采集、覆盖率和部分汇总信息直接取 `business.sources` 与 `forecast_quality`，合并为一个「预测与广告更新情况」Toast，10 秒自动关闭；正文不再保留相同状态区。店铺对比的预测净利列在数值旁用紧凑图标展示逐行覆盖质量：悬停或键盘聚焦显示覆盖详情、补估与未计入说明及口径，点击打开同内容说明弹窗，不在单元格内展开多行文案。

## 对比名单和趋势范围

「3 至 8 店」指店号。[名单判定](../../tts_erp_v2/analytics/shop_comparison.py)只纳入已授权的 TikTok 店铺，先取店铺别名，空值回退账号名称。名称从 3 至 8 中的一个数字开始，后接可选的「号」和「店」，允许空格。例如「3号店」和「8 店」都符合。

| 数据 | 选择全部店铺 | 选择单店 |
| --- | --- | --- |
| 店铺对比 | 名单内店铺和总计 | 页面按店筛选可见行，保留对比名单总计 |
| 每日 GMV、订单数、广告消耗与当前净利 | 授权店铺 | 仅所选店铺 |
| 每日 V15 预测净利及覆盖 | 对比名单 | 仅所选店铺 |
| [每日 ROI](bi-cockpit-zoom-and-roi-trend.md) | 授权店铺 | 仅所选店铺 |

对比表合计和趋势可能覆盖不同店铺。单店对账时核对订单归属日、采购成本、当日广告累计值、预测来源和覆盖。没有归属日的订单无法放进日期曲线。预测金额缺失、补估和部分覆盖见[预测核对](../business/profit-forecast-audit.md)。

## 历史汇总和实时回退

- [经营历史](../../tts_erp_v2/analytics/business_history.py)保存到 `analytics.bi_business_history`，覆盖至越南昨日。`business.history_at` 表示实际使用的历史快照时间。今天仍实时计算。店铺覆盖、批次、汇率和预测依据不符，快照不是越南当天生成或超过 15 分钟时，回退实时。全部历史查询还要处理无日期的已支付或取消订单。
- [日级 ROI](../../tts_erp_v2/analytics/cockpit.py)按当前窗口检查 `analytics.bi_shop_daily`。汇总不可用或日期范围内的广告记录更新晚于汇总时，回退日级引擎。`data_source` 返回 `preagg` 或 `engine`。
- 预聚合读取固定开启（原 `TTS_ERP_BI_PREAGG_READ` 开关已于 2026-12-18 移除）；表不可用、缺行、版本不符或快照过期时自动回退现算。核对时间差时先查数据来源和任务状态，再按[运行手册](../ops/tts-erp.md)处理。

## 兼容接口

| 接口 | 保留的调用方式 |
| --- | --- |
| `GET /v2/bi/cockpit` | 允许只传开始或结束日期，不传两端为全部历史。保留 `totals`、`previous`、`shops`、`top_spus` 和日序列。两端都给出时才计算前一等长窗口。原 `profit_basis=shop_comparison` 与 `through_yesterday` 兼容参数已于 2026-12-18 移除；预测净利与来源信息由 `GET /v2/bi/business` 提供。 |
| `GET /v2/bi/shop-comparison` | 支持 `period` 或一对日期。响应含逐店 `days`。现行 `business.comparison` 省略逐店日数组。见[独立对比契约](../api/external-api.md#经营驾驶舱店铺对比)。 |

旧版窗口汇总、Top SPU、上一周期和预聚合实现见[原设计](../archive/2026-12-15/design/bi-cockpit.md)。重现经营概览请使用本页开头的两个请求。

## 未结清利润契约

该只读页签，沿用 `page:bi-cockpit`。进入该页签时请求 `GET /v2/bi/outstanding-profit`。可选参数 `as_of_date` 为越南收盘日，省略时由服务端取越南昨日。手工日期只更新草稿，由「查询」应用；「昨日收盘」和「今日动态预测」点击后立即应用并重读，沿用已生效店铺，不提交未应用的店铺草稿。`shop_pk` 为单店内部主键，省略时返回授权范围内且被该批次覆盖的店铺。`run_id` 为明确选择的批次 UUID，切换店铺或日期时清除。无此批次或无权读取时返回 404。

响应为裸 JSON。前端在 [contracts.ts](../../frontend/src/pages/bi-cockpit/contracts.ts) 校验，使用 [OutstandingProfit.tsx](../../frontend/src/pages/bi-cockpit/OutstandingProfit.tsx) 与 [ForecastTables.tsx](../../frontend/src/pages/bi-cockpit/ForecastTables.tsx) 展示。业务依据见[预测留档与复盘](../business/profit-forecast-audit.md)。

| 响应字段 | 约定 |
| --- | --- |
| `asOfDate`、`timeZone`、`currency`、`knownAt` | 业务日、`Asia/Ho_Chi_Minh`、`CNY`、本次核对已知结果的时点 |
| `run`、`runs` | 当前版本与可选批次。批次包含 `runId`、`modelVersion`、`strategy`、`valuationBasis`、`isOfficial`、`cutoffExclusive`、`costAsOf` 和 `createdAt`。默认仅选正式批次。未标正式的 `as_of` 显示为离线，`restated` 显示为重估 |
| `totals`、`rows` | 由后端聚合的整批指标和各店指标。店铺多出 `shopPk` 与 `shopName`。无正式批次且未指定版本时，`run` 与 `totals` 均为 `null`，`rows` 为空。已覆盖但零单的店铺仍有一行 |
| `expectedContributionCny`、`stressContributionCny`、`v14ContributionCny` | 原批次客观、保守与 V14 贡献利润。缺少完整 V14 候选时对照可空。金额为人民币元十进制字符串 |
| `unbilledFullLossRate`、`signedUnbilledFullLossRate`、`confirmationRate` | 0 到 1 的十进制字符串，分母为零时为 `null`。确认覆盖率按单数，已签收为原未结清范围的子集 |
| `actualContributionCny`、`expectedMinusActualCny`、`stressMinusActualCny`、`v14MinusActualCny` | 只显示整批全部确认后的实际与三项偏差。正值为高估，负值为低估 |
| `pendingOrderCount`、`provisionalOrderCount`、`missingObservationCount` | 复盘时点最新的待出账、有账待核、无适用结算记录单数，含重开后的状态。与已确认数合计须等于原批单数。预测时的未出账及处理中单数保持冻结 |
| `matchedExpectedCny` | 与已确认实际利润同一订单集合的原客观预测，按分舍入。未确认任何订单时为空 |
| `matchedActualCny`、`matchedExpectedMinusActualCny`、`matchedStressMinusActualCny`、`matchedV14MinusActualCny` | 仅比较同一批已确认订单。部分确认时单表展示，不能填到整批字段 |

金额、比率、总计和差值均直接使用服务端结果。前端只做日期、单位和精度格式化。读取沿用共享请求等待预算、取消机制、冷却与手动重试。接口只提供店铺级汇总。页面不读取订单证据、原始账单或模型特征。
