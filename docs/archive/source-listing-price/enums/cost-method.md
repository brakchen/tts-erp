# 历史成本快照的 `cost_method`

> 2026-12-04 已归档，仅解释历史存储，不是当前业务或接口依据。

> 2026-12-03：成本快照和旧粗毛利日报的任务、实现、ORM 与查询 API 已退役。
> `reporting.product_cost_snapshots` 物理表仅保留历史数据。本页解释历史字段，不定义运行态接口。

| 历史值 | 含义 |
| --- | --- |
| `PURCHASE_PRICE` | 当次统一解析器得到的有效采购价 |
| `MANUAL_ENTRY` | 早期人工维护成本快照标签 |
| `SOURCE_PRICE` | 更早期货源挂牌价快照；不能作为确认采购成本 |

当前采购价由 `tts_erp_v2/reporting/purchase_cost.py` 直接解析：有效维护值优先，
缺失时使用同店同 SPU 已核实的历史 CNY 采购成交价。公共采集箱的挂牌参考价不进入采购成本。
商品与缺价接口不依赖这张历史表，当前 SPU 盈利只使用 `analytics.spu_profitability`。
历史表清理需另行确认数据保留策略与迁移执行授权，本次没有数据删除。
