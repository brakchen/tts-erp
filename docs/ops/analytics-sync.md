# 广告同步运维

Chrome 扩展 `ads-data-sync` 将 TikTok Seller Center 的广告分析和变更日志以单条 dump
提交给 ERP API。服务端验证请求、处理幂等并写入 PostgreSQL 的 `plugin` schema。
协议以 [dumps 数据契约](../api/dumps-data-contract.md#6-广告消耗ad-域) 为准。

## 当前接口

| 方法和路径 | 用途 |
| --- | --- |
| `GET /v2/analytics/sync/coverage` | 分页查询 `kind=daily` 的已覆盖范围，供扩展计划历史补传。 |
| `POST /v2/analytics/sync/dumps` | 接收一条 protocolVersion 4 dump 或 today 分片。 |
| `POST /v2/analytics/sync/today-runs` | 登记 scope/day 的 T+0 轮次和选中计划集合。 |
| `POST /v2/analytics/sync/today-runs/{snapshotId}/complete` | 全部选中计划及分片到齐后完成轮次；空选中集合也可完成。 |
| `POST /v2/analytics/sync/plugin-logs` | 接收扩展的运行日志。 |

使用 `readwrite` API key，覆盖相应的 `sellerId` 和 `advertiserId` 作用域。
HTTP 状态是处理结果。可重试错误按响应中的 `retryable` 处理，并保留 `requestId` 用于排查。

## 接入与排查

生产基址为 `https://chen.daqiangplatform.com/tts`。本地验证使用已启动的回环实例和测试用 key。

```bash
BASE_URL=http://127.0.0.1:9877
curl --fail-with-body --get "$BASE_URL/v2/analytics/sync/coverage" \
  -H "Authorization: Bearer $TTS_ERP_TEST_KEY" \
  --data-urlencode "sellerId=$TEST_SELLER_ID" \
  --data-urlencode "advertiserId=$TEST_ADVERTISER_ID" \
  --data-urlencode "endpoint=/oec_ads/shopping/v1/oec/stat/post_product_list" \
  --data-urlencode "kind=daily" \
  --data-urlencode "startDay=$TEST_START_DAY" \
  --data-urlencode "endDay=$TEST_END_DAY"
```

- coverage 以天级范围和计划为维度分页返回，按 `pagination.hasMore` 继续翻页。
- POST dump 的 JSON 结构、允许的 endpoint 和错误语义见 [广告域契约](../api/dumps-data-contract.md#6-广告消耗ad-域)。
- API 在生产机的 `tts-erp.service` 中处理写入。用请求 ID 查 `/opt/tts-erp/logs/{stdout,stderr}.log`，
  服务和日志轮转见 [部署手册](tts-erp.md#运行状态与日志)。
- 源码入口为 [路由](../../tts_erp_v2/api/v2/analytics.py) 和
  [插件广告持久化](../../tts_erp_v2/plugin/ads/repository.py)。测试通过隔离入口执行，
  可按 [coverage 用例](../../tests/api/test_analytics_coverage.py) 或
  [v4 dump 用例](../../tests/api/test_analytics_dumps_v4.py) 选测。

## 如何判断单店是否滞后

AppShell 使用 `GET /v2/sync/freshness-overview`。广告汇总时间取最新有值店铺，多店中一家正常不能证明其他店及时。查看 `shop_summary.shops` 的逐店时间和状态。全部正常为 ok，全部超时为 crit，无可用时间为 unknown，其余为 warn。

- 广告消耗取每店已完成轮次的最大 `observed_at`，从未有完成轮次时回退到该店 `ad_daily.updated_at`。消耗按两小时判灯。
- 广告状态取 `ad_campaigns.received_at`，阈值来自运行配置。`stale_48h` 与以上判灯分别计算。
- 若显示延迟，对照插件实例、租约、分片和完成回执。店铺最近观察时间不能证明每个计划都有数据。

## T+0 小时级指标

T+0 使用 `kind=today` 写 `plugin.ad_daily`，与 T-1 按自然键保存最新 `observed_at`；
商品 Coverage 只统计 `source_kind='daily'`，临时行不会替代次日历史校准。插件每小时
重新读取店铺当地今天的完整计划列表，再采集选中计划的全部商品分页。大计划按
`chunkIndex/chunkCount` 上传，分片未收齐时只完成暂存，不完成计划或轮次。

`today-runs` 是采集完成账本：start 登记选中计划，complete 核对所有选中计划的完整
快照。空选中集合表示完整列表已读取且没有需要明细的计划，也可完成。排查时区分
`storage='plugin.ad_sync_snapshot_parts'`、`assembled=false`（分片已暂存）与
`storage='plugin.ad_daily'`、`assembled=true`（完整快照已生效）。过期分片的
`storage='plugin.ad_raw_log'`、`applied=false` 仅表示原文归档；不同 `snapshotId` 的过期观察无论单片或多片都终止旧轮次并由插件以新 `snapshotId` 重新采集。相同快照的合法重放仍返回完整快照回执，不表示指标快照生效或旧轮次可完成。
轮次数据新鲜度按 completed 轮次的最大 `observed_at` 判断；旧快照重放不刷新数据时间。完整协议见
[广告 T+0 小时级同步](../design/ads-t0-hourly-sync.md)。

### 0.1.269 起的主备采集

部署包含 0116_ad_collection_leases 的 ERP 后，再更新广告插件。每个卖家和广告账户共用一条 plugin.ad_collection_leases。先在 6 店两台设备更新，核对弹窗角色、实例编号和日志 ad_collection_lease 中的 acquire 结果。两端均需绑定正确且已登录的广告页。首个申请成功的实例成为主设备，续约约 30 秒一次，租约 180 秒有效。备用设备正常情况下每分钟检查一次。主设备关闭浏览器或断电后通常在 3～4 分钟内接管，后台休眠、网络中断或页面不可用会推迟接管。恢复的设备不抢占。弹窗主动释放后冷却 3 分钟。

默认 enforced=false 仅放行无授权序号的旧插件。新版始终检查授权。核对两端的版本和实例、观察至少一轮完整小时任务、确认不再有旧插件请求后，由生产运维按 seller_id 和 advertiser_id 将该行 enforced 设为 true。切换前后保留本行，禁止重置 lease_generation。回退旧插件前先将该行 enforced 改回 false。旧版仍能访问平台，强制校验只能阻止其写入 ERP。

```sql
SELECT seller_id, advertiser_id, instance_id, plugin_version, lease_generation,
       enforced, heartbeat_at, expires_at, expires_at > now() AS live, task_success_at
FROM plugin.ad_collection_leases WHERE seller_id = :seller AND advertiser_id = :advertiser;
```

接管后使用已完成的小时、状态和发现时间调度。历史补采按已有覆盖和本地计划清单检查，首次接管缺少清单时重新发现。未完成的受控小时任务在交接时标记 superseded_at，过期队列不会以新身份重放。排查时检查 plugin.ad_sync_runs 的 instance_id、lease_generation、completed_at、superseded_at。租约过期时先查绑定页、ERP 连通性及浏览器是否休眠。

### 旧版多设备排查


从插件 0.1.268 起，导出诊断的 `instanceId` 可与下方原始上报按安装实例核对。空值表示未收到有效标识。版本反映发送时的插件，旧队列可能跨版本重放。若浏览器配置被整份复制，实例 ID 也可能相同。开始和结束请求可在服务端 `today_run` 日志中按 snapshot_id 关联。

```sql
SELECT created_at, kind, campaign_id,
       request_body #>> '{collector,pluginVersion}' AS version,
       request_body #>> '{collector,instanceId}' AS instance_id,
       request_body #>> '{snapshot,snapshotId}' AS snapshot_id
FROM plugin.ad_raw_log
WHERE seller_id = :seller AND day = :day
ORDER BY created_at DESC LIMIT 100;
```

消耗取 `plugin.ad_daily`，不可累加原始上报。重复采集会增加平台请求与原始归档量。两台设备若交错完成同一计划，较早的任务可能因最新快照已替换而收到 422 `RUN_INCOMPLETE`，反复重试完成确认。建议同店仅启用一台自动采集，备用设备按需启用。

## 广告计划当前状态

计划状态使用独立的 `campaignSnapshot` 转储；插件每 10 分钟采集一轮，
启动、绑定或配置恢复后检查是否需要继续采集。查询窗口包含店铺当地今天，
原始状态来自计划列表，与每日广告消耗的补采范围和 coverage 无关。
一次上传对应一个源列表页，不按计划逐个请求详情；复用插件的请求限流，
同一状态采集任务不重叠。店铺登录失效、浏览器退出或电脑休眠会中断采集。

ERP 的 `plugin.ad_campaigns` 按店铺、广告账户和计划 ID 保留当前观察。
只有更新的采集时间才替换当前状态，重复或迟到的上传不会把暂停回退成投放中。
某个计划未出现在列表中不会触发删除或自动判定结束。合法空页保留既有状态，
无效响应和持久化失败不得返回成功。当前状态表不参与每日消耗、归因和盈利计算。

广告日明细和 SPU 盈利详情的广告页签显示「当前计划状态」与「状态最后同步」。
后者是源状态采集时间，页面同时标出显示时区；不是广告指标更新时间或页面查询时间。
查询历史消耗日期时仍展示最近采集的计划状态，不构成历史状态回放。
超过 20 分钟未观察到该计划时，服务端将状态标记为滞后，页面展示「上次」状态。
没有状态记录时显示「尚未同步」，未知平台码保留原值，不推测为暂停或结束。
当前真实样本尚未确认「已结束」的源状态码；结束时间字段不用于推导状态。
首次上线验收需用当前无筛选请求全分页对照店铺已知的投放、暂停、结束及零消耗计划，
确认平台默认列表覆盖范围，并按真实样本补充新增状态映射。

排查顺序：检查插件绑定的店铺/广告账户和登录状态 → 检查状态任务的 HTTP 错误与
`requestId` → 核对页面状态时间。不能以广告日消耗已经同步成功证明计划状态也已更新。
原始页沿用 `plugin.ad_raw_log` 留证；新功能不自动清理现有广告事实或原始日志。
长期保留策略按 [数据库维护待办](database-maintenance-todos.md) 统一管理。

发布顺序：迁移 `0078_ad_campaign_status` 由部署流水线在正向部署时自动执行（重启服务前 `alembic upgrade head`），发布包含状态接收和查询的 ERP API/前端，
随后更新广告插件至 `0.1.262` 或兼容版本。旧版广告消耗协议仍可使用；无需为状态同步启用新的服务端轮询 Worker。
迁移以 `NOT VALID` 扩大原始日志的已有类型约束，避免在发布事务中扫描历史日志；
新写入仍立即校验。如需完成旧行验证，由人工在独立维护事务中执行 `VALIDATE CONSTRAINT`。
生产迁移、重启与回退继续遵循 [部署手册](tts-erp.md#发布与回退)。

## 协议演进

早期版本使用 `/batches`、cursor work-list 及 `/cursor` 单日预检。当前 coverage
接管日级覆盖查询，旧端点只供历史追溯。见 [dump 架构记录](../archive/dump-architecture.md)、
[历史区间聚合](../archive/range-aggregate-history-sync.md) 和
[daily + coverage 方案](../design/daily-sync-with-coverage.md)。
