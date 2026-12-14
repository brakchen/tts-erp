# TikTok 财务直查与并行核对

0119 增加 finance_next 下的打款、账单、交易、金额项、字典五表。只追加版本，无视图。发布迁移后旧读写继续运行。默认不启动并行写入。按项目发布流程更新同步 worker 后，通过 TTS_ERP_FINANCE_PARALLEL=1 启用增量双写，取消环境变量并重启 worker 即可退出，不回退迁移。

每次完整抓取账单后按店铺和编号串行发布，最新摘要相同则跳过，交易减少则拒绝发布。金额独立于付款编号写入。失败以 FINANCE_SNAPSHOT_DEFERRED 记入 integration.sync_issues，需检查后重新抓取对应账单。并行模式会暂存单张账单的完整分页数据，启用前关注最大账单和 worker 内存。

后端使用 tts_erp_v2.analytics.finance.queries.query(session, report, Scope(shop_pks))。shop_pks 必须来自服务端授权范围，日期左闭右开。payouts 和 payout_check 按付款时间，statements、statement_check、transactions、components 按账单时间，orders 按订单时间。as_of 限定已发布版本。订单净额只汇总 SETTLEMENT，按付款状态分列，赔付独立追踪。跨币种不得合计。

同一只读 REPEATABLE READ 事务调用 acceptance.audit(session, shop_pks) 按同截点比对。当前增量路径不负责历史覆盖。未完成历史核对前不切换 BI、ROI、费率及预测审计。
历史初始化使用 python -m scripts.oneoff_seed_finance_next，默认只读预览。仅在核对候选和授权维护窗口后使用 --apply。按旧订单和已关联打款判定店铺，无归属、冲突或原文缺失的记录跳过。仅复制当前原文引用，不重构过去修订。单事务导入期间暂停并行采集，完成后再次预览确认无剩余可导入项。
