# 经营驾驶舱（BI Cockpit）

> 页面：`/v2/pages/bi-cockpit` · 接口：`GET /v2/bi/cockpit` · 权限点：`page:bi-cockpit`
> 数据口径的最后更新：2026-12-07。

## 1. 目标与非目标

**目标**：一个只读单屏，回答“这段时间赚了多少、钱花在哪、哪家店/哪个 SPU 在拖后腿”。

**非目标**：

- 不做拖拽式自助分析、不做任意 SQL、不做数据集市；
- 不引入独立 BI 服务、第二套账号体系或第二套数据库凭据；
- 不在前端做财务聚合、阈值判断或业务状态推导。

## 2. 开源候选评估（GitHub API，2026-12-06）

筛选口径：创建于 2024 年及以后、近 90 天有提交、star ≥ 1k。

| 项目 | Star | 创建 | 最近提交 | 结论 |
| --- | ---: | --- | --- | --- |
| `Canner/WrenAI` | 18,482 | 2024-03 | 2026-12-02 | GenBI / text-to-SQL 引擎；需独立容器 + LLM，产出是“问数”而非固定驾驶舱 |
| `briefercloud/briefer` | 4,322 | 2024-09 | 2025-08-07 | notebook + 看板；约 4 个月无提交 |
| `quarylabs/quary` | 2,392 | 2024-02 | 2026-10-13 | 工程师向 BI（Rust/CLI），不是可嵌入 UI |
| `getnao/nao` | 2,053 | 2025-12 | 2026-12-06 | Agentic BI，需独立部署 + LLM |
| `Kaelio/ktx` | 1,651 | 2026-05 | 2026-12-01 | 面向 AI agent 的语义层，无驾驶舱 UI |
| `bruin-data/dac` | 808 | 2026-03 | 2026-12-04 | Dashboard-as-code（YAML/JSX），无可视化搭建 |
| `dbt-labs/dbt-charts` | 609 | 2026-08 | 2026-12-06 | dbt 生态 dashboard-as-code |

可嵌入但“不新”的成熟平台：

| 项目 | Star | 创建 | 最近提交 | 引入代价 |
| --- | ---: | --- | --- | --- |
| `metabase/metabase` | 50,814 | 2015-02 | 2026-12-06 | 独立 JVM 服务 + 独立 DB 凭据 + 独立账号体系 |
| `apache/superset` | 75,810 | 2015-07 | 2026-12-06 | 部署更重，同样是第二套服务与账号 |
| `dataease/dataease` | 24,768 | 2021-02 | 2026-12-04 | 中文生态好、iframe 方便，仍是独立 Java 服务 |
| `lightdash/lightdash` | 6,281 | 2021-03 | 2026-12-06 | 依赖 dbt 语义层，本仓库没有 |
| `rilldata/rill` | 3,023 | 2021-12 | 2026-12-06 | 面向文件/数仓 + DuckDB，不适合直接挂业务库 |
| `frappe/insights` | 1,054 | 2022-06 | 2026-12-04 | 技术栈接近（React），但绑定 Frappe 框架 |

**结论**：三个条件同时满足的项目里没有能直接嵌入 FastAPI + React 内网 ERP 的完整驾驶舱；能直接嵌入的成熟项目全部创建于 2015–2021，代价是第二套服务、账号与数据库凭据。因此采用原生页面 + **Apache ECharts 6.1.0**（Apache-2.0，<https://github.com/apache/echarts>）和 **echarts-for-react 3.1.0**（MIT，<https://github.com/hustcc/echarts-for-react>）绘制趋势与店铺对比；按需注册 `LineChart`/`BarChart` 与 `Grid`/`Legend`/`Tooltip`/`CanvasRenderer` 控制包体。日趋势在同图叠加 GMV、净利、预测净利、广告花费（左轴 CNY）与订单数（右轴），点击图例可隐藏或显示单条曲线。净利和预测净利独立展示。不引入独立 BI 服务。后续如确需自助分析，再单独评估 Metabase 只读嵌入。

## 3. 接口契约

`GET /v2/bi/cockpit?shop_pk=<int>&start_date=YYYY-MM-DD&end_date=YYYY-MM-DD`

