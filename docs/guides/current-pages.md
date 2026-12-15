# 运营页面与数据来源

下表按服务端[导航注册表](../../tts_erp_v2/accounts/pages.py)分组。路径均相对 `/v2/pages/`。访问生产环境时在 `/v2` 前加 `/tts`。页面可见性、[数据接口权限](../../tts_erp_v2/accounts/route_pages.py)和角色分别检查。

| 导航 | 路径后缀 | 用途 |
| --- | --- | --- |
| 控制台 | `dashboard` | 从授权入口进入业务页面，查看全局同步进度。手机端默认收起进度。 |
| 经营驾驶舱 | `bi-cockpit` | 比较店铺、每日经营趋势、未结清利润和结算复盘。 |
| 财务中心 | `finance` | 按订单、交易、费用组件、账单和打款查证。 |
| 重点关注 SPU | `focused-spus` | 按店维护关注集合。关注范围限制明细，预计净利润按整店汇总。 |
| SPU ROI | `spu-roi` | 查看商品经营结果、预测与订单证据。 |
| 广告日明细 | `ad-daily` | 核对广告账户、计划、商品与采集日期。 |
| 售后管理 | `after-sales` | 默认异常监控，`#cohort` 打开签收批次。 |
| 采购工作台 | `manual-costs` | 查缺失成本、维护和导入采购价。 |
| 店铺注册 | `shops` | 管理店铺及数据来源。 |
| 运行配置 | `runtime-configs` | 管理配置、枚举映射和拦截配置。 |
| 定时任务 | `sync-jobs` | 查执行状态，按权限启停周期、触发任务和处理批次。 |
| 用户管理 | `users` | 管理用户、角色及页面授权。 |
| 拦截监控 | `intercept-stats` | 查看统计和请求记录。合并入口保留分区授权。 |
| 1688 退款核对 | `alibaba-refunds` | 核对采购账号的退款、明细和日志。 |
| 每日发布 | `daily-video` | 查看发布任务与历史内容。 |
| 设备绑定 | `daily-video-devices` | 管理执行设备与发布资格。 |
| 资产管理 | `media-assets` | 管理媒体与素材包。 |
| 数字人 | `digital-humans` | 管理数字人素材。 |
| 换装视频 | `runninghub` | 查看工作流批次与生成结果。 |

## 数字对不上时

1. **先对齐时间与范围。** 驾驶舱和两张 SPU 页使用越南自然日。今天的广告累计值会更新，多次抓取不能相加。用 `GET /v2/sync/freshness-overview` 检查数据新鲜度，再查[广告采集轮次](../ops/analytics-sync.md)和[盈利口径](../business/spu-profitability.md)。
2. **分开看当前净利润、预测和实收。** V15 优先选今日盘中批次，缺失时取昨日正式批次，再按契约使用昨日最后一次盘中快照。财务中心按[财务读模型](../../tts_erp_v2/analytics/finance/)展示人民币金额，查账时保留原币种和业务标识，勿将预测当成打款。
3. **分清三种退款。** 店铺退货退款查[售后事件和水位](../ops/after-sales-v2.md)，账单实际扣款查财务交易与费用组件，采购退款查 `plugin.alibaba_refunds`。旧采购助手退款台账已退役。供应商接口 `/v2/buy-assistant/suppliers` 仍在用，没有独立菜单。
4. **检查执行证据。** 周期开关只控制未来定时提交。取消只适用于排队中批次。执行中断后按[核查与恢复流程](../ops/tts-erp.md#中断批次核查与恢复)分别确认停机、业务结果与补跑资格。

每日发布的设备准入和任务领取见[发布架构](../video-publish/daily/architecture.md)。换装生成由 [RunningHub Worker](../api/runninghub.md) 处理。旧手工发布 Worker 已停用。
