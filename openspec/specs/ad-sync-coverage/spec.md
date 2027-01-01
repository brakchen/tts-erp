# 广告日数据同步与覆盖

## Purpose

规定广告日数据从采集上报到覆盖判断的语义：当天观察（today）、次日校准（daily）、分片与轮次完成、日级事实表写入以及新鲜度判定。

## Requirements

### Requirement: 当天观察与分片汇总

kind=today 的请求 MUST 表示一次累计观察，按店铺、广告账户和日期登记轮次；大计划可以拆分上传，只收到分片时暂存成功不得视为计划已完整入库；分片是否收齐以 ad_sync_snapshot_parts、ad_sync_snapshots 与响应 assembled 为准；当天轮次是否完成以 ad_sync_runs 的完成时间为准，空选中集合也能正常完成。（来源：docs/design/daily-sync-with-coverage.md §1.1、§1.3）

#### Scenario: 分片未收齐不算完整入库
- **WHEN** 大计划只上传了部分分片
- **THEN** 暂存成功但 assembled 为假，计划未完整入库

#### Scenario: 空选中集合的轮次
- **WHEN** 一次轮次没有任何选中的计划
- **THEN** 该轮次仍能正常标记完成

### Requirement: 日级事实表写入

完整的 today 与 daily 数据 MUST 共用 plugin.ad_daily 日级事实表，自然键包含店铺、广告账户、接口、计划、商品和日期；写入按 observed_at 防止迟到的旧观察覆盖新值；多次观察不得跨轮次相加；原始记录保存在 plugin.ad_raw_log，不得从历史原文重复累计消耗；旧 ad_today 与 ad_monthly 已退役，协议兼容字段不代表存在同名物理表。（来源：docs/design/daily-sync-with-coverage.md §1.2）

#### Scenario: 迟到旧观察不覆盖新值
- **WHEN** 一条 observed_at 更早的观察在较新观察之后到达
- **THEN** 已写入的较新值保持不变

#### Scenario: 多次观察不累加
- **WHEN** 同一店铺、账户、日期与计划多次上报累计观察
- **THEN** 日级事实按自然键保留最新观察，不相加

### Requirement: 覆盖与补传判断

昨天是否需要补传 MUST 以 coverage 接口的日级覆盖结果为准；商品历史覆盖只计 source_kind=daily，当天观察不能代替次日校准；计划当前是否投放 MUST 看 ad_campaigns 的状态快照与商品链接，不能由窗口消耗反推当前状态。（来源：docs/design/daily-sync-with-coverage.md §1.3）

#### Scenario: 只有当天观察不能算历史覆盖
- **WHEN** 某商品只有 source_kind=today 的观察
- **THEN** 商品历史覆盖不计入该商品，仍需要 daily 校准

#### Scenario: 不从消耗反推投放状态
- **WHEN** 某计划在窗口内没有消耗
- **THEN** 计划是否投放仍以 ad_campaigns 状态快照与商品链接为准

### Requirement: 新鲜度与判灯

全局广告进度 MUST 按店铺取已完成轮次的最大 observed_at，只有尚无完成轮次的店铺才回退到 ad_daily.updated_at；广告消耗按 2 小时判灯，计划状态按配置判灯；stale_48h 是独立的 48 小时标记；全局显示最新观察时间时仍可能有部分店异常，必须查看 shop_summary。（来源：docs/design/daily-sync-with-coverage.md §2）

#### Scenario: 有完成轮次的店铺
- **WHEN** 某店铺至少有一个已完成轮次
- **THEN** 全局进度使用该店已完成轮次的最大 observed_at，不回退 ad_daily.updated_at

#### Scenario: 没有完成轮次的店铺
- **WHEN** 某店铺尚无完成轮次
- **THEN** 全局进度回退使用 ad_daily.updated_at
