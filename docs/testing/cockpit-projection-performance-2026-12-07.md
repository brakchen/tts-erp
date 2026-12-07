# 经营驾驶舱投影查询物化修复

日期：2026-12-07。基线：`0a0c186aa64741d94e80bf7973c6cd8d3fad025c`（`origin/master`）。
任务分支：`fix/cockpit-projection-cte-materialized`，从当前 `origin/master` 建立；
开工时已有的 `plugins/ads-data-sync`、`uiautomator2/tk-auto-post-video` 子模块改动
不属于本任务，未纳入提交。

## 1. 现象与基线

生产只读测量（10 轮，`default_transaction_read_only=on`、语句超时 60 秒、
锁超时 1 秒；SQL 改写只发生在诊断进程内存里，未改运行服务）：

| 场景 | 端到端 | 语句数 |
| --- | ---: | ---: |
| 全店铺 30 天 | 24.1–24.8 s | 39 |
| 全店铺 90 天 | 26.3 s | 39 |
| 全店铺 全历史（160 天，页面默认） | 27.9 s | 39 |
| 单店铺 30 天 | 0.72–0.83 s | 22 |

逐层排除：网络往返约 52 ms、取数 29,017 行 126 ms、Python `calculate()`
19,785 次共 1.2 s。**数据库服务端执行 20.6 s，其中单条查询 16.5 s。**

定位方法：引擎用 psycopg pipeline 批量发送，SQLAlchemy 事件只能看到 18 条语句；
拦截 `psycopg.Cursor.execute` 后才看到全部 39 条，再逐条
`EXPLAIN (ANALYZE, BUFFERS)` 找到慢的那条。

## 2. 根因

预计利润投影 SQL 的 CTE 链
`order_facts → exposed_orders → completed_orders → classified_orders → line_facts`
每层只被引用一次，PostgreSQL 会内联它们，于是 `order_facts` 里的 4 个相关
EXISTS（`is_delivery_terminal` / `is_terminal_full_loss` / `is_overseas_arrived` /
`is_return_refund`）在每个引用点被重新展开。实测执行计划出现 **184 个 SubPlan
节点、62 次 `fulfillment.shipments` 全表扫**。

数据量本身很小（`sales_orders` 5,880、`ad_daily` 158,974、SPU 779、店铺 7），
所以索引、连接池与数据库配置都不是瓶颈。

## 3. 修复

给 4 个中间 CTE 加 `MATERIALIZED`。同一连接、同一参数、只读实测：

| 变体 | 执行时间 | SubPlan 节点 | shipments 全表扫 |
| --- | ---: | ---: | ---: |
| 原版 | 16,485 ms | 184 | 62 |
| 只物化 `order_facts` | 278 ms | 5 | 3 |
| **4 个中间 CTE 全物化** | **199 ms** | 5 | 3 |
| 5 个（含 `line_facts`） | 216 ms | 5 | 3 |

端到端（三条投影 SQL 全部物化）：

| 场景 | 修复前 | 修复后 |
| --- | ---: | ---: |
| 全店 30 天 | 24.8 s | 3.1 s |
| 全店 90 天 | 26.3 s | 4.5 s |
| 全店 全历史 160 天 | 27.9 s | 4.9 s |
| 单店 30 天 | 0.83 s | 0.72 s |

正确性：修复前后 payload（`range` / `totals` / `previous` / `series` / `shops` /
`top_spus`）逐字段完全一致。

改动位置（`tts_erp_v2/analytics/spu_profitability/_implementation.py`）：

- `_SQL_ROI_PROJECTION_BODY`：`_SQL_ROI_PROJECTION` 与 `_SQL_ROI_PROJECTION_DAILY`
  共用，改一处覆盖两条；
- `_SQL_ROI_PROJECTION_SCOPE_COUNTS`：**独立抄写**的一份投影 SQL，不是复用
  `BODY`，漏改会让 scope 批次继续走内联计划。

纯计划提示：不改口径、不改参数、不加索引、不加依赖、不加迁移。

上游依据：[PostgreSQL 18 CTE 物化](https://www.postgresql.org/docs/18/queries-with.html#QUERIES-WITH-CTE-MATERIALIZATION)。
同类先例见 `docs/testing/spu-roi-performance-2026-12-04.md` 第 2 节
（canonical CTE 显式物化后 444 ms → 31 ms）。

## 4. 回归保护

新增 `tests/analytics/test_spu_profitability_projection_sql.py`：只读三条投影 SQL
文本，断言 4 个中间 CTE 保持 `MATERIALIZED`、`line_facts` 与
`completed_case_orders` 保持内联。不连数据库，不设毫秒门槛。

## 5. 交付记录

PR #95，merge commit `d045d36f3840adda4b80017d41362dd0e8ffdf79`。
CI 的 `lint`、`frontend`、`backend (0)(1)(2)`、`backend_plan`、`bridge` 全部通过；
`deploy.yml` 在 master CI 绿灯后自动发布成功（无审批门）。

部署后生产只读验证（`default_transaction_read_only=on`、语句超时 60 秒、
锁超时 1 秒，未做任何写入、未重启服务）：

| 检查项 | 结果 |
| --- | --- |
| 三条投影 SQL 的 4 个中间 CTE 均为 `MATERIALIZED` | 是 |
| `line_facts` / `completed_case_orders` 保持内联 | 是 |

部署后端到端耗时（生产实际代码，无内存改写）：

| 场景 | 修复前 | 诊断进程内存改写 | 部署后实测 |
| --- | ---: | ---: | ---: |
| 全店 30 天 | 24.8 s | 3.1 s | 3.8 s |
| 全店 90 天 | 26.3 s | 4.5 s | 4.6 s |
| 全店 全历史 160 天 | 27.9 s | 4.9 s | 6.1 s |
| 单店 30 天 | 0.83 s | 0.72 s | 0.77 s |

部署后数值略高于诊断进程：诊断是单条预热连接，生产是运行中的服务，存在并发与
缓存状态差异。结论不变——全店仍需 3.8–6.1 秒，500ms 目标要靠阶段二（日级指标层）
达成；单店 30 天已在 1 秒以内。

正式交付结论以 CI 三项 job 与生产只读验证为准；没有在生产库运行 pytest。
