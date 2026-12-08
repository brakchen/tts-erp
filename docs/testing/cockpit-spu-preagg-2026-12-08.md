# 驾驶舱 SPU 日级预聚合（阶段二 PR2b，2026-12-08）

> 范围：`GET /v2/bi/cockpit` 的 `totals` 与 `top_spus` 从利润引擎现算
> （`read_overview`）搬到日级预聚合表；`series` / `shops` / `previous`
> 保持阶段一的读法不变。目标：全店口径端到端进 500ms。
>
> 本次只做代码与测试：**不碰生产、不推送远端**。生产回填与启用由人工/后续步骤执行。

## 1. 目标

阶段一把 `series` / `shops` / `previous` 搬到 `analytics.bi_shop_daily` 之后，
剩下的耗时几乎全在 `read_overview`（它同时供 `totals` 与 `top_spus`）。PR2b
把这段搬成两张新表：

- `analytics.bi_spu_daily`：每 (店铺, SPU, 归属日) 一行的**可加事实**；
- `analytics.bi_scope_daily`：每 (店铺, 归属日) 一行的 scope 级全局去重计数。

## 2. 生产只读实测（MEASURE）

基线：master `b496ea4c`，2026-12-08，`default_transaction_read_only=on`。

### 2.1 端到端拆分

| 场景 | 端到端 `_cockpit_payload` | 其中 `read_overview` |
| --- | ---: | ---: |
| 全店 全历史（161 天） | 中位 1362 ms | 中位 1286 ms |
| 全店 30 天 | 中位 1045 ms | 中位 1027 ms |
| 单店 30 天 | 中位 388 ms | 中位 334 ms |

回填 `bi_shop_daily` 后 `data_source` 已是 `preagg`（series/shops/previous
走表），剩下的耗时几乎全在 `read_overview`——所以 PR2b 只解决 totals/top_spus。

### 2.2 引擎侧成本

| 引擎调用 | 全店全历史 | 全店 30 天 | 单店 30 天 |
| --- | ---: | ---: | ---: |
| `read_formula_constants_in_snapshot` | 224 ms（进程首调） | 63 ms | 36 ms |
| `read_spu_daily_facts_in_snapshot` | 3240 ms | 1546 ms | 252 ms |
| `read_shop_daily_scope_counts_in_snapshot` | 355 ms | 275 ms | 106 ms |
| 目录读 `_daily_scope_catalog`（在售） | 33 ms / 779 行 | 33 ms | 6 ms |
| 目录读 `_counting_scope_pks`（全部状态） | 48 ms / 1020 行 | 41 ms | 7 ms |
| Python 侧「按 SPU 分组 + `sum_spu_daily_facts` + `calculate`」 | 422 ms / 779 个 SPU | 186 ms / 760 | 24 ms / 106 |

两条结论：

1. **读侧绝不能把 4.6 万行日级事实拉回 Python 再分组**——必须在 SQL 里
   `GROUP BY spu_pk` 聚合（早期实测服务端聚合 5.7 万行约 60 ms）。
2. 逐 SPU 核对：用日级事实 sum + `calculate()` 重建的 `net_profit` 与
   `read_overview` 行 **0 处不一致**（三个场景都是）。

## 3. 集合语义（本次必须踩准的坑）

`_query_spu_roi(..., wide_totals=True)` 的两套集合：

- **宽集合（大盘）** `wide_pks`：`wide_spu_query(shop_pk=..., only_spu_pk=...)`，
  同授权范围、同店铺范围，**丢掉所有目录过滤**（状态、`spu_ids`、focused、搜索词）。
  `totals.row_count = len(wide_pks)`（实测全店 1020）。`money_total` 全部按宽集合
  行求和。
- **明细集合** `detail_pks`：`selected_spu_query(...)`（默认 `active_only=True`，
  在售 779 个）。`overview.items`（top_spus 的来源）= 明细行按 `net_profit` 降序、
  `limit=10`。

**坑**：引擎的 `_read_spu_daily_facts` 与 `_read_formula_constants` 用的是
`_daily_scope_catalog`（**明细/在售集合**），而窗口 totals 走宽集合。实测日级事实
只覆盖 779 个 SPU，重建净利合计 −68,753.72，而窗口 `totals.net_profit` =
−119,654.10。**PR2b 的作业必须按宽集合落库**，否则 totals 与窗口口径不一致。

