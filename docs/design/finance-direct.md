# TikTok 财务直查与并行核对

## 先区分三个入口

| 要回答的问题 | 数据来源 | 生效条件 |
| --- | --- | --- |
| 新数据是否还在采集 | [财务同步](../../tts_erp_v2/jobs/tiktok/finance.py)与[账单快照](../../tts_erp_v2/jobs/tiktok/finance_snapshots.py) | Worker 设置 `TTS_ERP_FINANCE_PARALLEL=1` 才并行写入新表。关闭仅停新表并行采集，旧路径仍运行。 |
| 财务中心能查到什么 | [财务中心查询](../../tts_erp_v2/analytics/finance/queries.py)直接读 `finance_next` | 页面不自动回退旧表。先检查平台授权、已采集范围、账单核实状态和查询截点。 |
| 经营报表按哪个版本算 | [共享读源](../../tts_erp_v2/analytics/finance/source.py) | `TTS_ERP_FINANCE_NEXT_READ=1` 选择新表，其他值使用旧读源。读开关和并行写开关相互独立。 |

迁移 0119 引入打款、账单、交易、金额项及字典五张表。0127 增加独立的店铺费率快照。当前上线观察、待核实账单与旧读写路径的复查条件见[财务观察清单](../ops/rollout-followups.md)。达到复查日不会自动停写。

## 采集与版本

每次完整抓取账单后按店铺和编号串行发布，最新摘要相同则跳过，交易减少则拒绝发布。金额独立于付款编号写入。失败以 FINANCE_SNAPSHOT_DEFERRED 记入 integration.sync_issues，需检查后重新抓取对应账单。并行模式会暂存单张账单的完整分页数据，启用前关注最大账单和 worker 内存。

后端使用 tts_erp_v2.analytics.finance.queries.query(session, report, Scope(shop_pks))。shop_pks 必须来自服务端授权范围，日期左闭右开。payouts 和 payout_check 按付款时间，statements、statement_check、transactions、components 按账单时间，orders 按 ERP 订单时间、付款时间、上游订单创建时间依次取值。as_of 限定已发布版本。订单净额只汇总 SETTLEMENT，按付款状态分列，赔付独立追踪。跨币种不得合计。

同一只读 REPEATABLE READ 事务调用 acceptance.audit(session, shop_pks) 按同截点比对。当前增量路径不负责历史覆盖。核对时要单列仍未核实的历史账单。
历史初始化使用 python -m scripts.oneoff_seed_finance_next，默认只读预览。仅在核对候选和授权维护窗口后使用 --apply。按旧订单和已关联打款判定店铺，无归属、冲突或原文缺失的记录跳过。仅复制当前原文引用，不重构过去修订。单事务导入期间暂停并行采集，完成后再次预览确认无剩余可导入项。

历史数据没有分页完成证据，初始化的账单标为 UNVERIFIED。账单头可核对，交易、订单及费用查询只使用完整重新拉取过的版本。完整采集成功后即使金额没有变化也会生成已核实版本。缺口按店核实，记录未核实数量及排除原因。新采集的账单和交易原文使用 finance_next/{shop_pk} 前缀，以免进入旧预测审计的时间序列。

## 财务中心

入口为经营分析里的财务中心（/v2/pages/finance）。0122_finance_page 在已有权限表登记 page:finance，只为 admin 预置。页面和 /v2/finance/ 下的 GET 还要求登录会话，单独使用 API key 不能读取。该权限覆盖所有仍有平台授权的 TikTok 店，不能用于只允许看部分店铺的账号。撤权时遵循现有会话权限生效机制。

- [接口](../api/external-api.md#财务中心)由服务端将金额投影为人民币，保留原始币种与业务键。底层对账按同店同币进行。不能把打款等同于某日净利润。
- 打开页面先读 bootstrap。后续请求复用 as_of，刷新才换截点。没有可用店或未观察到新表数据时，检查平台授权和并行采集进度。页面不会切换老表或启动回填。
- 首屏按越南最近七个完整自然日。自定义区间最多 93 天。“全部”使用 all_time=true，不传 start 和 end，汇总所有已采集记录，趋势仅显示有记录的日期。打款卡按付款时间及付款币，打款核对按结算币，账单、流水和费用按出账时间，订单按下单时间。明细和查单可跨期。
- 打款差额按同一店铺下关联账单合计减打款结算币金额计算。概览展示有符号合计及绝对差额。不与同期账单总额相减。未核验明细不进入流水、订单、费用。费用仅非零按非零交易笔数判断，不能用费用总和代替。
- 订单只合并同店同币订单交易，详情可另外查看调整流水。页面无法证明银行到账、利润或全量采集。数据导出、历史修订比较和逐用户店铺授权不在本次范围。

验收时使用隔离库 tests/jobs_tiktok/test_finance_job.py 中 test_finance_center_read_models 核对跨期差额、分页与 93 天窗口。tests/api/test_finance_bootstrap.py 覆盖参数及空库，tests/api/test_frontend_pages.py 覆盖会话角色。前端组件和构建契约由[隔离入口](../guides/commands-reference.md)验证。路由字段见[端点清单](../api/_generated/endpoints.md)。

## 经营报表切换

API、Worker、BI 预聚合定时器共用 TTS_ERP_FINANCE_NEXT_READ=1，在进程启动时生效。先开启 TTS_ERP_FINANCE_PARALLEL=1，核对订单覆盖，再切读并重算费率和经营汇总。关闭读开关并重启可切回旧查询。保留旧数据和历史预测记录。

SPU ROI、重点关注及驾驶舱的已结算口径只用同店最新核实版本中的 VND 订单 PAID 部分。预测账本按发布时间截点读取并保留 PROCESSING 状态。新凭证 ID 使用 2^60 偏移以隔离历史证据。新旧费率、BI 预聚合、经营日历史版本分开，失效时回源。历史账单没有发布前的可见性，不能将事后核实结果倒灌到历史预测。