- `shop_pk` 可省略：全部店铺。
- 时间窗口完全以前端传入的日期为准，与 `/v2/analytics/spu-roi` 的 `w_start` / `w_end` 同一口径：`start_date` 与 `end_date` 各自可选、可只给一端；两端都不传即全历史。
- 服务端**没有**默认窗口（不再有 `preset=7d|30d|90d`，也没有默认 30 天），**没有**跨度上限（不再有 366 天限制）；只有 `start_date > end_date` 返回 422。
- 页面首次加载不传日期，直接读全历史；日期框不随后端响应回填，只反映用户输入。调整开始/结束日期后点“应用”提交；清空两端再点“应用”即回到全历史。
- 页面不提供时间范围下拉。
- `range.preset`：任一端传入为 `custom`，两端都不传为 `all`。
- `range.start` / `range.end`：实际生效范围。请求缺省的那一端用本次事实数据的最早/最晚日补齐；完全没有数据时为 `null`，`days` 为 0、`series` 为空数组。
- 无归属日订单（`order_time`、`paid_at` 双空）保留在全历史 `totals`，但不进入每日净利、ROI、日级事实或日级订单计数，也不用于推导趋势起止日。只有这类订单时，汇总可以非零，`range.start/end=null`、`days=0`、`series=[]`；不伪造归属日。
- `previous`（上一周期）只在 `start_date` 与 `end_date` **同时**给出时计算，此时 `previous_start` / `previous_end` 为前一等长窗口；半开或全历史时 `previous` 与两个 previous 日期均为 `null`，页面不显示涨跌。
- 响应为裸 JSON（与 `/v2/analytics/spu-roi` 一致），不含 4 字段 envelope。

```json
{
  "range": {
    "start": "2026-11-07", "end": "2026-12-06", "days": 30, "preset": "custom",
    "timezone": "Asia/Ho_Chi_Minh", "timezone_source": "vietnam",
    "previous_start": "2026-10-08", "previous_end": "2026-11-06"
  },
  "scope": { "shop_pk": 12, "shop_count": 8 },
  "currency": { "display": "CNY", "usd_cny": "6.7686473", "vnd_cny": "...", "as_of": "..." },
  "totals": {
    "gmv": "...", "sales": "...", "net_revenue": "...", "net_profit": "...",
    "ad_spend": "...", "roi_real": "...", "order_count": 0,
    "refund_rate": "...", "spu_count": 0
  },
  "previous": { "gmv": "...", "order_count": 0, "ad_spend": "..." },
  "series": [{ "date": "2026-11-07", "gmv": "...", "order_count": 0, "ad_spend": "...", "net_profit": "...",
               "roi_real": "...", "roi_breakeven": "...",
               "ad_system_actual_roi": "...", "ad_system_breakeven_roi": null }],
  "shops": [{ "shop_pk": 1, "shop_id": "...", "account_name": "...", "shop_alias": null,
              "region": "VN", "gmv": "...", "order_count": 0, "ad_spend": "..." }],
  "top_spus": [{ "spu_pk": 1, "spu_id": "...", "title": "...", "shop_pk": 1,
                 "shop_id": "...", "shop_name": "...", "net_profit": "...", "gmv": "...",
                 "ad_spend": "...", "roi_real": "...", "refund_rate": "...", "order_count": 0 }],
  "data_source": "preagg",
  "snapshot": { "calculated_at": "...", "calculation_version": "bi-preagg-v2" }
}
```

金额与比率一律为 4 位小数字符串，`null` 表示无样本；前端只格式化，不重算。

- `data_source`：`preagg` 表示 `series` / `shops` / `previous` 读自店铺日级指标表
  `analytics.bi_shop_daily`；`engine` 表示这三段由事实 SQL 现算（指标表未覆盖该窗口、
  快照超过 30 分钟未刷新，或 `TTS_ERP_BI_PREAGG_READ=0`）。
