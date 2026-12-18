# 驾驶舱店铺日级预聚合读路径（2026-12-07）

> 范围：`GET /v2/bi/cockpit` 的 `series` / `shops` / `previous` 改为读
> `analytics.bi_shop_daily`；`totals` / `top_spus` 仍由利润引擎现算。
> 测量全程生产只读（`default_transaction_read_only=on`、`statement_timeout=60s`、
> `lock_timeout=1s`），未写入、未建表、未重启服务。

## 1. 目标

驾驶舱查询 500ms 内全部展示，最多不超过 1s。阶段一（投影 CTE 物化，PR #95）之后
生产实测仍是全店 3.8–6.1 秒，所以必须把读路径搬到日级指标表上。

## 2. 生产只读测量（MEASURE）

脚本与原始输出：`F:/MiniMax Work Result/tts-erp-bi-cockpit/prod_measure_phase2_baseline.py`
（同目录 `*_output.txt`、`prod_measure_readpath_plan.py`）。

### 2.1 组件拆分（部署后的代码，全店 6 个授权店铺）

| 场景 | 端到端 | `read_daily_net_profit_in_snapshot` | `read_overview` | 事实 SQL + 汇率 |
| --- | ---: | ---: | ---: | ---: |
| 全店 全历史（160 天） | 5805 ms | **4355 ms** | 1125 ms | ~320 ms |
| 全店 30 天 | 3104 ms | **1957 ms** | 1028 ms | ~120 ms |
| 单店 30 天 | 830 ms | 410 ms | 356 ms | ~65 ms |

- `read_overview` 的 SQL 只有 3 个 `read_batch`（585 + 215 + 35 ms），其余是 Python。
- 逐日净利那一步慢在 **Python 扇出**：全历史有 56,810 个「SPU × 天」键，每个键跑一次
  `calculate()`，全历史共 46,313 次调用、2063 ms（30 天 19,785 次、843 ms）。
- 结论：阶段一之后最大的瓶颈不是 `read_overview`，而是逐日净利。

### 2.2 指标表会有多少行、作业要花多久

| 项 | 全历史 | 最近 30 天 |
| --- | ---: | ---: |
| 销售键（SPU × 天） | 2,108（452 个 SPU） | 953（279） |
| 广告键（SPU × 天） | 56,790（917） | 22,014（896） |
| 两者并集（`bi_spu_daily` 规模） | 56,810 | 22,032 |
| 店铺 × 天（`bi_shop_daily` 规模） | 412 | 156 |

引擎逐日净利按店跑（`read_daily_net_profit_in_snapshot` 单店 scope）：

| 窗口 | 6 店总耗时 | `calculate()` |
| --- | ---: | ---: |
| 30 天 | 2493 ms | 18,542 次 / 804 ms |
| 全历史（一次性回填） | 5045 ms | 45,535 次 / 2040 ms |

### 2.3 读路径聚合成本（服务端）

用 `MATERIALIZED` CTE 造出与指标表同形状、同行数的结果集，再看外层聚合的节点耗时：

| 读路径动作 | 行数 | 服务端耗时 |
| --- | ---: | ---: |
| 按 SPU 聚合（Top SPU / totals 需要的形状） | 56,790 → 917 | **约 59 ms**（外层 HashAggregate 260.1 − 200.7 ms） |
| 按天聚合（日趋势） | 479 → 159 | 约 0.04 ms |
| 源表扫描参考：`ad_daily` 按（店铺, 天）聚合 | 161,064 → 479 | 42–47 ms |

## 3. 结论（IDENTIFY）

1. **只做店铺日级表**：读侧不再调用逐日净利（−4355 ms）与事实 SQL，全历史预计
   5805 ms → 约 1.4 s。`read_overview`（1125 ms）还在，**达不到 500ms**。
2. **要到 500ms 必须补 SPU 日级**（`bi_spu_daily`）：`totals`（`sales` / `net_revenue` /
   `roi_real` / `refund_rate` / `spu_count`）与 `top_spus` 都要 SPU 粒度。服务端聚合
   5.7 万行约 60 ms，读路径整体预计 100–250 ms，可行。
