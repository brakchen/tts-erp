# 广告日数据与历史覆盖

[接入契约](../api/dumps-data-contract.md#6-广告消耗ad-域)定义载荷。本文说明已观察、已完成和已覆盖的区别。线上排查见[广告运维](../ops/analytics-sync.md)。

## 1. 数据来源

### 1.1 当天观察

`kind=today` 表示一次累计观察，按店铺、广告账户和日期登记轮次。大计划可拆分上传。只收到分片时，暂存成功并不等于计划已完整入库。旧版本无快照标识的兼容处理见接入契约。

### 1.2 `plugin.ad_daily`

完整的 today 和 daily 共用日级事实表。自然键包含店铺、广告账户、接口、计划、商品和日期。按 `observed_at` 防止迟到的旧观察覆盖新值。多次观察不跨轮次相加。原始记录保存在 `plugin.ad_raw_log`，不从历史原文重复累计消耗。

### 1.3 完成与覆盖

| 问题 | 依据 |
| --- | --- |
| 分片收齐了吗 | `ad_sync_snapshot_parts`、`ad_sync_snapshots` 与响应的 `assembled` |
| 当天轮次完成了吗 | `ad_sync_runs` 的完成时间。空选中集合也能正常完成 |
| 昨天还需要补传吗 | [coverage 接口](../api/external-api.md)的日级覆盖结果。商品历史覆盖只计 `source_kind=daily`，当天观察不能代替次日校准 |
| 计划现在是否投放 | `ad_campaigns` 的状态快照与商品链接。不能由窗口消耗反推当前状态 |

旧 `ad_today` 与 `ad_monthly` 独立表均已退役。协议兼容字段不意味着存在同名物理表。

## 2. 新鲜度

全局进度按店铺取已完成轮次的最大 `observed_at`。尚无完成轮次的店铺才回退到 `ad_daily.updated_at`。广告消耗按 2 小时判灯，计划状态按配置判灯。`stale_48h` 是独立的 48 小时标记。全局显示最新观察时间时仍可能有部分店异常，须查看 `shop_summary`。

## 3. 回归核对

分别检查完整观察、分片未齐、合法重放、旧观察及历史校准。测试见[覆盖率](../../tests/api/test_analytics_coverage.py)与[接入契约](../../tests/api/test_analytics_v2_contract.py)。开发阶段的表设计和原 §8.1 测试计划见[历史方案](../archive/2026-12-15/design/daily-sync-with-coverage.md)。
