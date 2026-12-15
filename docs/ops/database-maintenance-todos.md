# 数据库维护待办

> 本文记录已明确延后的数据库维护决策；不是可自动执行的清理计划。

## TODO 1：大表 retention

**状态：等待用户决策。**

2026-09-30 的历史测量（不代表当前容量）：

| 表 | 行数 | 大小 |
| --- | ---: | ---: |
| `integration.raw_records` | 873,404 | 1.128 GiB |
| `plugin.intercepted_requests` | 1,265,553 | 1.004 GiB |
| `plugin.plugin_logs` | 199,592 | 0.681 GiB |
| `plugin.ad_raw_log` | 365,923 | 0.635 GiB |

已实现[原文冷归档](raw-cold-archive.md)。上传、热库正文清理与整行删除分别核查。仍须确认实际启用范围、保留策略、分区需求、依赖审计和恢复方案。


## TODO 2：生产 dump 归档策略

**状态：等待用户决策。**

待确定：本地保留天数、异机或对象存储副本、checksum 清单、删除授权流程与定期 restore drill。

现有历史 dump 不应在该策略明确前自行删除。