3. SPU 日级需要引擎补「按（SPU × 天）」的输出与几列日粒度成分（取消单 GMV、全状态
   严格全损件数等），本 PR 不做。

## 4. 实施（FIX）

| 文件 | 作用 |
| --- | --- |
| `alembic/versions/0101_bi_shop_daily.py` | 建 `analytics.bi_shop_daily`（含 `has_activity`）与 `(report_day)` 索引 |
| `alembic/versions/0102_bi_shop_daily_roi.py` | 给同一张表追加按天四个 ROI 的五个分子分母分量列（见第 10 节） |
| `tts_erp_v2/analytics/bi_preagg.py` | 预聚合作业 + `python -m` 一次性入口；窗口内**每天一行（零填充）** |
| `tts_erp_v2/analytics/cockpit.py` | 读侧：`series` / `shops` / `previous` 读指标表，覆盖不全或快照过旧整窗回退 |
| `scripts/systemd/tts-erp-bi-preagg.{service,timer}` | `Type=oneshot` + `OnCalendar=*:0/10` + `Persistent=true` |
| `scripts/envsetup/install-bi-preagg.py` | 渲染 / 检查 / 原子安装两个单元；不 enable、不 start |
| `frontend/src/pages/bi-cockpit/format.ts` | 新增 `all-shops-shop-local` 的日界文案 |

要点：

- **零填充**：`has_activity=false` 的日期也写行，于是「没有行」只可能表示没被作业覆盖过，
  读侧可以据此回退，而不会把没算过的日子静默当成 0。`has_activity` 同时用来推导
  「不传日期 = 全部历史」的有效起止日，并让 `shops` 只列出窗口内有业务的店铺。
- **回退条件**（任一满足就整窗回退，不做混合）：请求窗口缺行；窗口内出现口径版本不符
  的行；任一授权店铺最近 31 天内的 `calculated_at` 早于 30 分钟前；指标表不存在。（原
  `TTS_ERP_BI_PREAGG_READ=0` 开关已于 2026-12-18 移除。）
- **口径变更（已确认的决策 4）**：全店的 `series` / `shops` / `previous` 从 UTC 日界改为
  各店本地日界，响应 `timezone_source=all-shops-shop-local`。`totals` / `top_spus` 仍由
  引擎现算（全店 UTC），过渡期两者在窗口边界日可能相差少量金额，见
  `docs/design/bi-cockpit.md` §5。
- **不引入第二套公式**：净利与按天 ROI 走同一次引擎日读
  （`read_daily_profit_and_roi_in_snapshot`），GMV / 订单数 /
  广告花费的取数语义与驾驶舱事实 SQL 一致。
- 作业不改调度器、不注册进 `sync_worker.registry`、不改任何既有作业。

## 5. 验证（VERIFY）

- 仓库测试（CI `backend` job）：`tests/analytics/test_bi_preagg.py`（与引擎 / 驾驶舱逐日
  一致、零填充、中断不留半成品、并发被跳过、同窗口幂等、未注册进调度器）、
  `tests/analytics/test_bi_preagg_install.py`（单元渲染、路径拒绝、dry-run、幂等安装）、
  `tests/analytics/test_cockpit_preagg_read.py`（预聚合与现算逐字段一致、全店日界变更、
  覆盖不全 / 快照过旧 / 预聚合不可用回退、零填充不撑大区间、不列出无业务店铺）。
- 部署后生产只读复测：待合并部署并回填后补（记录在本文档第 8 节）。

## 6. 护栏（GUARD）

- 读侧每个响应带 `data_source`（`preagg` / `engine`）与 `snapshot`，出现非预期回退可直接
  从响应判断，不用猜。
- 覆盖度与新鲜度是**每次请求**都检查的硬条件，不依赖运维记得回填。
- 原 `TTS_ERP_BI_PREAGG_READ=0` 回滚开关已于 2026-12-18 移除；预聚合读取固定开启，回滚改为回退代码版本，指标表保留。

## 7. 运维步骤（人工执行，agent 不做）

