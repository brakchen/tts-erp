# SPU 盈利查询与响应

适用于 `GET /v2/analytics/spu-roi`。金额定义见[业务契约](../business/spu-profitability.md)。全店经营与[重点关注](focused-spus.md)共用一个页面。旧版查证面板及四个钻取接口已移除。

## 复现页面请求

以下用内部店铺主键 7 和越南日期举例。请求时将查询串接在路径后的 `?` 之后。页面会恢复已保存的日期或 URL 条件，核对时以实际请求为准。

| 目标 | 查询字符串 |
| --- | --- |
| 单店全店，指定一天 | `report_version=2&view=overview&profit_basis=model&shop_pk=7&w_start=2026-12-15&w_end=2026-12-15` |
| 同店同日，完整关注名单 | `report_version=2&view=overview&profit_basis=model&shop_pk=7&scope=focused&w_start=2026-12-15&w_end=2026-12-15` |
| 全部授权店铺，全部历史 | `report_version=2&view=overview&profit_basis=model&scope=all&focus=include` |
| 全部授权店铺的关注商品 | `report_version=2&view=overview&profit_basis=model&scope=all&focus=only` |

- 两个视图的初始日期均为越南今天。清空日期后不传两端，含今天。只传店铺时服务端不会替调用方补今天。
- `scope=all` 与 `shop_pk` 互斥。`scope=focused` 需要 `shop_pk`。临时 `spu_ids` 只用于单店全店明细，不得与 `q` 同传。明细筛选不改变汇总。
- 需要 `profit_basis=model` 和 `view=overview`（默认）。`through_yesterday` 参数已于 2026-12-18 移除，全部历史包含越南当天。`report_version` 已不切换契约，省略或传 `2` 都按本契约执行，其他值 422。仅有关注授权的会话需要明确传 `report_version=2&scope=focused`，见[权限表](../api/external-api.md#spu-roi-报表-v2)。
- `listed_only` 与 `delisted_only` 互斥。`ad_delivery=inactive` 包含所有非投放中状态。默认排序为 `roi_real` 升序，`limit` 默认 100、最大 500，`offset` 从 0 开始。
- 参数冲突返回 422。通用汇率缺失返回 503 `FX_RATE_UNAVAILABLE`，价格统计汇率错误返回 503 `PRICE_FX_UNAVAILABLE`。

旧精简列表 `view=table` 与无版本兼容契约已于 2026-12-18 下线，一律返回 422。`scope=focused&profit_basis=model_projection` 仍保留，只替换预计净利润，现值留在 `net_profit`，汇总使用整店范围；其他范围传 `model_projection` 返回 422。

## 如何解读响应

| 字段 | 含义 |
| --- | --- |
| `items`、`total`、`totals` | 本页行、匹配行数和后端汇总。分页不能用于重建汇总。 |
| `meta.profit_basis`、`meta.sources` | 非空模型报表返回。先检查请求模式与来源时间。 |
| `profit_basis=model` | `current_net_profit` 为当前净利润，`net_profit` 与 `projected_net_profit` 为模型口径。预计收入、预计货本及预测广告费与当前指标分别展示。 |
| `meta.reportScope` | 核对范围、店铺、名单数和无活动数。`emptyFocus=true` 时返回空数组和空的 `totals` 对象，不提供估值来源。 |
| `forecast_quality` | 用于判断估值覆盖、缺失和补估。`meta.projection.status=offline` 是已退役的统计投影标志。 |
| `priceStats`、`priceCoverage` | 见[单店价格统计](spu-price-statistics.md)。缺测不能当作零价格。 |

## 从代码定位偏差

1. [前端请求](../../frontend/src/pages/spu-profitability/query.ts)组装店铺、日期、范围和模型参数。[HTTP 入口](../../tts_erp_v2/analytics/spu_roi.py)检查组合、解析排序并序列化金额。
2. [领域入口](../../tts_erp_v2/analytics/spu_profitability/__init__.py)分别调用 `read_overview` 与 `read_listing`。一次读取在[一致性快照](../../tts_erp_v2/analytics/spu_profitability/_snapshot.py)内完成，跨请求比较还须核对计算时点。
3. [窗口查询](../../tts_erp_v2/analytics/spu_profitability/_window_query.py)装配业务事实。[模型归属](../../tts_erp_v2/analytics/spu_profitability/_model_profit.py)把订单贡献分摊给商品，整店广告费与商品广告费各在自己的范围扣除。
4. 结算差异检查[财务读源](finance-direct.md)，估值批次差异检查[预测核对](../business/profit-forecast-audit.md)。整店汇总保留未关联商品的份额，明细之和可能不同。

[原实施方案](../archive/2026-12-15/design/spu-profitability-technical-design.md)包含旧页面、门禁和钻取设计，仅用于追溯。