订单类计数用 scope 级全局去重事实（`_SQL_ROI_ORDER_SCOPE` / `_SQL_ROI_REFUND_SCOPE` /
投影 scope 计数），再过 `calculate_order_metrics(...)`；`gmv` = scope orders 行的
gmv（含取消单行金额）÷ vnd_per_cny；`roi_real` = (Σnet_revenue − Σstrict_full_loss_cost) / Σspend。

## 4. 方案

### 4.1 表结构（迁移 `0104_bi_spu_daily`）

`analytics.bi_spu_daily`

- 主键 `(shop_pk, spu_pk, report_day)`；列 = `SpuDailyFacts` 的全部可加字段 +
  四个 `has_*_facts` 布尔 + `calculation_version` + `calculated_at`。
- 金额 `NUMERIC(24, 6)`，计数 `BIGINT`。**只存有事实的 (店, SPU, 天)，不做零填充**——
  「某 SPU 某天没有行」表示那天没有事实，不是那天是零。
- 索引 `(shop_pk, report_day)`。

`analytics.bi_scope_daily`

- 主键 `(shop_pk, report_day)`；列 = `ShopDailyScopeCounts` 的七个字段 +
  `has_activity` + `calculation_version` + `calculated_at`。
- **窗口内每店每天一行（零填充）**——它同时是两张新表的覆盖度标记。
- `has_activity` = scope 计数任一非零，或当天有广告事实。

### 4.2 作业（`tts_erp_v2.analytics.bi_preagg`）

- 每个店铺窗口在**同一个写事务**里写三张表：`bi_shop_daily`、`bi_spu_daily`、
  `bi_scope_daily`（后两张都是「窗口内按店删除后插入」）。
- 读阶段按店调 `read_spu_daily_facts_in_snapshot(..., wide=True)` 与
  `read_shop_daily_scope_counts_in_snapshot(...)`（scope 用
  `ProfitScope(shop_pk=店, start_date=窗口起, end_date=窗口止)`）。
- 保持既有性质：读阶段只读快照、写阶段单事务、中断不留半成品、抢不到 advisory lock
  就 skipped、幂等。
- `python -m tts_erp_v2.analytics.bi_preagg --days N` 行为不变（一次回填三张表）。
- 部署期容错：迁移与新代码之间若有一轮 timer 命中，作业只写已存在的表（不崩掉
  30 天滚动窗口），并打 warning。

### 4.3 读侧（`tts_erp_v2.analytics.cockpit`）

`_spu_preagg_overview(...)` 返回 totals 载荷 + top_spus 载荷 + basis，
或 `None`（表示整窗回退）。

覆盖度 / 版本 / 新鲜度判定照 `_preagg_facts` 的模式，但作用在 `bi_scope_daily` 上：

1. 窗口内每个 (店, 天) 都有行；
2. 全部 `calculation_version == SPU_CALCULATION_VERSION`（`"bi-spu-preagg-v1"`）；
3. 每店最近 31 天内 `max(calculated_at)` 不早于 30 分钟前；
4. `TTS_ERP_BI_PREAGG_READ=0` 时返回 `None`。

任一不满足 → **整窗回退** `read_overview`（不做混合）。响应新增
`totals_source`（`preagg` / `engine`）便于线上判断。

取数必须服务端聚合：

```sql
SELECT spu_pk, sum(<每个可加列>), bool_or(<四个 has_*>)
FROM analytics.bi_spu_daily
WHERE shop_pk = ANY(:pks) AND report_day BETWEEN :start AND :end
GROUP BY spu_pk
```

常量与公式都走引擎自己的实现：`read_formula_constants_in_snapshot(..., wide=True)`、
`formula_input_from_sums(...)` → `calculate(...)`、`scope_overall_ratios(...)`。
**读侧不新增第二套公式，也不新增第二套成本/费率/汇率解析。**

### 4.4 共享口径函数（`_formula_v10.py`）

- `SpuDailySums` + `formula_input_from_sums(...)`：从「已聚合的日级事实和」构造
  `FormulaInput`。`sum_spu_daily_facts` 内部也走它，因此读侧 SQL 聚合出的每 SPU
  合计与引擎求和同源。
