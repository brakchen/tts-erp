# 经营驾驶舱（BI Cockpit）

> 页面：`/v2/pages/bi-cockpit` · 接口：`GET /v2/bi/cockpit` · 权限点：`page:bi-cockpit`
> 数据口径的最后更新：2026-12-06。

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

`GET /v2/bi/cockpit?shop_pk=<int>&preset=7d|30d|90d&start_date=YYYY-MM-DD&end_date=YYYY-MM-DD`

- `shop_pk` 可省略：全部店铺。
- `start_date` 与 `end_date` 必须同时出现；跨度 ≤ 366 天；否则 422。
- API 默认 `preset=30d`；页面首次加载不传预设或日期，直接使用该默认 30 天范围，日期框随后展示实际起止。
- 页面不提供时间范围下拉；调整开始/结束日期后点“应用”提交，跨度 ≤366 天由前后端同时校验。
- 响应为裸 JSON（与 `/v2/analytics/spu-roi` 一致），不含 4 字段 envelope。

```json
{
  "range": {
    "start": "2026-11-07", "end": "2026-12-06", "days": 30, "preset": "30d",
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
  "series": [{ "date": "2026-11-07", "gmv": "...", "order_count": 0, "ad_spend": "...", "net_profit": "..." }],
  "shops": [{ "shop_pk": 1, "shop_id": "...", "account_name": "...", "shop_alias": null,
              "region": "VN", "gmv": "...", "order_count": 0, "ad_spend": "..." }],
  "top_spus": [{ "spu_pk": 1, "spu_id": "...", "title": "...", "shop_pk": 1,
                 "shop_id": "...", "shop_name": "...", "net_profit": "...", "gmv": "...",
                 "ad_spend": "...", "roi_real": "...", "refund_rate": "...", "order_count": 0 }]
}
```

金额与比率一律为 4 位小数字符串，`null` 表示无样本；前端只格式化，不重算。

## 4. 指标口径与来源

| 指标 | 来源 | 口径 |
| --- | --- | --- |
| 窗口汇总、净收入、净利、真实 ROI、退款率、Top SPU | `tts_erp_v2.analytics.spu_profitability.read_overview` | 与 `/v2/analytics/spu-roi` 完全同源；`totals` 覆盖完整 scope，不受 `limit` 影响 |
| 日 GMV | `commerce.sales_orders` + `commerce.sales_order_lines` | paid 状态订单（`PAID_SALES_ORDER_STATUSES`）的 `quantity × unit_price`，VND → CNY |
| 日订单数 | 同上 | `count(DISTINCT order_pk)` |
| 日广告花费 | `plugin.ad_daily` | 只取 `endpoint = /oec_ads/shopping/v1/oec/stat/post_product_list`，避免 campaign 变更日志重复计入；USD → CNY |
| 日净利 | 利润引擎按日聚合（`read_daily_net_profit`） | 订单/退款/全损按 `COALESCE(order_time, paid_at)` 归属日，复用 v10 公式（已结算 SETTLEMENT、未结算估算、严格全损取消货本、广告消耗）；逐日值相加等于窗口 `net_profit`；不包含预计利润 |
| 上一周期 | 同一条事实 SQL 的前一等长窗口 | 仅提供 GMV / 订单数 / 广告花费；净利与 ROI 不做上一周期，避免再跑一次利润引擎 |
| 店铺对比 | 同一批事实行按 `shop_pk` 汇总 | GMV / 订单数 / 广告花费；单店净利通过切换店铺查看 |
| 缺成本 SPU、同步落后 | `/v2/reporting/coverage`、`/v2/sync/status` | 前端并行读取，不在本接口重复实现 |

汇率来自 `fx.*` 缓存快照，与利润引擎 `_resolve_conversion_rates` 共用同一个 owner；缺失时返回 `503 FX_RATE_UNAVAILABLE`。

`ad_daily` 通过 `commerce.shops.shop_id = plugin.ad_daily.seller_id` 关联，所有事实查询都带 `authorized_shop_clause('s')`，与利润引擎的店铺授权口径一致。

## 5. 时区

- **单店**：使用店铺 region 对应的 IANA 时区（`reporting_timezone`），日期窗口按店铺本地日历解释，默认终点 T-1。
- **全部店铺**：沿用利润引擎既有的跨店兼容口径 UTC，响应 `timezone_source=all-shops-utc`，页面明确标注“全部店铺 · UTC 日界”。
- 不猜测、不混用：两种口径不会在同一响应里混合。

## 6. 权限与页面

- 页面：`/v2/pages/bi-cockpit`，要求 `page:bi-cockpit`；内置角色 admin / operator / viewer 均默认授予。
- 接口：`/v2/bi/` 登记为 READONLY 前缀，`readonly` 及以上可读；API key 不持有页面权限，仅受角色矩阵约束。
- 侧边栏：挂在“经营分析”分组首位。
- 页面只做展示：涨跌百分比命名为 `displayChange`，仅用于 UI，不参与任何业务判断。

## 7. 验证

- `tests/api/test_bi_cockpit.py`：totals 与日趋势/店铺汇总一致、上一周期、单店时区、全店 UTC、参数校验、页面路由。
- `frontend/src/pages/bi-cockpit/*.test.ts(x)`：服务端数值直接展示、Top SPU 深链、错误重试、展示差值边界。
- 手工：同一店铺同一窗口，驾驶舱 KPI 与 `/v2/pages/spu-roi` 的 totals 一致。
