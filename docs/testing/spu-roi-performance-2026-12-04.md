# SPU ROI 重复请求、价格统计修复与并发评估

日期：2026-12-04。基线：`58af71042988fec6f253f07e7f5aff92a42a36ec`。
任务分支：`codex/spu-roi-query-performance`，从当前 `origin/master` 建立；
开工时已有的 `plugins/ads-data-sync` 子模块改动不属于本任务。

## 1. 消除重复请求

标准页的 Selection 初始化曾调用 focused 清单回调，父页因此增加 revision，
取消已发出的 overview 后再发相同请求。取消浏览器 fetch 不保证已进入同步
handler 的计算停止；生产日志可见两次完整计算。

修复在 Selection 清单生命周期入口区分标准模式：标准页不发布 focused
清单回调；重点页仍在读取、成功保存与需要重新核对事实时通知父页。
冷却、失败不重放写请求、店铺切换及日期防抖保持原契约。

组件回归覆盖自动日期、URL 显式日期首次加载各一次 overview，且唯一请求
未被取消；标准模式冷却到期仍恢复选择，且不发布 focused 通知。
现有重点页保存测试增加断言，验证初始一次读取、一次保存后
恰好一次刷新，并继续验证刷新后的服务端净利润显示。

## 2. 修复价格 canonical 重复扫描

原计划低估 selected_lines（估计 1、实际 410），canonical CTE 内联后，
包含 5,038 个观察版本的 Sort/WindowAgg 子树循环扫描 410 次。
canonical_price_observations 显式 MATERIALIZED，排名只计算一次；
原有版本时间/采集时间/hash 排序、先 canonical 后判断缺价、coverage、
价格分桶、numeric/Decimal 和全范围汇总保持不变。

先前生产只读对照的 SQL 执行时间：

| 版本 | 三轮 PG 执行（ms） |
| --- | --- |
| 原版 | 525.014 / 466.421 / 444.151 |
| canonical 物化 | 32.044 / 31.551 / 30.960 |

两版 483 行完整 SQL 结果一致。交替顺序复核仍为原版约 444–449 ms、
物化约 35–39 ms。这是价格 SQL 局部收益，不是整页降低同样比例。

新增隔离库 EXPLAIN 回归，在事务内关闭 hash/merge join 和可选 Material
计划节点，强制暴露 nested-loop 重扫描风险，断言 WindowAgg 实际只执行
一次；不设置容易抖动的毫秒门槛。原有价格三种选择范围与冻结旧 SQL
差分、完整 API 对照继续验证业务一致性。

