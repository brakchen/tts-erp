# 同步任务的事务边界

## 执行与失败

[任务审计](../../tts_erp_v2/jobs/runner.py)和业务写入分别提交。这样其他会话可以看到正在运行的任务，失败时也能保留完整写入的单元。网络请求、限流和重试期间若保持事务，会长时间占用连接和行锁。[事务回归测试](../../tests/sync_worker/test_transaction_boundaries.py)覆盖上游请求、图片传输、失败回滚和异常退出。

## 游标与重试

事实先提交，游标最后推进。两次提交之间若进程退出，旧窗口会重放。以业务键幂等写入可以吸收重复，反过来先推进游标却会永久跳过失败的订单或子项。游标年龄的含义见 [ADR-0002](adr/0002-sync-cursors-orphan-staleness.md)。

| 业务单元 | 为什么在这里分界 |
| --- | --- |
| [财务账单](../../tests/jobs_tiktok/test_finance_v202501.py) | 跨页核对笔数和金额后才能发布完整账单。重取时金额相等仍可能遗漏旧交易，需保留旧版供核查。见[账单同步](../../tts_erp_v2/jobs/tiktok/finance/_statements.py)。 |
| [妙手采购单关联](../../tests/jobs_miaoshou/test_purchase_order_links_reconcile.py) | 已返回采购单中移除的关联与整单未返回含义不同。只有完整分页才足以核对缺失，旧观察不能覆盖新关系。[分页测试](../../tests/jobs_miaoshou/test_purchase_order_links_pagination.py)和[时序测试](../../tests/jobs_miaoshou/test_purchase_order_links_freshness.py)覆盖这两项风险。 |
| [预测与结算](../../tests/jobs/test_profit_forecast.py) | 两个阶段可以独立成功。一个阶段失败时，另一个阶段已提交的产物仍有效。 |

## 凭据

[凭证刷新](../../tts_erp_v2/proxy/token_service.py)使用同一份授权快照发请求和校验写回，避免在等待上游期间覆盖重新授权的结果。事务生命周期遵循 [SQLAlchemy 2 的会话事务模型](https://docs.sqlalchemy.org/en/20/orm/session_transaction.html)（MIT）。