- `totals_source`：`preagg` 表示 `totals` 与 `top_spus` 读自 SPU / scope 日级预聚合表
  `analytics.bi_spu_daily` / `analytics.bi_scope_daily`；`engine` 表示这两段由利润引擎
  现算（覆盖不全、版本不符、快照过旧，或 `TTS_ERP_BI_PREAGG_READ=0`）。两者不混合：
  一个窗口要么整窗走预聚合，要么整窗走引擎。
  **无界请求的守卫**：起始日无界（`start_date` 不给）且授权店铺里存在「已付款但
  `order_time` 与 `paid_at` 双空」的订单时，`totals_source` 一律是 `engine`。这类订单
  没有归属日，装不进按天分桶的预聚合表；而引擎在起始日无界时的日期谓词短路
  （`CAST(:ws AS timestamptz) IS NULL OR ...`）会把它算进 `totals`。守卫是**一条**
  `EXISTS` 查询（不按店循环），命中就整窗回退引擎（约 1.0–1.3 s），这样就不会静默
  少算；有界请求不守这条——引擎同样排除这类订单，两边一致。
- `snapshot`：`data_source=preagg` 时给出本窗口指标行的最新 `calculated_at` 与口径
  版本；`engine` 时为 `null`。

## 4. 指标口径与来源

| 指标 | 来源 | 口径 |
| --- | --- | --- |
| 窗口汇总、净收入、净利、真实 ROI、退款率、Top SPU | `totals_source=preagg` 时读 `analytics.bi_spu_daily` + `analytics.bi_scope_daily`；否则 `tts_erp_v2.analytics.spu_profitability.read_overview` | 单店与全店均复用共享盈利引擎；现算及预聚合统一越南日界。`totals` 覆盖完整宽集合，不受分页影响；`top_spus` 仍取明细集合。 |
| 日 GMV | `commerce.sales_orders` + `commerce.sales_order_lines` | paid 状态订单（`PAID_SALES_ORDER_STATUSES`）的 `quantity × unit_price`，VND → CNY |
| 日订单数 | 同上 | `count(DISTINCT order_pk)` |
| 日广告花费 | `plugin.ad_daily` | 只取 `endpoint = /oec_ads/shopping/v1/oec/stat/post_product_list`，避免 campaign 变更日志重复计入；USD → CNY |
| 日净利 | 利润引擎按日聚合（`read_daily_profit_and_roi_in_snapshot`） | 订单/退款/全损按 `COALESCE(order_time, paid_at)` 归属日，复用 v10 公式（已结算 SETTLEMENT、未结算估算、严格全损取消货本、广告消耗）；逐日值相加等于窗口 `net_profit`；不包含预计利润 |
| 按天四个 ROI（`roi_real` / `roi_breakeven` / `ad_system_actual_roi` / `ad_system_breakeven_roi`） | `data_source=preagg` 时读 `analytics.bi_shop_daily` 的分子分母分量；`data_source=engine` 时读利润引擎按日聚合（`read_daily_profit_and_roi_in_snapshot`） | 与同一行的 `net_profit` 同源同日界：先按天汇总分子分母再相除（跨店先对分量求和），不对各 SPU / 各店的 ROI 求平均；无广告消耗或分母 ≤ 0 时为 `null`；驾驶舱只做序列化，不重算 |
| 按天四个 ROI 与窗口 `totals` 一致（单日窗口 `start_date=end_date=d`，且 `data_source=engine`） | 同上 | 单日现算与共享盈利接口的同窗口 totals 一致。预聚合与现算同为越南日界，但预聚合保存分量的 NUMERIC 精度可能影响末位舍入；多日窗口不等于任意单日 ROI。 |
| 上一周期 | 同一条事实 SQL 的前一等长窗口 | 仅在 `start_date` 与 `end_date` 同时给出时计算，只提供 GMV / 订单数 / 广告花费；净利与 ROI 不做上一周期，避免再跑一次利润引擎。半开或全历史窗口返回 `null` |
| 店铺对比 | 同一批事实行按 `shop_pk` 汇总 | GMV / 订单数 / 广告花费；单店净利通过切换店铺查看 |
| 数据同步进度（页面顶部区块） | `GET /v2/sync/freshness-overview` | 全店铺视角五类：广告消耗 = `plugin.ad_daily` 最近写入（默认 48 小时规则）、广告状态 = `plugin.ad_campaigns` campaign 快照最近接收（默认 2 小时规则，2026-12-12 起改用快照源，与 SPU ROI「投广中」同源；此前看 `plugin.ad_today`）；订单 / 汇率 = `tiktok.orders` / `fx.sync` 最近一次成功（注册表周期红灯规则）；售后 = `tiktok.after_sales` 最近一次成功，默认超过 12 小时才算滞后（2026-12-11 起，周期判灯太敏感）。所有阈值自 2026-12-11 起读运行配置 `sync.status_lights.v1`（「运行配置」页维护，未发布时回退上述代码默认值）。severity 由后端判定，前端只做两档映射（正常 / 滞后，非 ok 一律红色滞后）；时间按越南时间（UTC+7）格式化展示 |

