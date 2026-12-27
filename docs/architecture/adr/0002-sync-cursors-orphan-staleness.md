# ADR-0002　游标长期不变时如何判断同步健康

2026-09-04 的复盘发现，商品同步仍有成功记录，但店铺连续几天没有新商品。游标记录业务窗口的进度，单看游标年龄无法判断任务是否运行。诊断时应结合相同作用域的同步尝试、目标和上游变化。

原复盘把 `tiktok.finance.statements` 视作孤儿。这个判断已失效。如今[财务任务](../../../tts_erp_v2/jobs/tiktok/finance/)分别维护打款与账单游标，[回归测试](../../../tests/jobs_tiktok/_finance_ingestion.py)验证两者独立推进。按[任务注册表](../../../tts_erp_v2/sync_worker/registry.py)做名称差集会把有效的子任务游标误判为孤儿。

[时间字段](0001-time-fields-convention.md) · [事务与失败恢复](../sync-transaction-boundaries.md)
