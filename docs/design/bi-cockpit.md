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

**结论**：三个条件同时满足的项目里没有能直接嵌入 FastAPI + React 内网 ERP 的完整驾驶舱；能直接嵌入的成熟项目全部创建于 2015–2021，代价是第二套服务、账号与数据库凭据。因此采用原生页面 + **Apache ECharts 6.1.0**（Apache-2.0，<https://github.com/apache/echarts>）和 **echarts-for-react 3.1.0**（MIT，<https://github.com/hustcc/echarts-for-react>）绘制趋势与店铺对比；按需注册 `LineChart`/`BarChart` 与 `Grid`/`Legend`/`Tooltip`/`CanvasRenderer` 控制包体。日趋势在同图叠加 GMV、净利、广告花费（左轴 CNY）与订单数（右轴），点击图例可隐藏或显示单条曲线；净利为逐日重算值，不包含预计利润。不引入独立 BI 服务。后续如确需自助分析，再单独评估 Metabase 只读嵌入。

## 3. 接口契约

`GET /v2/bi/cockpit?shop_pk=<int>&start_date=YYYY-MM-DD&end_date=YYYY-MM-DD`

- `shop_pk` 可省略：全部店铺。
- 时间窗口完全以前端传入的日期为准，与 `/v2/analytics/spu-roi` 的 `w_start` / `w_end` 同一口径：`start_date` 与 `end_date` 各自可选、可只给一端；两端都不传即全历史。
- 服务端**没有**默认窗口（不再有 `preset=7d|30d|90d`，也没有默认 30 天），**没有**跨度上限（不再有 366 天限制）；只有 `start_date > end_date` 返回 422。
- 页面首次加载不传日期，直接读全历史；日期框不随后端响应回填，只反映用户输入。调整开始/结束日期后点“应用”提交；清空两端再点“应用”即回到全历史。
- 页面不提供时间范围下拉。
- `range.preset`：任一端传入为 `custom`，两端都不传为 `all`。
- `range.start` / `range.end`：实际生效范围。请求缺省的那一端用本次事实数据的最早/最晚日补齐；完全没有数据时为 `null`，`days` 为 0、`series` 为空数组。
- `previous`（上一周期）只在 `start_date` 与 `end_date` **同时**给出时计算，此时 `previous_start` / `previous_end` 为前一等长窗口；半开或全历史时 `previous` 与两个 previous 日期均为 `null`，页面不显示涨跌。
- 响应为裸 JSON（与 `/v2/analytics/spu-roi` 一致），不含 4 字段 envelope。

