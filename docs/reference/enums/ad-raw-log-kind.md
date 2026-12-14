# `plugin.ad_raw_log.kind` — 广告 raw log 类型

> 广告 dump 的粒度分类（按日/按当前/按活动快照）。
> 字段用 `CheckConstraint` 强制约束。

## 来源
- DB column: `plugin.ad_raw_log.kind` (Text, NOT NULL)
- DB constraint: `ck_ad_raw_log_kind: kind IN ('daily', 'today', 'campaignSnapshot')`
- 类型: **text**（✅ 数据库层 CK 约束）
- 文档锚点: `tts_erp_v2/db/models/plugin.py:701-707`

## 取值（✅ CK 约束固化）

| 等级 |  值 | 含义 | 用途 |
| :---: | --- | --- | --- |
| ✅ | `daily` | 天级 dump | 历史日数据 |
| ✅ | `today` | 实时 dump | 30s ON CONFLICT DO UPDATE 刷新 |
| ✅ | `campaignSnapshot` | 当前计划状态快照 | 每 10 分钟一轮、按页上报，状态落 `plugin.ad_campaigns` |

## 引用
- 代码: `tts_erp_v2/db/models/plugin.py:701-707`
- 文档: `docs/design/daily-sync-with-coverage.md §1.1-§1.3`
