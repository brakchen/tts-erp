# SPU ROI 单连接 pipeline 接入

基于 `fef87a6e`，继续现有 PR #41；开工时 `plugins/ads-data-sync` 的外部改动
不属于本任务。用户已选择单连接 pipeline；原 23 条读取的重放评估见
[前次性能记录](spu-roi-performance-2026-12-04.md)。

## 设计与边界

Change Necessity：code-change。跨机 PG 的串行往返需要在读取端消除；增加
连接或重复实现财务聚合不解决当前 owner 的通信等待。ArchitectureReviewRequired：
是，涉及 SQLAlchemy 与 psycopg 的读取边界；采用已批准的单连接方案。

新增 `_query_reader.read_batch` 仅负责静态 TextClause 的批量读取：沿用当前
Session 的 driver_connection，用当前 dialect 编译、校验绑定参数；所有
cursor.execute 排入 pipeline 后同步一次，再转为 dict 结果供既有公式使用。
只读 REPEATABLE READ、连接池、事务结束和回滚仍由现有 Session/snapshot
owner 管理。异常不返回部分结果，关闭所有游标；失效连接通过 SQLAlchemy
invalidate 丢弃，不加运行时重试或顺序执行 fallback。

采用已有 psycopg>=3.3（LGPL-3.0），无新依赖：
[pipeline 官方文档](https://www.psycopg.org/psycopg3/docs/advanced/pipeline.html)、
[SQLAlchemy driver connection](https://docs.sqlalchemy.org/en/20/core/connections.html#working-with-driver-sql-and-raw-dbapi-connections)。

## 实际批次

1. 授权、汇率、费率、时区和目录继续按现有依赖与错误优先级解析。
2. 首批：广告、广告当前态、销售、订单状态、退款、成熟样本/风险池 projection
   六条事实查询；选中集合为空时不发送该批。
3. 统一成本和价格统计继续使用原 owner 读取与 Decimal 统计。当前 SPU 行仍
   使用原公式计算，得到完整 scope_plain，不按搜索或分页裁剪业务汇总。
4. 第二批：全局订单计数、全局退款计数、projection 全局计数和三条 metadata。
   订单/退款使用实际活动范围；projection 使用完整选择范围；空范围继续跳过
   对应事实 SQL，metadata 仍返回原契约。
5. 复用原 totals、排序、分页和序列化。没有修改公式、明细查询、数据结构或
   持久化，也不把原始订单历史搬到 Python 聚合。

常规非空查询的 12 条事实/metadata SQL 合为两批；另外的辅助读取仍按依赖
顺序执行。这不是把 23 条相互依赖的读取一次性排队，前次 0.72–1.08 秒
固定参数重放时间不能当成此次 HTTP 端到端结果。

## 验证

- 真实 psycopg cursor 观察：所有 execute 先于 fetch，使用同一 backend PID、
  同一快照、只读 REPEATABLE READ，游标关闭、pipeline 退出；金额、时区、
  数组、NULL、重复参数和字面 `%` 保持原生绑定。
- 批内除零时整批报错，事务仍待原 owner 回滚；回滚后可重用 Session。
  驱动连接断开后作废连接，回滚后能获得可用连接；空批次不启动事务。
- 用仅存在测试中的顺序读取 oracle 比较完整 API JSON，覆盖排序/分页、
  搜索无命中、含无活动商品/价格排序、30/90 天预测窗口和空 focused 范围。
- 原事实查询次数、公式调用次数、冻结旧 SQL 与完整响应差分仍保留。
  测试记录器同时观察 SQLAlchemy 辅助读取与新的 driver 批次边界。
  既有 Worker 的 501 个 SPU 分批回归也在新读取边界记录查询，保留每批
  内部主键范围、每批上限 100、只读快照及所有事实族的原断言。

正式门禁是本 PR 的 lint、frontend、backend；后端仅通过隔离测试入口
运行，不在生产库运行 pytest。只读候选进程的耗时对照单独记录，不能冒充
已部署接口表现。

## 真实只读候选耗时

在生产应用机独立进程加载候选，不替换服务文件。顺序版和 pipeline 版
均物化价格 canonical，在同一只读快照、同一 calculated_at 下，测量完整
领域计算与 payload 转换；不含首次建连和 HTTP 中间件。条件为 shop_pk=68337、
2026-11-02 至 2026-12-01、仅上架、每页 100；两版均返回 100 行、total=147。

| 执行顺序 | 方式 | 耗时（ms） | CPU（ms） |
| --- | --- | ---: | ---: |
| 1 | 顺序，首轮 | 6,336.92 | 414.35 |
| 2 | pipeline | 3,280.30 | 233.05 |
| 3 | pipeline | 3,034.25 | 212.41 |
| 4 | 顺序 | 4,716.88 | 201.37 |
| 5 | 顺序 | 4,658.15 | 227.43 |
| 6 | pipeline | 4,468.96 | 206.28 |

每轮完整响应均一致。驱动层实际观察到两版各 23 条 SELECT，候选其中 12 条
处于 pipeline 模式，原版为 0。顺序热请求均值约 4.69 s，候选中位约 3.28 s；
不同轮次有网络抖动，不能将单个最快值当作稳定 SLA 或线上 HTTP 实测。
最后确认候选连接残留 0、锁等待 0，生产机本次候选临时源码已清理。