- `scope_overall_ratios(...)`：大盘口径的六个比率/容量，返回 `roi_real` /
  `roi_breakeven` / `ad_system_actual_roi` / `ad_system_breakeven_roi` /
  `ad_system_max_ad_spend_cny` / `ad_system_remaining_ad_spend_capacity_cny`。
  无解条件与现有实现完全一致（`total_spend != 0` 才算 roi_real；保本分母
  `nc_prime - cogs_kept > 0`；广告保本需 `ad_max_spend > 0 and gmv_ad > 0`）。
  `_query_spu_roi` 改为调它，四个比率内部复用 `daily_roi_ratios`，因此窗口口径、
  按天口径与读侧口径共用同一套无解条件。

> 取舍说明：`scope_overall_ratios` 的入参比最初设想多一个 `cogs_total_cny`。
> 广告保本上限消耗是「净收入 − **全部**货本」，而保本分母用的是「保留货本」；
> 两者在 `cogs_all < strict_full_loss_cost` 时不相等，少一个入参就没法逐字复现
> 窗口 totals。

### 4.5 旧版本日修复（问题 1）

生产实测：`analytics.bi_shop_daily` 有 6 行 `calculation_version='bi-preagg-v1'`，
全部落在 `report_day=2016-11-30`。根因是 `MAX_WINDOW_DAYS=3660`：`--days 3661`
被 `main()` 拒绝，30 天的 timer 永远碰不到那一天——**没有任何合规路径能清掉它**。
任何触及那一天的 bounded 请求或 previous 窗口都会让 `_preagg_covers` 的版本判定
失败，整窗回退引擎（慢，但结果正确）。

做法：作业在读阶段找出**版本不符的那些 (店, 天)**，单独重算这些天并重写三张表里
对应的那一天。单轮有上限（`STALE_REPAIR_MAX_PAIRS = 64`），避免每 10 分钟重算全历史；
重算后版本变当前值，下一轮不再命中，因此幂等。窗口边界不再决定哪些天能被修掉，
以后再发生版本升级也不会永久留残渣。

**没有放宽 `MAX_WINDOW_DAYS`**：放宽只是把「一次性回填」变成唯一解，仍然要求
人工记得跑一次回填；旧版本日修复是作业自己的常态路径，不依赖人工动作。

### 4.6 失败信息（问题 2）

`bi_preagg.main()` 失败时除原有的 `event` / `status` / `error` 外，补充：

- `message`：脱敏后的异常消息；
- `traceback`：脱敏后的 traceback（能看出阶段）；
- `stage` / `shopPk` / `windowStart` / `windowEnd`：失败时正在处理哪一步、
  哪个店、哪一天。

脱敏规则：任何 `scheme://...` 形式的连接串整体替换、SQLAlchemy 的 `[parameters: ...]`
整体替换、`password/secret/token/api_key/authorization` 之类的键值对替换。

## 5. 验证计划

- 纯函数（不连库）：`tests/analytics/test_spu_preagg_formula.py`
  ——`formula_input_from_sums` 与 `sum_spu_daily_facts` 等价；
  `scope_overall_ratios` 与窗口 totals 的算术与无解条件；与 `daily_roi_ratios` 一致。
- 带库：`tests/analytics/test_spu_profitability_daily_facts.py`
  ——宽集合日级事实与常量覆盖非在售 SPU，默认口径不变；宽集合求和重建的窗口 totals
  与引擎现算相等。
- 带库：`tests/analytics/test_bi_preagg.py`
  ——作业写三张表；落库值 == 引擎当日值（逐字段）；零填充；旧版本日修复；失败输出。
- 带库：`tests/analytics/test_cockpit_preagg_read.py`
  ——预聚合可用时 totals / top_spus 与引擎现算逐字段一致；缺行 / 版本不符 / 快照过旧 /
  开关关闭时整窗回退且与现状一致。

## 6. 运维步骤（本次不执行）

1. 部署：流水线自动跑迁移 `0104_bi_spu_daily`（部署流水线在重启前执行）。
2. 一次性回填：

   ```bash
   python -m tts_erp_v2.analytics.bi_preagg --days 3660
   ```

3. 回填前读侧自动回退：表不存在 / 覆盖不全 / 版本不符 / 快照过旧 / 开关关闭，任一命中
   都整窗回退 `read_overview`，结果正确、速度不变。
4. 回填后核对 `totals_source`：`preagg` 表示已切到预聚合，`engine` 表示仍回退。
5. 回滚：`TTS_ERP_BI_PREAGG_READ=0` 强制走纯现算路径，指标表保留。

**生产回填与启用由人工/后续步骤执行，本次不做。**
