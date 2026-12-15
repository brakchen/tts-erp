# SPU 盈利查询与响应

适用于 `GET /v2/analytics/spu-roi`。金额定义见[业务契约](../business/spu-profitability.md)。标准页与[关注页](focused-spus.md)共用查询入口，二者传参不同。旧版查证面板及四个钻取接口已移除。

## 复现页面请求

下表以内部店铺主键 7 为示例。示例中的单日范围可替换为实际越南自然日。页面会恢复已保存的日期或 URL 条件，核对时以实际请求为准。

| 目标 | 查询字符串 |
| --- | --- |
| 单店标准页，指定一天 | `shop_pk=7&profit_basis=model&w_start=2026-12-15&w_end=2026-12-15` |
| 同店同日的关注页 | `shop_pk=7&scope=focused&profit_basis=model_projection&w_start=2026-12-15&w_end=2026-12-15` |
| 全部店铺，全部历史 | `scope=all&profit_basis=model` |
| 单店精简列表，不带模型预测 | `shop_pk=7&view=table` |

- `view` 默认 `overview`。标准页初始日期为越南今天，关注页初始为全部历史。清空日期后不传两端，含今天。页面默认日期不等于服务端的隐式过滤。
- `scope=all` 与 `shop_pk` 互斥。`scope=focused` 需要 `shop_pk`。`spu_ids` 仅用于单店，不得与关注范围或非空 `q` 同传。
- `profit_basis=model_projection` 要求 `scope=focused`。两种模型模式均不接受 `view=table`。只传 `shop_pk` 无法复现标准页的 V15 字段。
- `listed_only` 与 `delisted_only` 互斥。`ad_delivery=inactive` 包含所有非投放中状态。默认排序为 `roi_real` 升序，`limit` 默认 100、最大 500，`offset` 从 0 开始。
- 参数冲突返回 422。通用汇率缺失返回 503 `FX_RATE_UNAVAILABLE`，价格统计汇率错误返回 503 `PRICE_FX_UNAVAILABLE`。

## 如何解读响应

| 字段 | 含义 |
| --- | --- |
| `items`、`total`、`totals` | 本页行、匹配行数和后端汇总。分页不能用于重建汇总。 |
| `meta.profit_basis`、`meta.sources` | 指定模型模式时返回。先检查请求模式与来源时间。 |
| `profit_basis=model` | `current_net_profit` 为当前净利润，`net_profit` 与 `projected_net_profit` 为模型口径。预计收入、预计货本及预测广告费与当前指标分别展示。 |
| `profit_basis=model_projection` | `net_profit` 保持原口径。关注页读取 `totals.projected_net_profit` 表示整店预计净利润，不能以关注明细替代。 |
| `forecast_quality` | 用于判断估值覆盖、缺失和补估。`meta.projection.status=offline` 是已退役的统计投影标志。 |
| `priceStats`、`priceCoverage` | 见[单店价格统计](spu-price-statistics.md)。缺测不能当作零价格。 |

## 从代码定位偏差

1. [前端请求](../../frontend/src/pages/spu-profitability/query.ts)组装店铺、日期、范围和模型参数。[HTTP 入口](../../tts_erp_v2/analytics/spu_roi.py)检查组合、解析排序并序列化金额。
2. [领域入口](../../tts_erp_v2/analytics/spu_profitability/__init__.py)分别调用 `read_overview` 与 `read_listing`。一次读取在[一致性快照](../../tts_erp_v2/analytics/spu_profitability/_snapshot.py)内完成，跨请求比较还须核对计算时点。
3. [窗口查询](../../tts_erp_v2/analytics/spu_profitability/_window_query.py)装配业务事实。[模型归属](../../tts_erp_v2/analytics/spu_profitability/_model_profit.py)把订单贡献分摊给商品，整店广告费与商品广告费各在自己的范围扣除。
4. 结算差异检查[财务读源](finance-direct.md)，估值批次差异检查[预测核对](../business/profit-forecast-audit.md)。整店汇总保留未关联商品的份额，明细之和可能不同。

[原实施方案](../archive/2026-12-15/design/spu-profitability-technical-design.md)包含旧页面、门禁和钻取设计，仅用于追溯。
