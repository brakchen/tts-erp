# SPU ROI 辅助读取继续批量化

基线：`d9e54f4f`（PR #41 合入后的 master）。本轮回应 3.28 s 仍慢的问题，
不把上一轮候选计时当作可接受的性能上限。复用现有 checkout，新分支
`codex/spu-roi-read-roundtrips`；外部 `plugins/ads-data-sync` 改动不在本任务。

## 已知瓶颈与决策

上一轮只有 12 条 SQL 进入两批 pipeline，目录、授权、汇率、成本和价格
仍存在多次顺序往返。147 个上架商品的标题约 34 KB、图片 URL 约 30 KB，
没有发现巨型图片字段足以解释数秒等待的证据。

新采样中 SELECT 1 正常往返约 40–47 ms，也出现约 284/535/2,032/4,014 ms
的长尾，PG 自身 EXPLAIN 执行约 0.05 ms。客户端 socket 的 TCP 确认模式和
simple/extended 查询协议对照均未显著改善正常的约 40 ms 往返；不据此更改
生产网络或驱动配置，也不将长尾直接定性为已证实丢包。链路等待是实测项，
具体传输根因仍未知；即使 SQL 很快，单次往返也可能拖长请求。

Decision: code-change。继续减少依赖已齐备的数据读取往返；不新增结果缓存，
不放宽授权，不迁移数据库，不把单个最快样本当作 SLA。ArchitectureReviewRequired：
是；查询与数据组装分离，但财务计算继续只有原来的 Decimal 出口。

## 最终读取顺序

1. 汇率通过一条 outer join 查询读取最新 snapshot 及全部 rates。按原有 id
   降序选最新，最新无 rate 时保留空 rates，不回退旧快照。所有 Fx 消费者
   继续通过原 `load_rate_map` 入口读取。
2. 第一批：目录、费率表能力、价格观察表能力、带 canonical 授权条件的
   店铺 region。目录 SQL 和 region 都使用 `authorized_shop_clause`；无授权
   region 时仍由原 `require_authorized_shop` 分类为 404。FX 缺失先返回 503；
   未知地区的日期查询仍失败，不猜地区。跨店/不存在 SPU 的 UTC 兼容不变。
3. 第二批：原六组事实，加费率、统一成本和原生价格统计。缺表不发对应 SQL；
   空选择跳过不需要的事实。费率、成本和价格的原 mapper / Decimal builder
   统一组装批量结果；独立读取入口也调用同一个组装逻辑。
4. 当前公式得到完整活动范围后，第三批读取全局去重计数和 metadata，最后
   原样计算 totals、排序、分页与序列化。

常规设计预算为 20 条 SELECT，其中 19 条分三个 pipeline 批次，另有一条
汇率查询。事务设置和鉴权中间件独立计量；预算需要用真实驱动观测复核。
授权仍在外层中间件及数据库授权关系生效，不以无授权的数据行推断授权。
没有跨请求缓存，也没有额外数据库连接。

## 验证范围

- 完整 API 与顺序 oracle、冻结销售/价格 SQL 的差分继续保留；基线价格读
  在测试批次边界执行冻结旧 SQL，不能因重构绕过旧 oracle。
- 新增三批读取的往返预算，以及 FX 最新 snapshot/rates 一次读取、最新
  snapshot 无 rates 时不回退旧值的验证。
- 保留授权/地区/FX 错误优先级、缺观察表能力、金额精度、价格覆盖率、空
  focused 集合、全范围汇总和超过 500 个 SPU 的分批范围回归。
- 只通过 GitHub Actions 的隔离临时库运行应用测试，不使用本地验证机或
  测试虚拟机，也不在生产库运行 pytest。

候选完整计算耗时与真实驱动计数单独记录；正式交付以新 PR 的 lint、frontend、
backend 为准。不得将基线绿灯或数据准备后的批次重放当作新实现验收。
