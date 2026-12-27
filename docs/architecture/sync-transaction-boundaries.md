# 同步任务的事务边界

适用于 `sync_worker.registry.JOBS` 的全部任务。任务入口接收**没有活动事务**的
SQLAlchemy Session；`sync_worker.execution` 使用 `with session_factory() as session` 关闭会话，
任务使用 `with session.begin()` 提交或回滚每个明确的数据单元。不要在调度器、
底层凭据函数或异常处理里额外调用 `session.commit()`。

## 执行与失败

1. 开始记录使用独立短事务，执行中即可观察到 `running`。
2. 配置、账号、游标与凭据在短读事务内转换为值快照；跨事务不得依赖会触发
   lazy load / expired refresh 的 ORM 实体。
3. HTTP、MinIO、限流等待和重试在事务外执行。
4. 完整订单及其行、商品及其 SKU、包裹及其明细/赠品分别原子落库。
   财务账单先在事务外拉齐并校验所有明细页，通过后才写账单头和快照。每笔交易与其组件原子落库。
5. 运行结果独立提交。异常单元由 SQLAlchemy 回滚，已完整提交的单元保留。
   任务/提交异常向上传播，单次运行 CLI 返回非零；不能记录 `ok` 后吞掉提交失败。

`jobs.runner.run_job` 只管理审计生命周期，不包裹业务事务。
`sync_worker.job_runner.run_with_sync_job` 复用这一 owner，将 `JobResult` 写入审计。
`scheduler` 只负责调度；`controls` 和 `shops` 使用短事务读取开关及授权店铺；
`child_process` 只在子进程异常退出后，用独立短事务补偿仍为 running 的审计行。
这些职责不能提交任务尚未完成的业务写入。
测试布置产生的活动事务必须在进入任务前结束；测试 fixture 的外层隔离事务不变。

## 游标与重试

全部读取结果成功完成持久化之后才更新游标。任何必需实体或子实体失败都冻结
该任务/子任务的游标，避免“旧数据失败、新数据成功”把失败数据永远推到查询范围外。
商品图片失败同样保留旧产品游标，以便下次补齐。遇到持续解析问题应修复数据契约，
不能靠推进游标隐藏问题。

财务明细未通过[金额和笔数校验](../api/external-api.md#财务中心)时记录 `INVALID_TRANSACTION_PAGE`，不发布该账单的新版本。
新出账同步抛出 `InvalidTransactionPage`，出账游标不推进。旧账单复查保留原状态，计入 `rows_failed` 并继续复查下一张，
不回退已提交的出账游标。上游请求失败仍向上传播。
重取同一账单时，即使金额对平，也不得丢失已存交易 ID。发现缺失则记录失败并保留旧版，防止新旧流水重复入账。

完成单元先提交、最终游标随后提交：若进程在两者之间退出，下次会重放旧窗口。
订单、商品、包裹和财务写入复用既有自然键 upsert；游标不会领先于事实。
审计记录不承担游标职责。

## 其他任务

- 妙手账号初始化独立提交，公共账号行锁不跨分页与重试。
- 妙手采购单关联（`miaoshou.purchase_order_links`）：列表请求与分页在事务外执行；每条采购单的脱敏
  raw 留证与关联行（含 ERP 映射与 `miaoshou.sync_issues`）在短事务内幂等写入，旧 `captured_at`
  不覆盖较新状态。全部页成功后才推进 `purchase_order_links` 游标与 `purchase_order_links_full`
  标记；任一分页/解析失败时游标与标记保持原值，已完整提交的订单单元保留。全量核对仅在完整分页
  成功后，对本次实际返回采购单中已移除的关联做软失效（`active=false`、`removed_at`），
  不处理未返回的采购单；明确的非 `normal` 最新证据也可软失效。同步和核对共用 pair 锁并按
  抓取观测时间及关系最晚观测/失效时间防止旧快照覆盖新状态。历史回填
  （`backfill_purchase_order_links`）按批提交并持久化断点，不新增 raw、不因缺 pair 软失效；
  冷库对象下载与摘要校验在事务外，冷库连接故障不推进断点。
- 图片下载、对象上传在事务外；写回前校验源 URL，避免旧图覆盖新产品来源。
- 采购价桥接与订单行关联按主键分批。旧成本快照/粗毛利日报任务已退役，不再重算。
- 费率先读取聚合值，按店铺写入。
- `analytics.profit_forecast` 将日末预测与结算核对分为独立业务事务。任一阶段失败均保留另一阶段的成功写入，
  任务最终标记为 `failed`。`extra.failed_stages` 指明 `forecast` 或 `settlement`。
  审计与日志只记录阶段名称、日期、批次和汇总计数，避免在原始异常中泄露订单信息与参数。
  `rows_total` 为成功读取的预测订单数加新增结算观测数，`rows_inserted` 仅计实际新增的明细和观测。
- 盈利变化物化保留必需的只读 repeatable-read 计算快照，并按 anchor 原子替换，
  避免读到半份派生快照；它没有跨网络的写事务。不得随意把单份替换拆成裸 DELETE
  和独立 INSERT。
- monitor health 在短事务中领取带过期时间的通知 lease，释放心跳行锁后发飞书；
  回写按 owner 和故障/恢复发生时间确认，不覆盖发送期间的新心跳。远端已接受而进程
  尚未持久化确认时崩溃，仍可能重发，因为飞书 bot 无远端幂等键。

## 凭据

`refresh_if_needed` 的 refresher 接收不可变 `CredentialsView`，HTTP 使用的 refresh
token、Service ID 与写回 CAS 来自同一快照，不能另行读取一份 token。App 配置按
同一快照的店铺、Service ID 和 App revision 解析。HTTP 期间不持有凭据行锁；写回
短事务重新校验密文，发现新授权则保留新授权。凭据持久化异常不能当成上游 advisory
错误吞掉。活动业务事务调用刷新会被 `Session.begin()` 拒绝，不能连带提交业务。

SQLAlchemy 是唯一事务实现，使用项目已有的 `sqlalchemy>=2.0`（MIT）：
[Transactions and Connection Management](https://docs.sqlalchemy.org/en/20/orm/session_transaction.html)。

验证仅经 `bash scripts/test_isolated.sh ...`；最终基线检查为
`bash scripts/test_baseline.sh`。生产部署和 sync-worker 重启仍由人工操作。
