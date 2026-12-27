# 六店利润预测并行实验

服务端任务 `analytics.profit_parallel` 使用独立系统队列。每天北京时间 09:15 采集，至 23:45 每 15 分钟检查一次当日是否成功。窗口内服务重启会补查。未完成时重试，成功后同日触发跳过。可在同步任务管理页查看状态或暂停，手动触发同样遵循时间窗口和幂等限制。任务失败不会阻塞 V15、V16 或触发店铺写入。

## 数据与时间

- 固定方案 `53a696439160` 对照 29 个版本，包含 V15 正式基线和 V16 同期对照。首轮为 2026 年 12 月 27 日至 2027 年 1 月 10 日的越南日末快照。1 月组另跟踪 1 月下单的订单至 2 月 10 日，1 月 1–10 日必须与首轮的逐日预测一致。原 18 版作为 29 版的子集同时复核。重合的日期和人群不加总。
- 日末配对后次日上午首次采集。收盘前部署当天只生成空报告，不计作第一个入组日。没有合格的正式配对、包含补算或历史摘要漂移时保留已有结果，失败等待重试。以前漏掉的日期显式标记，不能用后来已知的结果还原当日预测。
- 全部订单和费用来自同一个只读快照。剔除采集时已出账或已确认的订单。预测只使用截止当时可见的信号，售后延迟的日汇总随首次采集锁定。按店铺和原下单日整组核平后再更新实际收益和误差。此后继续每日复核，关闭实验前需确认样本成熟度。
- 数据表只存聚合值与不可逆摘要。自动部署新增 `reporting.profit_parallel_days` 和 `reporting.profit_parallel_reports`。前者按方案和预测日插入一次，后者按方案和采集日保存评分。两者同事务发布。不会向正式预测表追加候选，不改变经营页面、结算或正式模型配置。

## 复核

```sql
SELECT observed_on, observed_at,
       report #>> '{full,panels,all,orders}' AS enrolled,
       report #>> '{full,panels,all,scored}' AS scored,
       report #> '{full,alerts}' AS alerts,
       report #> '{january,alerts}' AS january_alerts
FROM reporting.profit_parallel_reports
WHERE plan_id LIKE '53a696439160%'
ORDER BY observed_on DESC LIMIT 3;

SELECT snapshot_date, seal #>> '{all,count}' AS orders,
       seal #>> '{all,captured}' AS captured
FROM reporting.profit_parallel_days
WHERE plan_id LIKE '53a696439160%'
ORDER BY snapshot_date DESC LIMIT 5;
```

若缺当日报告，先查独立队列、当日日结和 V16 同期配对，再查账单与售后数据。失败时任务审计只记录异常类型。遇到历史摘要变化，应保留原记录核查数据修订，不删除或重写日封存。
