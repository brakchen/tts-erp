# `reporting.product_cost_snapshots.cost_method` — 单位采购成本来源

当前新生成的成本快照统一使用 `PURCHASE_PRICE`；读取侧保留历史标签兼容：

| 值 | 含义 | 写入 / 读取 |
| --- | --- | --- |
| `PURCHASE_PRICE` | 统一解析器得到的当前有效采购价 | 当前新快照使用；读取侧接受 |
| `MANUAL_ENTRY` | 历史人工维护成本快照 | 当前不再生成；成本查询、覆盖率及日利润仍接受历史行 |

统一解析由 `tts_erp_v2/reporting/purchase_cost.py` 拥有：当前有效维护值 `procurement.manual_product_costs` 优先，缺失时使用已核实匹配店铺和 SPU 的 `miaoshou.purchase_prices` 历史 CNY 成交价。历史标签和存储表名不构成多个业务采购价字段。

公共采集箱的 `procurement.procurement_products.source_unit_cost` 是 1688 挂牌价，保留作货源参考和成交价差异核验，不创建成本快照，也不进入 ROI。历史 `SOURCE_PRICE` 快照保留为审计事实，成本查询、覆盖率和日利润计算忽略它。统一采购价缺失时不写新快照，SPU 进入缺成本清单；SPU ROI 使用 `DEFAULT_K1` 40 CNY/件并标明来源。