1. 部署流水线自动跑 `alembic upgrade head` 建表（agent 不手动执行生产迁移）。
2. 应用机只读检查：`python3 scripts/envsetup/install-bi-preagg.py --repo /opt/tts-erp --env-file /opt/tts-erp/.env --service-user <user> --check`，再 `--dry-run` 复核。
3. root 执行 `--install` 原子写入 `/etc/systemd/system/`（不 enable、不 start）。
4. 一次性回填：`cd /opt/tts-erp && .venv/bin/python -m tts_erp_v2.analytics.bi_preagg --days 3660`
   （窗口要覆盖全部历史；`--days` 上限 3660）。
5. 启用定时器：`systemctl daemon-reload && systemctl enable --now tts-erp-bi-preagg.timer`。
6. 回填完成前，读侧因覆盖度不足自动走现算，行为不变；回填完成后自动切到预聚合。

## 8. 性能尝试台账

| 想法 | 基线 → 结果 | 结论 | 原因 |
| --- | --- | --- | --- |
| 投影 SQL 中间 CTE 物化（阶段一，PR #95） | 全店 30 天 24.8 s → 3.8 s | 保留 | 单条查询 16.5 s → 0.2 s，payload 逐字段一致 |
| 店铺日级预聚合 + 读侧（本 PR） | 全店全历史 5805 ms → 待部署后实测 | 待验证 | 去掉逐日净利 4355 ms 与事实 SQL；`read_overview` 仍在 |
| SPU 日级预聚合 + `totals`/`top_spus` 读侧 | 未实施 | 下一步 | 服务端聚合 5.7 万行约 60 ms，是达成 500ms 的必要条件 |
| Redis 缓存整包响应 | 未实施 | 暂不做 | 预聚合后读路径已是 4–5 条小查询；本机可用内存仅 376 MB |

## 9. 全店日界新旧对账（2026-12-07，生产只读）

old = 已部署全店 UTC 日界；new = 按本 PR 读侧语义模拟的各店本地日界（同一快照、同一汇率）。
生产上还没有指标表，所以 new 用同一批引擎接口与驾驶舱事实 SQL 现算，不读 `bi_shop_daily`。
全程只读，未写入、未建表、未重启。6 家授权店铺时区全部是 `Asia/Ho_Chi_Minh`（UTC+7）。

| 窗口 | 指标 | 旧（UTC） | 新（各店本地） | 差异 |
| --- | --- | ---: | ---: | ---: |
| 最近 30 天（2026-11-07..12-06） | GMV | 301,272.34 | 301,295.44 | +23.10（+0.01%） |
| | 订单数 | 1,782 | 1,782 | 0 |
| | 广告花费 | 144,373.10 | 144,373.10 | 0 |
| | 净利 | -30,802.37 | -30,796.16 | +6.21（+0.02%） |
| 全部历史（默认视图，2026-07-01..12-07，160 天） | GMV | 643,579.08 | 643,579.08 | 0 |
| | 订单数 | 3,903 | 3,903 | 0 |
| | 广告花费 | 319,926.06 | 319,926.06 | 0 |
| | 净利 | -68,335.80 | -68,335.80 | 0 |

- 区间与天数：两个窗口新旧完全一致（30 天 / 160 天，日期集合相同）。
- 逐日：30 天窗口 30 天全部有差异；全历史 160 天里 144 天有差异，首个差异日 2026-07-16。广告花费逐日 0 天差异（广告按 `plugin.ad_daily.day` 过滤，不做时区换算）。
- 单日最大差异：2026-12-04 净利 2,038.68 → 1,460.96（-577.72），GMV -1,521.56，订单 82 → 73。
- 店铺分布：全历史 6 家逐店逐项一致；30 天窗口只有 68309（GMV -295.56，订单 693 → 691）与 68336（GMV +318.66，订单 219 → 221）变化。
- previous 窗口（30 天窗口对应 2026-10-08..11-06）：GMV 104,782.87 → 104,870.07（+87.21，+0.08%），订单数与广告花费不变。
- 原因：新口径的「D 日」是 D-1 17:00Z 至 D 17:00Z，订单与净利在相邻两天之间搬 7 小时；全历史覆盖同一段绝对时间，所以总额与店铺分布不变，有界窗口只差首尾各 7 小时。
- 过渡期：`totals` / `top_spus` 仍由引擎现算（全店 UTC）。默认视图下汇总一致；有界窗口下 KPI 卡与趋势求和可能相差窗口边界那 7 小时的少量金额。PR2 补 `bi_spu_daily` 后统一到各店本地日界。
## 10. 按天四个 ROI 的分子分母分量（2026-12-08）

