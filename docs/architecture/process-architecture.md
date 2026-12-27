# 服务与同步任务

## 服务边界

API 托管 [MCP](../guides/mcp-server.md)。[请求顺序测试](../../tests/access/test_app_middleware_order.py)保证鉴权先于按身份限流。Sync Worker 独立运行，与 API 共用数据库。涉及队列协议变更时，两端版本需兼容。部署和回退见[运维手册](../ops/tts-erp.md#发布与回退)。

[RunningHub](../api/runninghub.md) 和[每日发布通知](../video-publish/daily/rollout.md)由独立消费者处理。交付服务模板无法证明线上已启用。[运行状态与日志](../ops/tts-erp.md#运行状态与日志)列出核实方法。

## 同步任务

[任务注册表](../../tts_erp_v2/sync_worker/registry.py)定义周期、入口及是否排队。[调度器](../../tts_erp_v2/sync_worker/scheduler.py)分池调度，使一类任务的积压不占满其他池。[模块边界](../../tests/sync_worker/test_module_boundaries.py)和[并发测试](../../tests/sync_worker/test_scheduler_concurrency.py)覆盖运行路径。

排队任务的提交与实际执行分离。`integration.sync_runs` 记录提交时冻结的目标，`integration.sync_jobs` 记录业务尝试。关闭周期或调用方等待超时后，已提交的批次仍可能执行。[取消排队批次](../ops/tts-erp.md#取消排队批次)只适用于尚未领取的请求。

[领取保护](../../tts_erp_v2/sync_worker/ownership.py)依赖绑定到 PostgreSQL 会话的执行锁，锁连接需要保持会话亲和性。心跳走独立短事务，停更时进程仍可能持锁。提交结果不明时保留互斥，按[中断批次核查与恢复](../ops/tts-erp.md#中断批次核查与恢复)核对实际产物。参见[队列测试](../../tests/sync_worker/test_sync_queue.py)和[业务事务边界](sync-transaction-boundaries.md)。

### 未结清利润预测与核对

预测按越南日历分时段，补跑沿用原时段，避免把后续观察倒填到旧预测。核对已有订单可以独立完成，因此成功审计不能证明已产出正式预测。核对方法见[预测验收](../ops/tts-erp.md#利润预测队列验收与回退)、[时段测试](../../tests/sync_worker/test_forecast_queue.py)和[未配置模型时的行为](../../tests/jobs/test_profit_forecast.py)。

## 历史数据

旧手工视频发布的[模型映射](../../tts_erp_v2/db/models/publishing_legacy.py)保留历史表及设备占用依据，避免自动生成迁移时误删。当前发布入口见[每日发布架构](../video-publish/daily/architecture.md)。
