# 插件数据接入契约

## §1 端到端总览

插件逐次上传采集结果。HTTP 2xx 表示该请求约定的处理已经完成。它可以对应空页、重复观察或已保存的分片，不能据此推定整轮完成。排查时用响应中的 `requestId` 关联请求，访问条件见[对外契约](external-api.md)。

| 接口 | 作用域 | 可执行样例 |
| --- | --- | --- |
| `POST /v2/order-sync/dumps` | 订单协议 v1，`sellerId` 与 `shopId` | [订单列表](../../tests/api/_fixtures/cross-repo-order-dump.json) |
| `POST /v2/analytics/sync/dumps` | 广告协议 v4，`sellerId` 与 `advertiserId` | [每日商品指标](../../tests/api/_fixtures/cross-repo-analytics-v4-dump.json) |

[跨仓契约测试](../../tests/api/test_cross_repo_plugin_contract.py)逐类提交[请求样本](../../tests/api/_fixtures/)并检查持久化结果。样本用于验证兼容性，实际采集范围与数据时效需另查运行记录。

## §2 订单接入与回执

[请求模型](../../tts_erp_v2/api/v2/order_sync.py)定义字段、长度和兼容别名。一次请求一个 dump，`createdAt` 是带时区的采集时间。响应追踪号[取自请求头或由服务端生成](../../tts_erp_v2/api/v2/_common.py)，不能假定照抄请求体里的 `requestId`。

| HTTP | 调用方处理 |
| --- | --- |
| 200 | 本次处理完成。空 `data` 不提供写入行数。 |
| 400、413 | 修正 JSON、模型字段或请求大小后再提交。 |
| 422 | `EMPTY_RESPONSE_BODY` 表示源响应体缺失，`PARSE_ERROR` 表示内容解析失败。保留诊断，不推进采集进度。 |
| 500 | 持久化异常，核对请求后重试。 |

[接口测试](../../tests/api/test_order_sync_contract.py)区分明确的空集合与缺失结构。[事务测试](../../tests/plugin/orders/test_intake.py)验证解析失败回滚业务行但提交健康记录，数据库失败则回滚整次写入。

## §3 订单域选择

[域类型](../../tts_erp_v2/plugin/orders/intake/_types.py)与[分派逻辑](../../tts_erp_v2/plugin/orders/intake/_service.py)覆盖订单、详情、历史、物流、售后和结算。对接时容易混淆的情形有两种。

- [物流](../../tests/api/_fixtures/order-sync-logistics-dump.json)和[订单历史](../../tests/api/_fixtures/order-sync-order-history-dump.json)都需要 `mainOrderId`。订单终态和物流终态独立判断，避免遗漏延迟送达的轨迹。见[订单业务规则](../business/order-domain-business-rules.md)。
- [结算列表](../../tests/api/_fixtures/order-sync-statements-list-dump.json)和[结算明细](../../tests/api/_fixtures/order-sync-statements-transaction-dump.json)共用 `statements`，按响应的 `data.sku_record` 是否存在分流。`/has-data` 可核对版本，`/reconcile` 可核对订单锚点与物流候选，两者均不提交 dump。

## §4 字段与关联

[解析器](../../tts_erp_v2/plugin/orders/parser/)负责将上游字段转成[业务模型](../../tts_erp_v2/db/models/plugin/_chrome_dump.py)。跨域查询先限定店铺，再按[端点关联键](../business/endpoint-join-keys.md)确定订单、包裹和结算明细粒度。直接把多条商品行、物流事件和费用明细联表会放大金额。

## §5 历史排查记录

2026-09-15 的排查发现，拦截记录中出现过 148 条结算相关响应，但当时未确认上传中断的位置。该次处置选择重新采集，未授权以拦截记录回填。另有 353 条物流上报的响应体为空。现行[错误处理测试](../../tests/api/_order_sync_dumps_payload.py)覆盖空响应和缺失列表。

### §5.5 时间字段的静默缺失

早期订单样本包含以数字字符串表示的时间。整批成功仍可能伴随个别字段为空。[解析回归测试](../../tests/plugin/orders/test_parser.py)覆盖秒、毫秒、微秒和无法解析的字段。

## §6 广告消耗（ad 域）

### 6.1 采集授权与覆盖