店铺经营对比表是纯展示：表头与单元格都不是按钮，不选中列或店铺，不显示较上期差额，点击也不发起请求。

对比区只保留表格、预测净利口径说明与各店缺失提示。按默认单价估算采购成本的提示行已按需求移除，
接口仍返回 `days` 与 `defaultPriceLines`，前端不再消费；
上期窗口已停算，接口不再返回 `previous` / `previousDays` 及各 `previous*` 计数。

最近 7 日、最近一个月和「全部时间」均含越南当天，手选区间按原日期查询。每日趋势用玫红色虚线绘制预测净利。部分汇总用空心菱形，悬停可查覆盖、补估及未计入笔数。全部订单均无法估值时保留断点。四个 ROI 趋势沿用原有指标定义。
净利与预测净利逐单共用已核算贡献，取消订单的费用与赔付也归属原创建日。未结清部分的普通净利使用当前凭据或原销售估算，预测净利优先取今日盘中批次，暂无批次时回到昨日正式预测，保留补估规则。
店铺表和趋势共用 `shop_comparison.read_shop_days`。服务端按越南订单创建日汇总已结清实际贡献和未结清 V15 客观贡献，再扣一次当日广告费。
先确定越南昨日的正式批次，再按订单匹配，避免同一订单在多日快照里反复出现。确认结算后，同一创建日的历史利润随之更新。
金额、空日和跨店部分汇总见[API 契约](../api/external-api.md#经营驾驶舱店铺对比)。

汇率来自 `fx.*` 缓存快照，与利润引擎 `_resolve_conversion_rates` 共用同一个 owner；缺失时返回 `503 FX_RATE_UNAVAILABLE`。

`ad_daily` 通过 `commerce.shops.shop_id = plugin.ad_daily.seller_id` 关联，所有事实查询都带 `authorized_shop_clause('s')`，与利润引擎的店铺授权口径一致。

### 4.1 店铺日级预聚合（`analytics.bi_shop_daily`）

`tts_erp_v2.analytics.bi_preagg` 由**独立 systemd timer**（`tts-erp-bi-preagg.timer`，
每 10 分钟）触发，不注册进 `tts_erp_v2.sync_worker.registry`。它对每个授权店铺
重算最近 30 天（含今天），窗口内**每天写一行**（没有业务数据的日期写零值、
`has_activity=false`），写阶段是单事务（按店删窗口内旧行 + 插入），被中断时
PostgreSQL 回滚，不留半成品。

读侧规则：

- 「某店某天没有行」只表示这一段没被作业覆盖过。请求窗口缺行、口径版本不符，
  或任一授权店铺最近 31 天内的 `calculated_at` 早于 30 分钟前，就**整窗回退现算**，
  不做「部分预聚合 + 部分现算」的混合。
- 授权过滤仍在读侧做：读侧按 `authorized_shop_clause` 取店铺，再读这些店铺的指标行。
- GMV / 广告花费存原生金额，读侧用响应里的单一汇率换算；`net_profit_cny` 是引擎
  输出的 CNY，无法还原，所以行上记了当轮汇率。30 天外的历史行保留写入时的汇率
  基准，汇率变动只影响最近 30 天（重算窗口内）。
- **汇率时点差**：预聚合路径下 ROI 的分母（`roi_spend_cny`）用的是**写入时汇率**下的
  CNY，而同一行展示的 `series.ad_spend` 是读时用当前快照汇率换算存储的 USD 金额。
  两者在汇率发生变动的窗口内不相等，于是拿 `net_profit / ad_spend` 复算不出
  `roi_real`。这是 `0101` 的既有设计（30 天外的历史行保留写入时的汇率基准），不是
  按天 ROI 引入的；按天 ROI 现在落在同一行上更容易被质疑，所以在这里写清楚。
- 数值按 `NUMERIC(24, 6)` 落库，与引擎现算值在 6 位小数上取整；响应仍按 4 位小数
  输出。
- 按天四个 ROI 落库的是**分子分母分量**，不是比值（迁移 `0102`）：`roi_nc_prime_cny`
  （净收入 − 严格全损成本）、`roi_spend_cny`（广告消耗）、`roi_cogs_kept_cny`
  （保留货本，逐 SPU 天截断后求和）、`roi_ad_gmv_cny`（广告归因 GMV）、
  `roi_ad_max_spend_cny`（广告保本可用消耗 = 净收入 − 全部货本）。比值不能跨店相加，
  读侧先对分量求和再相除，于是四个 ROI 与同一行的 `net_profit` 是同一个日界。
  分量为 0 时读侧按引擎的无解条件产出 `null`，写入侧不塞 0 伪造有解。
- 口径版本 `bi-preagg-v1` → `bi-preagg-v2`：读侧任一行版本不符即整窗回退现算。滚动作业
  只重算最近 30 天，30 天以外的历史行会一直回退，直到人工回填
  （`python -m tts_erp_v2.analytics.bi_preagg --days 3660`）。生产指标表当前 0 行、
  `tts-erp-bi-preagg.timer` 未安装，本次升版**没有存量行失效、不需要回填**。
  **版本升级后必须人工跑一次全历史回填**：作业的旧版本日修复每轮最多 64 个
  （店 × 天），只补被修的那一天、不补中间空洞，靠它自愈整表会跑很久，期间无界
  视图一直回退引擎（结果正确、只是慢）。自愈只用来兜小残渣，不能替代人工回填。
- `TTS_ERP_BI_PREAGG_READ=0` 是回滚开关：强制走纯现算路径，指标表保留。

## 5. 时区

- 单店、全部店铺、现算与预聚合统一使用盈利引擎的越南日历 `Asia/Ho_Chi_Minh`（UTC+7），不随店铺 region 切换。
- 返回 `timezone_source=vietnam`，页面标注“越南时间（UTC+7）”；日期起止转换为越南零点对应的 UTC 半开区间。
- 店铺日级及 SPU 日级预聚合版本分别升级为 `bi-preagg-v3-vietnam` 与 `bi-spu-preagg-v2-vietnam`。旧版本不参与新口径读取；覆盖不足时沿原路径回退现算，后续由原定时重算修复旧版本。
- 原始 UTC 时间戳不变，广告日事实仍按 `day` 日期标签读取，不重写历史事实。
- 经营驾驶舱、重点关注 SPU、SPU ROI 和广告日明细共用 `frontend/src/shared/reporting-time.ts`。快捷日期、同步时间、汇率快照、预测批次、广告写入与更新时间均按 `Asia/Ho_Chi_Minh` 展示。日历计算与浏览器所在地区和夏令时无关。预聚合的最近报表日范围也在越南零点切换。

## 6. 权限与页面

- 页面：`/v2/pages/bi-cockpit`，要求 `page:bi-cockpit`；内置角色 admin / operator / viewer 均默认授予。
- 接口：`/v2/bi/` 登记为 READONLY 前缀，`readonly` 及以上可读；API key 不持有页面权限，仅受角色矩阵约束。
- 侧边栏：挂在“经营分析”分组首位。
- 页面布局自上而下：数据同步进度区块、筛选卡、店铺经营对比表、「每日趋势」与「四个 ROI 每日趋势」两张图卡。顶部六张指标卡（GMV / 净收入 / 净利 / 广告花费 / 真实 ROI / 订单数）已按需求移除，`totals` / `previous` 契约保留，接口不变。
- 页面最顶部（店铺经营对比之上）是「数据同步进度」区块（`role="region" aria-label="数据同步进度"`）：广告消耗 / 广告状态 / 订单 / 售后 / 汇率五项的最近同步时间、后端判定的 severity（前端展示为正常 / 滞后两档）与说明；读取失败时区块降级为“同步状态加载失败”，不影响主数据。

## 7. 验证

### 加载占位

店铺经营对比和下方经营数据分别按各自请求状态显示骨架屏：对比区只预留十列表格，
经营区预留两张 300px 趋势图。首次进入、切换对比周期及重新查询均使用相同占位；
刷新时隐藏旧数据与旧日期范围，对比区沿用上次行数预留空间。标题和筛选控件保留可操作，
两个区域独立完成、独立替换；店铺对比失败后保留同尺寸的静态骨架（停止动画、`aria-busy=false`），
沿用 toast 显示明确的网络、超时或服务错误与重试入口。手动重试恢复动态骨架，不清空成仅有标题的面板。
读取沿用共享 30 秒等待预算，不自动重试，超时后的迟到响应不能覆盖当前失败或后续请求。空结果显示原有空态。

骨架直接组合已锁定的 `@heroui/react` 3.2.6 `Skeleton`（MIT，
[官方文档](https://heroui.com/en/docs/react/components/skeleton)），无新增依赖和业务计算。
占位内容对辅助技术隐藏，所属容器用 `aria-busy` 标注等待状态，进度由已有 toast 播报；
用户开启减少动态效果时停止骨架动画。

- `tests/api/test_bi_cockpit.py`：totals 与日趋势/店铺汇总一致、上一周期、单店时区、全店越南日界、半开与超长窗口（不再 422）、全历史默认窗口、起止倒置仍 422、页面路由、按天四个 ROI（有广告消耗/无广告消耗/有严格全损三类日子）与同窗口 `totals` 及 `spu-roi` 同日 `totals` 一致、无事实的日期四个 ROI 补 `null`。
- `tests/api/test_sync_freshness_overview_api.py`：`/v2/sync/freshness-overview` 五源顺序与标签、广告事实写入、job 成功/失败归因、未运行探针的 unknown 分支、鉴权 401；广告状态 2 小时与售后 12 小时 staleness 边界、运行配置 `sync.status_lights.v1` 阈值接线。
- `frontend/src/pages/bi-cockpit/*.test.ts(x)`：趋势卡渲染、Top SPU 深链、错误重试、数据同步进度区块渲染与失败降级。
- 手工：同一店铺同一窗口，驾驶舱 KPI 与 `/v2/pages/spu-roi` 的 totals 一致。

## 8. 未结清利润契约

经营驾驶舱新增只读页签，沿用 `page:bi-cockpit`。进入该页签时请求 `GET /v2/bi/outstanding-profit`。可选参数 `as_of_date` 为越南收盘日，省略时由服务端取越南昨日。`shop_pk` 为单店内部主键，省略时返回授权范围内且被该批次覆盖的店铺。`run_id` 为明确选择的批次 UUID，切换店铺或日期时清除。无此批次或无权读取时返回 404。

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


## 2026-12 经营概览读取

页面并行读取 GET /v2/bi/business 和 GET /v2/bi/roi-daily。两者共用可选 shop_pk 和成对的 start_date、end_date，越南自然日，省略日期表示全部历史。各自返回 range、series 和 calculated_at。经营响应另含 comparison、empty、sources、forecast_quality、history_at。单店仅筛选趋势和表格可见行，保留授权 3 至 8 店总计。对比表省略 days。旧接口仍可用。

bi_preagg 命令在日常任务之后用独立只读快照计算截至越南昨日的每日经营分量，按店写入 analytics.bi_business_history，整批提交。全量更新覆盖历史修正，成本随历史增长。观察定时任务耗时和 business_history 阶段失败日志。新旧汇率、预测运行、日期、覆盖店铺或批次不匹配、超过 15 分钟、无日期已支付或取消订单影响全部历史时回退实时。今天实时估值。历史可能滞后一轮，history_at 显示历史快照时间。TTS_ERP_BI_PREAGG_READ=0 可禁用两条接口的汇总读取。

ROI 只校验本期，广告写入晚于日汇总时回退日级引擎。两个响应分别使用只读事务，不保证跨请求同一数据库快照。回退前端可恢复原版，旧接口及旧响应不依赖新表。