上游依据：[PostgreSQL 18 CTE 物化](https://www.postgresql.org/docs/18/queries-with.html#QUERIES-WITH-CTE-MATERIALIZATION)。
使用数据库内置功能，无新增依赖、索引或迁移。

## 3. 能否并发取数后内存计算

**可以，但需要分阶段取数。当前业务公式本来就在 Python 内存用 Decimal
计算；应优化聚合事实的读取，不把全部订单、退款和观察历史搬进内存。**

### 3.1 查询依赖

| 阶段 | 输入与输出 | 可批量/并发范围 |
| --- | --- | --- |
| 基础解析 | 授权、店铺时区、FX、费率、selection → selected_pks/seller IDs/时间边界 | 保留校验、错误优先级和单一快照；有前后依赖的读取不能同时发送 |
| 事实读取 | 已解析的选择与时间边界 → 广告、投放状态、销售、状态、退款、projection、成本、原生价格分桶、metadata | 参数齐备后大部分独立，可分组批量发送；价格 Decimal 换算等待原生结果与同一 FX/成本 basis |
| 当前计算 | 上述事实 → 每 SPU 当前值、活动范围、scope_plain | 继续使用既有公式；不按分页裁剪 totals |
| 大盘计数 | counting_pks（scope 店铺内全部状态的 SPU）→ 全局 distinct order/refund counts | 2026-12-08 用户拍板：不再按活动范围裁剪；非 active 的 SPU 同样有真实订单与广告花费 |
| 最终计算 | 当前值、预测样本、去重计数 → totals、排序、分页、payload | 内存计算；仍使用统一 Decimal、calculated_at 和独立成熟样本窗口 |

projection scope counts 与 order/refund scope counts 现在都只依赖 counting_pks，
与查询窗口的行集合无关，可以在事实批次一次读取；totals 的金额字段与计数同口径，
也按 counting_pks 加总（行范围、row_count 不变）。

### 3.2 同一快照的只读对照

从生产应用机连接云 PG，所有诊断连接强制只读、15 秒语句超时、1 秒锁超时。
单独诊断进程只在内存将价格 SQL 替换成物化候选，未改运行服务或生产源码。
先调用已部署计算入口捕获 23 条 SELECT 及其已解析参数；之后固定这些参数，
在同一 REPEATABLE READ 快照重放。多连接组使用 pg_export_snapshot / SET
TRANSACTION SNAPSHOT，导出事务保持存活，每个线程独占一个连接。

| 取数方式 | 两轮耗时（ms） | 连接占用 |
| --- | --- | --- |
| 单连接逐条读取 | 5,134.22 / 4,506.72 | 1 |
| 单连接 psycopg pipeline | 722.80 / 1,078.82 | 1 |
| 两连接真正并发，组内逐条读取 | 2,707.78 / 2,758.19 | 2 个读取连接 + 1 个快照导出连接 |
| 两连接并发，组内 pipeline | 972.58 / 1,237.99 | 2 个读取连接 + 1 个快照导出连接 |

每轮 23 条查询、2,043 行结果，排序归一后的完整结果摘要全部一致。
执行顺序为串行、pipeline、两连接、两连接 pipeline，再反向重复，避免
只用冷/热缓存顺序解释差异。工作连接先预热；计时包含快照导入、取数和
结果读取，不含建连、初始选择解析和最终领域计算。这不是改造后的 HTTP
端到端基准，也不是将全部 23 条有依赖查询直接放进生产同一个批次的证明。

### 3.3 推荐实现边界

优先采用**单连接分阶段 pipeline + 既有内存公式**。它改善本次主要的
串行通信等待，复用当前只读快照，不新增请求内多个数据库事务。
pipeline 仅批量发送，PG 仍顺序执行 SQL，不应描述为数据库真正并发。

不能在线程之间共享 SQLAlchemy Session，也不能用 asyncio.gather 包裹
现有同步 execute 来获得同连接并发。若以后有单条 CPU/IO 很重的查询，
再评估多个独立 Session 导入同一快照的有界并发；要同时验证连接池容量、
每请求内存、异常取消、导出事务存活和整组失败回滚。当前样本里多连接
pipeline 没有胜过单连接 pipeline，不支持先增加线程和连接数量。

现有 psycopg>=3.3 已提供 pipeline，无需新依赖。但 SQLAlchemy 的普通
Session.execute 会立即读取结果元信息，不能仅在现有代码外包一层
pipeline 上下文；需要一个 PostgreSQL 取数模块集中处理绑定参数、批次
结果映射与错误传播，再由领域层做既有计算。本次仅评估此项，未引入
新的生产并发/批量读取路径。

官方依据：

- [psycopg 同连接查询串行化](https://www.psycopg.org/psycopg3/docs/advanced/async.html)
- [psycopg pipeline](https://www.psycopg.org/psycopg3/docs/advanced/pipeline.html)
- [SQLAlchemy Session 并发边界](https://docs.sqlalchemy.org/en/20/orm/session_basics.html#is-the-session-thread-safe-is-asyncsession-safe-to-share-in-concurrent-tasks)
- [PostgreSQL 快照同步](https://www.postgresql.org/docs/18/functions-admin.html#FUNCTIONS-SNAPSHOT-SYNCHRONIZATION)

## 验证状态

前端页面组件模块最终 35 项通过；TypeScript 检查通过，修改的 Python 文件
通过 Ruff。正式交付结论以本任务 PR 的
lint、frontend、backend 三项 CI 为准；本记录不将本地组件检查冒充完整
门禁或已部署生产。没有在生产库运行 pytest。