[广告请求模型](../../tts_erp_v2/api/v2/analytics/_models.py)和[接收路由](../../tts_erp_v2/api/v2/analytics/_dumps.py)定义 v4 格式。多台采集机使用同一账户时，`X-Plugin-Version` 与 `X-Plugin-Instance-Id` 标识安装实例。归档里的 `collector` 由服务端生成，只用于排查。

使用 `POST /v2/analytics/sync/collection-lease` 领取授权。取得有效的 `owned=true` 回执后，续期、释放、发现计划、上传和轮次请求携带 `X-Collection-Generation`。收到 `409 LEASE_LOST` 时停止旧轮次，不能沿用旧授权重放。兼容旧客户端的条件见[租约测试](../../tests/api/_analytics_t0_leases.py)。

`daily` 负责历史校准，`today` 是商品的当日滚动观察。日级覆盖只认校准结果，否则次日会漏采。`GET /v2/analytics/sync/coverage` 按商品分析或计划变更日志端点核对，分页见[覆盖方案](../design/daily-sync-with-coverage.md)。[变更日志样本](../../tests/api/_fixtures/analytics-daily-campaign-opt-dump.json)与[回归测试](../../tests/api/test_analytics_dumps_v4.py)覆盖日志、归档的一致性和旧版兼容。

### 6.2 轮次与分片

以 `POST /v2/analytics/sync/today-runs` 登记计划集合，完成后调用 `POST /v2/analytics/sync/today-runs/{snapshotId}/complete`。空集合也能完成。业务新鲜度取已完成轮次的观测时间，不能用最新上报时间代替。见[轮次测试](../../tests/api/_analytics_t0_runs.py)。

[当天商品样例](../../tests/api/_fixtures/analytics-today-product-dump.json)中，单计划超过请求上限时可用 `chunkIndex` 和 `chunkCount` 分片。成功回执还需区分保存位置。

| `data.storage` | 后续动作 |
| --- | --- |
| `plugin.ad_sync_snapshot_parts` | 分片已保存，继续传其余分片。 |
| `plugin.ad_daily` | 快照已组装。合法重放也可返回 `assembled=true, applied=false`，不会刷新观测时间。 |
| `plugin.ad_raw_log` | 旧观察只归档，结束旧轮次，重新采集时使用新 `snapshotId`。 |

同一 `snapshotId` 对应不同完整内容会触发 `422 SNAPSHOT_CONFLICT`。完整空快照不清除已有累计值。[快照测试](../../tests/api/_analytics_t0_snapshots.py)和[分片测试](../../tests/api/_analytics_t0_chunks.py)覆盖乱序、冲突和响应丢失后的重放。

### 6.3 指标缺失与真实零值

商品消耗、成交金额、ROI 和订单量中的 `null`、空白和 `"-"` 表示未知，真实的零保留。非法指标返回 `422 INVALID_AD_METRIC`，用 `errors[].loc` 定位，修正后重传整批。精度与范围见[指标校验](../../tts_erp_v2/plugin/ads/metrics.py)。旧采集端缺少状态或源 ROI 时的保留条件见[混合版本测试](../../tests/api/_analytics_t0_collectors.py)。

## 广告计划当前状态快照（protocol v4 扩展，2026-11-29）

`campaignSnapshot` 逐页上传[计划列表原始响应和展开的行](../../tests/api/_fixtures/analytics-campaign-snapshot-dump.json)。重试保留原采集时间。源请求失败、缺失列表、行和源页不符时整页拒绝，合法空页可以成功。原始页和状态同事务写入。

计划状态独立于费用。费用明细上的 `campaignStatus` 反映目前最近一次观察，不能还原费用发生日的状态。本轮未出现的计划不据此判为暂停或删除。同号计划按店铺和广告账户区分。见[状态映射](../../tts_erp_v2/plugin/ads/campaign_status.py)、[整页与过期测试](../../tests/api/test_campaign_snapshot.py)及[运维核对](../ops/analytics-sync.md)。

## §11 main_order_status 码值实测交叉验证（2026-09-14）

当日一个店铺的 494 单样本中，100 至 104 依次为 1、71、329、7、86 单。103 与 104 组均伴随 `reverse_module`，前一组观察到 `reverse_type=3`，后一组为 4。样本相关性不足以确认所有店铺的枚举含义，证据分级见[状态码记录](../reference/enums/main-order-status.md)。