```json
{
  "range": {
    "start": "2026-11-07", "end": "2026-12-06", "days": 30, "preset": "custom",
    "timezone": "Asia/Ho_Chi_Minh", "timezone_source": "shop",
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
| 窗口汇总、净收入、净利、真实 ROI、退款率、Top SPU | `totals_source=preagg` 时读 `analytics.bi_spu_daily` + `analytics.bi_scope_daily`；否则 `tts_erp_v2.analytics.spu_profitability.read_overview` | **单店**与 `/v2/analytics/spu-roi` 同源；**全店不同源**：全店 `totals` / `top_spus` 由预聚合表按**各店本地日界**落库后跨店求和（`GROUP BY spu_pk`），而 `/v2/analytics/spu-roi` 的全店口径仍走利润引擎、仍按引擎的 UTC 日界——两者日界不同、数值不要求相等（全店预聚合 totals = 各店单独走引擎的结果之和，各店按自己的本地日；单店口径不变）。`totals` 覆盖完整 scope（宽集合：全部状态，不受目录过滤影响），不受 `limit` 影响；`top_spus` 只来自明细集合（在售），与 `overview.items` 同口径 |
| 日 GMV | `commerce.sales_orders` + `commerce.sales_order_lines` | paid 状态订单（`PAID_SALES_ORDER_STATUSES`）的 `quantity × unit_price`，VND → CNY |
| 日订单数 | 同上 | `count(DISTINCT order_pk)` |
| 日广告花费 | `plugin.ad_daily` | 只取 `endpoint = /oec_ads/shopping/v1/oec/stat/post_product_list`，避免 campaign 变更日志重复计入；USD → CNY |
| 日净利 | 利润引擎按日聚合（`read_daily_profit_and_roi_in_snapshot`） | 订单/退款/全损按 `COALESCE(order_time, paid_at)` 归属日，复用 v10 公式（已结算 SETTLEMENT、未结算估算、严格全损取消货本、广告消耗）；逐日值相加等于窗口 `net_profit`；不包含预计利润 |
| 按天四个 ROI（`roi_real` / `roi_breakeven` / `ad_system_actual_roi` / `ad_system_breakeven_roi`） | `data_source=preagg` 时读 `analytics.bi_shop_daily` 的分子分母分量；`data_source=engine` 时读利润引擎按日聚合（`read_daily_profit_and_roi_in_snapshot`） | 与同一行的 `net_profit` 同源同日界：先按天汇总分子分母再相除（跨店先对分量求和），不对各 SPU / 各店的 ROI 求平均；无广告消耗或分母 ≤ 0 时为 `null`；驾驶舱只做序列化，不重算 |
| 按天四个 ROI 与窗口 `totals` 一致（单日窗口 `start_date=end_date=d`，且 `data_source=engine`） | 同上 | 只在 `data_source=engine` 且窗口是单日（`start_date=end_date=d`）时成立：按天 ROI(d) 与驾驶舱同窗口 `totals` 的四个 ROI 逐项精确相等；`/v2/analytics/spu-roi` 同店铺同日 `totals` 是同一个数（它按 2 位小数显示，驾驶舱按 4 位小数显示）。多日窗口的窗口 `totals` 不等于其中任一天，跨天相加也不等于窗口值（保留货本逐 SPU 截断），属预期。`data_source=preagg` 时这一行不成立：按天 ROI 走各店本地日界，而窗口 `totals` 的日界跟着 `totals_source` 走——`totals_source=preagg` 时是各店本地日界（全店口径下与按天 ROI 同日界），`totals_source=engine` 时才是引擎的 UTC 日界（全店口径），两者日界不同；单店时两者日界一致，但预聚合的 ROI 来自落库分量（`NUMERIC(24, 6)`），也不保证与引擎现算逐位相等 |
| 上一周期 | 同一条事实 SQL 的前一等长窗口 | 仅在 `start_date` 与 `end_date` 同时给出时计算，只提供 GMV / 订单数 / 广告花费；净利与 ROI 不做上一周期，避免再跑一次利润引擎。半开或全历史窗口返回 `null` |
| 店铺对比 | 同一批事实行按 `shop_pk` 汇总 | GMV / 订单数 / 广告花费；单店净利通过切换店铺查看 |
| 缺成本 SPU、同步落后 | `/v2/reporting/coverage`、`/v2/sync/status` | 前端并行读取，不在本接口重复实现 |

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

- **单店**：使用店铺 region 对应的 IANA 时区（`reporting_timezone`），日期窗口按店铺本地日历解释；窗口边界完全由请求日期决定，没有服务端默认终点（不再有 T-1 默认窗口）。预聚合与现算两条路径口径一致。
- **全部店铺**：日界标签跟**头条数字的实际口径**走，也就是 `totals` / `top_spus`。两者都走引擎现算（`data_source=engine` 且 `totals_source=engine`）时沿用利润引擎既有的跨店兼容口径 UTC，响应 `timezone_source=all-shops-utc`，页面标注“全部店铺 · UTC 日界”。只要有一侧走预聚合（`data_source=preagg` 或 `totals_source=preagg`）就按**各店本地日界**（指标表只存各店本地一套日界，全店聚合时把各店本地日行直接相加），响应 `timezone_source=all-shops-shop-local`、`timezone=shop-local`，页面标注“全部店铺 · 各店本地日界”。这与 AGENTS.md §4「报表日期按店铺本地时区分组」一致。
- 不猜测：单店永远是店铺本地；全店只有上面两种明确标注的口径，不存在第三种。
- **过渡状态**：`data_source=preagg` 且 `totals_source=engine` 时，`series` / `shops` / `previous` 按各店本地日界，而 `totals` / `top_spus` 由引擎现算（全店为 UTC 日界），窗口边界日可能相差少量金额。SPU 日级指标（`bi_spu_daily`）就位并回填后，`totals_source` 变为 `preagg`，`totals` / `top_spus` 与 `series` 一起切到同一日界。`series` 内部的 `net_profit` 与四个按天 ROI 已经是同源同日界（预聚合时都来自指标表，回退时都来自同一次引擎日读），不存在「净利走本地日界、ROI 走 UTC 日界」的混合。反过来的过渡状态（`data_source=engine` 且 `totals_source=preagg`）里，`series` 走引擎的 UTC 日界、`totals` / `top_spus` 走各店本地日界；标签按 `totals` 标成 `all-shops-shop-local`。
- 日期窗口为半开区间时（只给一端），缺省端按事实数据的最早/最晚日补齐，仅用于日趋势与 `range` 展示，不改变查询过滤条件。预聚合路径用 `has_activity` 推导同样的起止日，零填充行不会把区间撑大。

## 6. 权限与页面

- 页面：`/v2/pages/bi-cockpit`，要求 `page:bi-cockpit`；内置角色 admin / operator / viewer 均默认授予。
- 接口：`/v2/bi/` 登记为 READONLY 前缀，`readonly` 及以上可读；API key 不持有页面权限，仅受角色矩阵约束。
- 侧边栏：挂在“经营分析”分组首位。
- 页面只做展示：涨跌百分比命名为 `displayChange`，仅用于 UI，不参与任何业务判断。

## 7. 验证

- `tests/api/test_bi_cockpit.py`：totals 与日趋势/店铺汇总一致、上一周期、单店时区、全店 UTC、半开与超长窗口（不再 422）、全历史默认窗口、起止倒置仍 422、页面路由、按天四个 ROI（有广告消耗/无广告消耗/有严格全损三类日子）与同窗口 `totals` 及 `spu-roi` 同日 `totals` 一致、无事实的日期四个 ROI 补 `null`。
- `frontend/src/pages/bi-cockpit/*.test.ts(x)`：服务端数值直接展示、Top SPU 深链、错误重试、展示差值边界。
- 手工：同一店铺同一窗口，驾驶舱 KPI 与 `/v2/pages/spu-roi` 的 totals 一致。
