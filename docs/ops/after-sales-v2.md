# 售后管理 V2 上线与核查

入口为 /v2/pages/after-sales。所有时间以越南当地自然日为准。默认进入异常监控，#cohort 直达签收批次。浏览和跟进均要求售后页权限，跟进还要求 readwrite。操作仅改变 ERP 内部记录。

## 发布顺序

1. 让部署流水线执行 0121_after_sales_events。新增 after_sales.monitor_events、monitor_changes、monitor_evidence、monitor_ticks、monitor_outbox。新键 after_sales.reason_alert.v2 仅有关闭的草稿，已有配置不变。保持 API、前端和 Worker 在同一个提交。
2. 先保持原发送方。逐店在 `integration.sync_cursors` 核对 `tiktok.orders.success`、`tiktok.logistics.success`、`tiktok.after_sales.success`，scope 为外部店铺 ID。物流按冻结目标清单完成整轮后发布该轮起始水位，详见[物流覆盖排查](#物流覆盖与签收批次排查)。任务执行过不代表已完成覆盖，禁止手工补时间。
3. 选择单店核对签收和申请，再切换全店，先看[参与范围](../api/external-api.md#售后签收统计覆盖范围)，再看参与店共同水位。部分覆盖只统计新鲜店，历史模式只供查看，无可用水位的列表返回 503。按水位对应窗口和当前有效状态回算，历史状态快照只在事件证据中保留。异常店暂停风险升级和关闭建议。
4. 监控规则页的频次试算为只读。配置管理员在运行配置中编辑上述 v2 键。enabled 默认 false，previewOnly 默认 true，freqSpu 默认 3，freqShop 默认 5，dailyLimit 取 1 或 2，owner 为负责组，reasons 是允许建档和提醒的组。size 表示签收尺码并集，wrong 和 fit 是两种申请原因，description 同时覆盖申请及签收。中文标签仍使用 after_sales.reason_labels.v1。
5. 明确切换时才发布 enabled=true 且 previewOnly=false。沿用 after_sales.reason_alert 和现有飞书渠道，V2 整体接管发送，未选组不会退回 V1。首次或新版本首次评估只建档。只试算或关闭 V2 时 V1 仍按其原有配置运行。回退时先关闭 V2，保留事件和台账。不要直接降级删表。
6. 在任务记录查看 configVersion、sent、failed。失败时检查渠道配置及 pending 记录，禁止输出密钥。发送前提交唯一 token，失败后同一信号继续命中时重用 token。预占 15 分钟后允许恢复。网络超时后第三方是否实际送达取决于渠道回执。

## 读接口

路径均相对 /v2/after-sales。外部编号只作字符串。列表使用 limit 和 offset，默认 50，最大 200。筛选或窗口改变后 offset 归零。完整路由参数见 [生成契约](../api/_generated/endpoints.md)。

| 接口 | 核对方法 |
|---|---|
| GET shops | 默认返回有授权的店铺主键与展示名。includeCohortStatus=true 返回 shops 和 readyShopPks。后者仅列出同步状态为 READY 的授权店铺。签收批次缺少水位时可点选单店，清除原签收截止日和 SPU，以该店最新成熟窗口查询。汇总范围以页面显示的参与店铺为准 |
| GET cases | 用 shopPk、spuPk、spuIdSearch、externalCaseId、reasonGroup、reasonSearch、caseType、createdFrom、createdTo 交叉核对。日期上界含最后一微秒 |
| GET monitor/overview | summary 跟随筛选。matrix 在同日期按全授权店铺对照，uniqueOrders 独立去重 |
| GET monitor/groups | from、to 含首尾，默认最近 30 日，最多 90 日。scope 为 spu 或 shop。view 为 recent、history、all、followed。reviews 为另列的最新成熟 7 日复核。settings 返回试算阈值和发送方 |
| GET monitor/groups/{groupKey}/evidence | 重传分组参数和 revision，返回有效订单、申请、贡献商品和操作记录。groupKey 不能代替权限 |
| GET cohorts | signedTo 缺省为共同完整日减 14 天。days 为 7、14、28。metric 为 size、description、either。summary 和 shops 始终先于商品搜索和分页计算 |
| GET cohorts/evidence | 传列表的 revision、signedTo、days、metric、shopPk、可选 spuPk 和 period=current 或 baseline。从全店列表进入时另传 allScope=true |
| POST events/{eventId}/follow | 提交 expectedVersion、state 和可选 owner、subtype、note、reviewOn。依次 OPEN → IN_PROGRESS → OBSERVING → CLOSED。同一操作重试返回相同版本 |

403 检查页面和写权限。404 检查店铺、商品或分组归属。409 关闭抽屉并刷新后重试。422 检查日期和窗口，过晚的签收日返回 latest。503 检查三项水位。不要将错误当作零单。

## T01 至 T09 验收

- T01、T03、T05、T06 见 tests/reporting/test_after_sales_cohorts.py。多款订单在整店去重，尺码取并集。样本店描述不符 6/218 对 3/240，变化 +1.50 pp，商品 3/29，占问题 50%，占件数 12.78%，差 +37.22 pp。
- T02、T04、T07 见 tests/api/test_after_sales.py。以签收时刻为左闭端点，336 小时为右开端点。欠缺任一包裹时间时不补签收。查本期、历史时核对 evidence.total 与对应分子。手工标记不参与事实计算。
- T08 见 tests/jobs/test_after_sales_reason_alert.py。使用合成订单和替代发送函数。验证首轮静默、同单重放、限频、失败重试、预览、水位停滞和关闭后复发。越南 09 点的日报只使用昨天及以前的完整日，按店和原因合并。首次上线后观察一整个日报周期。
- T09 见 frontend/src/pages/after-sales/index.test.tsx。构建后使用窄屏检查四页、抽屉 Escape、焦点恢复和订单返回；表格只应在自身容器内滚动。生产订单量下的查询延迟和真实飞书送达需要上线后观察。

隔离测试通过 scripts/test_isolated.sh fast 指定 tests/api/test_after_sales.py、tests/reporting/test_after_sales_cohorts.py、tests/reporting/test_after_sales_alerts.py、tests/jobs/test_after_sales_reason_alert.py、tests/jobs_tiktok 下三个相关同步任务及 tests/access/test_route_page_coverage.py。模板必须包含 0121 迁移。前端在 frontend 依次执行 npm run typecheck、npm run test:unit -- src/pages/after-sales 和 npm run build。

## 物流覆盖与签收批次排查

物流任务继续每 600 秒通过单飞队列运行。每店一次选出有运单的非终态包裹，按订单冻结目标，每批默认 100 单。仅在订单明确取消、有取消时间、唯一已知包裹待揽收、无运输或签收事实，且所有轨迹都有时间、仅包含下单、打包和取消配送、最后有取消配送证据时免查。若订单关联原始记录，只按主键检查包裹数组长度和本包裹最近归档的取消证据。订单同步刷新运单后必须重新核实，不能沿用旧运单的取消事件。下一轮重新判断。订单打包时间不作为已运输证据。

查看 integration.sync_jobs.extra.logisticsV2。核对 candidateOrders 等于 excludedCancelledOrders 加 targetOrders，目标等于成功、再分类、失败与未处理之和。完整轮还要求计划批数等于访问批数、零失败与未处理、published 为真，并核对 tiktok.logistics.success 等于 startedMs。事件游标与覆盖游标独立。每次 tracking 请求间隔至少 250 毫秒。连续限流或等待超过 120 秒会停止本轮，检查 cooldownUntil，等待正常队列恢复。不要手工写游标或重启追轮。

仅 READY 店铺参与当前统计。没有新鲜店铺时，历史批次只供查看。异常店可继续查询申请，暂停风险升级和关闭建议。部署后核对 API、Worker 版本和两轮独立 scheduled 记录，再检查三个来源的时间、参与范围、发生率、基线和证据。回退通过部署工作流选择兼容旧版本，同时回退 API 和 Worker，不降级数据。

### 队列送达核查

若售后提醒进入 needs_review，先确认原进程停止，再按该次业务审计 pending_delivery 对照事件和渠道回执。旧版根据案例关联核对，新版核对 tokens 的第一项。队列在首个结果不明的请求后停止发送，后续预留项尚未发送。仅当明确已送达时通过管理员核查确认成功，明确未送达时才可确认失败。已确认的其他事件不随本次核查重放。缺乏证据时保持阻塞，不以超过 15 分钟或空 outbox 判定未送达。

确认与登记同事务执行。旧版成功补登记并关联案例，新版成功标记 sent，明确未送达和未尝试的预留项标记 failed，后续仍由原规则决策。台账冲突时返回 409 并保留阻塞。不能直接改库或发送测试消息。