### 10.1 问题

指标表按**各店本地日界**落库（`timezone_source = "all-shops-shop-local"`），
而利润引擎的按天读在全店口径下用 **UTC 日界**。第 9 节的对账已经量化了同一笔
订单在两套日历下的差异（单日净利最大差 `2,038.68 → 1,460.96`）。

合入 PR #106 后，驾驶舱读侧在预聚合可用时用 `preagg.profit_by_day` 覆盖日净利，
不再调引擎日读；但按天四个 ROI 当时只能从引擎读，于是同一行的 `net_profit` 与
四个 ROI 用了两套日历，**每天 24 小时里错配 14 小时**。

### 10.2 做法

比值不能跨店相加，所以表里存**分子分母分量**，读侧跨店先求和再相除：

| 列 | 含义 | 参与的 ROI |
| --- | --- | --- |
| `roi_nc_prime_cny` | 净收入 − 严格全损成本 | `roi_real` / `roi_breakeven` 分子 |
| `roi_spend_cny` | 广告消耗（CNY） | `roi_real` / `ad_system_actual_roi` 分母 |
| `roi_cogs_kept_cny` | 保留货本（逐 SPU 天截断后求和） | `roi_breakeven` 分母项 |
| `roi_ad_gmv_cny` | 广告归因 GMV（CNY） | `ad_system_*` 分子 |
| `roi_ad_max_spend_cny` | 广告保本可用消耗（净收入 − 全部货本） | `ad_system_breakeven_roi` 分母 |

- 写入侧本来就调引擎日读，换成合并读取器 `read_daily_profit_and_roi_in_snapshot`
  后**净增事实查询为 0**（同一次取数、同一套公式）。
- 分子分母的定义与「无解条件」只有一个 owner：
  `tts_erp_v2/analytics/spu_profitability/_formula_v10.py` 的 `daily_roi_ratios()`，
  引擎按天聚合与驾驶舱读侧都调它。
- 分量为 0 时读侧仍产出 `null`，写入侧不塞 0 伪造有解。
- 两条路径都正确：预聚合可用时 `net_profit` 与四个 ROI 都来自指标表；回退时两者
  都来自同一次引擎日读。不会出现一个走预聚合、一个走引擎的混合。
- 单店视图（`shop_pk` 指定）日界本来就一致，行为不变。

### 10.3 口径版本升版的后果

`CALCULATION_VERSION` 从 `bi-preagg-v1` 升到 `bi-preagg-v2`：

- 读侧任一行版本不符即**整窗回退**引擎（`cockpit.py` 的 `_preagg_rows`）；
- 滚动作业只重算最近 30 天（`DEFAULT_WINDOW_DAYS = 30`），30 天以外的历史行会一直
  回退，直到人工回填 `python -m tts_erp_v2.analytics.bi_preagg --days 3660`；
- **生产实测（只读，`db=tts_erp`）：`analytics.bi_shop_daily` 存在但 0 行，
  `tts-erp-bi-preagg.timer` inactive / not-found。** 即当前 `data_source` 恒为
  `engine`，本次升版**没有存量行失效、不需要回填**。

### 10.4 验证

- `tests/analytics/test_bi_preagg_roi_components.py`（不连数据库）：引擎分量、
  读侧重算、跨店先求和再相除（并断言不等于各店比值的平均）、写入侧只调一次引擎
  日读、写入侧 SQL 与参数带上全部分量列。
- `tests/analytics/test_bi_preagg.py`：落库的分量 == 引擎当日值（逐字段）。
- `tests/analytics/test_cockpit_preagg_read.py`：逐字段对比补上四个 ROI 键；
  新增「`net_profit` 与四个 ROI 出自同一批指标行」与「全店跨店先求和再相除」。
