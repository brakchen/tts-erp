# TikTok 广告 T+0 滚动同步调研与后端设计

> 日期：2026-12-13
> 更新：2026-12-14（二次决策）撤销 T+0 的 `opt_status` 过滤、恢复两接口全量拉取（完整性优先，见 2.6）；T+0 轮询周期回到 60 分钟，`page_size` 采用 500 单页拉全
> 状态：主干已实现。下文保留开发前的接口调研、备选方案与验收计划。现行存储见[日级覆盖](daily-sync-with-coverage.md)，协议见[采集契约](../api/dumps-data-contract.md)，部署与诊断见[运维手册](../ops/analytics-sync.md)。
> 范围：`ads-data-sync` 插件、`tts-erp` 广告写入与报表读取
> 调研方式：静态代码审查 + 通过 `ziniao-cli` 在已登录的越南服装 6 店广告页执行只读接口请求
> 安全边界：未调用广告创建、启停、预算、计划修改或其他店铺写接口；未连接或修改数据库

## 0. 结论

推荐采用 **T+0 / T-1 共用 `plugin.ad_daily`，在写入层按自然键合并最新快照**：

- 复用 `POST /v2/analytics/sync/dumps`、`protocolVersion=4` 和现有 `dump.kind='today'`。`daily` 表示历史校准，`today` 表示当天滚动观察，二者都写 `ad_daily`。
- 为 `ad_daily` 增加 `observed_at/source_kind/snapshot_id`。只有更新的观察才能覆盖同一自然键，避免迟到的旧快照回写。
- 新增小型 `plugin.ad_sync_snapshots` 状态表，记录每个计划、接口、日期的最新快照、内容哈希和空结果心跳；新增 `plugin.ad_sync_runs` 记录 scope/day 级轮次完成状态，覆盖全部零活动但没有商品 dump 的场景。
- 不恢复已经退役的 `ad_today`，不增加读侧 `UNION ALL` 或合并视图。现有广告日明细、SPU ROI、驾驶舱、店铺对比和预聚合继续读取 `ad_daily`。
- 商品 daily Coverage 必须只认 `source_kind='daily'`，防止今天的临时行让次日 T-1 校准被跳过。
- 插件每小时查询店铺当地当天的报表。计划列表和商品明细均使用 `page_size=500`，不加状态过滤（见 2.6）。先读取计划当天指标，再对本轮指标非零或未知、上一周期有活动或已有当日事实的计划按 `campaign_id` 查询商品明细。次日 T-1 全量同步同样不加状态过滤，负责最终校准。
- 同一自然键的轮次快照是**替换**，不是累加；不同日期和不同商品的消耗、订单、GMV 再由后端求和。ROI 必须用 `SUM(GMV) / SUM(cost)` 重算。

## 1. 改造前的调研记录

### 1.1 当前生产链路

当前 `ads-data-sync` 为 `a7e4302` / `0.1.262`：

1. 计划发现只查 `[开店日或配置起点, 店铺当地 T-1]`，见 `plugins/ads-data-sync/src/core/settings.ts:123-135`。
2. `syncSpan()` 把历史终点固定为 `calendarDay(now, timeZone, -1)`，见 `plugins/ads-data-sync/src/core/dump-progress.ts:367-384`。
3. 商品指标与变更日志按历史 Coverage 补缺；今天实时刷新已删除，见 `plugins/ads-data-sync/src/core/dump-progress.ts:1235-1247`。
4. 每 10 分钟的 `campaignSnapshot` 只保存当前计划状态，不包含商品级消耗，见 `plugins/ads-data-sync/src/extension/campaign-status-sync.ts:66-67`、`:93-110`。
5. 服务端仍接受 `kind=today`，但自迁移 `0109_retire_ad_today` 起只写 `plugin.ad_raw_log`，不再写结构化表，见 `tts_erp_v2/plugin/ads/repository.py:411-450`。
6. 商品事实写 `plugin.ad_daily`，自然键为 `(seller_id, advertiser_id, endpoint, campaign_id, product_id, day)`，原始响应同事务写 `plugin.ad_raw_log`，见 `tts_erp_v2/plugin/ads/repository.py:317-408`。
7. 驾驶舱、SPU 盈利、店铺对比和广告日明细当前都只读 `ad_daily`，例如 `tts_erp_v2/analytics/spu_profitability/_sql.py:25-74`、`tts_erp_v2/analytics/cockpit.py:119-132`、`tts_erp_v2/api/v2/ad_daily.py:38-67`。

### 1.2 现有可复用能力

- `createCollectionRequestBody()` 已封装商品明细的日期、计划、排序和分页参数，见 `plugins/ads-data-sync/src/core/tiktok-endpoints.ts:128-155`。
- 商品采集已经会把一个计划的全部页合并后再上传；任一页失败不会上传部分结果，见 `plugins/ads-data-sync/entrypoints/background.ts:1605-1607`、`:1720-1729`。
- v4 dump 的结构化 `rows`、原始请求响应归档和 2 MiB 限制均可复用。
- `kind=today` 已在现有 API 和 raw log CHECK 约束中保留，见 `tts_erp_v2/api/v2/analytics.py:557-581`、`tts_erp_v2/db/models/plugin.py:558-607`。重新启用结构化写入不需要升协议版本。
- `campaignSnapshot` 已使用观察时间防止旧状态覆盖新状态，可复用其设计思想，见 `tts_erp_v2/plugin/ads/campaign_status.py:146-167`。
- `ad_daily` 已有 Coverage、SPU ROI、驾驶舱和投放链接所需索引，见 `tts_erp_v2/db/models/plugin.py:486-534`、`alembic/versions/0051_spu_roi_query_indexes.py:21-32`、`alembic/versions/0103_perf_query_indexes.py:130-145`。

### 1.3 当前写入的真实边界

- `ad_daily` 当前是自然键 upsert，本身允许 TikTok 延迟归因后的历史校准，并不是只读不可变表。
- 当前冲突更新没有比较快照时间，旧响应可能覆盖新响应。
- `created_at` 只在首次插入时写入，冲突时仅更新 `updated_at`，不足以表达最新源观察时间。
- `requestId` 只用于追踪，`ad_raw_log` 没有请求唯一约束；重复上传会追加 raw log。
- 历史 `ad_today → ad_daily` 固化任务曾因跨天迟到数据被禁用，表也已于 2026-12-12 删除。不能恢复“定时复制后删除实时表”的旧机制，见 `alembic/versions/0109_retire_ad_today.py:7-25`。

## 2. 真实接口只读验证

### 2.1 验证方法

通过 `ziniao-cli page exec` 复用当前广告页的现有登录态，仅调用下列报表读取 POST 接口。这里的 POST 是查询语义，不涉及店铺配置写入。

验证日期为店铺当地 `2026-12-13`：

```text
start_time = '2026-12-13'
end_time   = '2026-12-13'
```

### 2.2 计划列表 `post_campaign_list_v2`

请求路径：

```text
/oec_ads/shopping/v1/oec/stat/post_campaign_list_v2
  ?aadvid=<advertiser>&oec_seller_id=<seller>
```

核心请求体：

```json
{
  "query_list": [
    "campaign_id",
    "mixed_real_cost",
    "onsite_roi2_shopping_sku",
    "onsite_roi2_shopping_value"
  ],
  "dims": ["campaign_id"],
  "start_time": "2026-12-13",
  "end_time": "2026-12-13",
  "page": 1,
  "page_size": 1000
}
```

> T+0 实际请求与上方示例一致（body 顶层不加任何过滤，全量拉取）。此前曾实测过 `filters:[{field:'opt_status',filter_type:0,in_field_values:['1']}]` 过滤（347 行 / 全量 349），2026-12-14 二次决策已撤销，详见 2.6。

实测响应：

- HTTP 200、`code=0`。
- 行位于 `data.table_v2`，每行是 `{name,data}` 单元格数组。
- 分页位于 `data.pagination`，含 `page/page_count/total_count`。
- 列表可直接返回计划级当天消耗、订单和 GMV，因此能在商品明细前过滤零活动计划。

### 2.3 商品明细 `post_product_list`

请求路径：

```text
/oec_ads/shopping/v1/oec/stat/post_product_list
  ?aadvid=<advertiser>&oec_seller_id=<seller>
```

T+0 最小请求体示例：

```json
{
  "query_list": [
    "product_id",
    "mixed_real_cost",
    "onsite_roi2_shopping_sku",
    "onsite_roi2_shopping_value"
  ],
  "start_time": "2026-12-13",
  "end_time": "2026-12-13",
  "order_field": "onsite_roi2_shopping_value",
  "order_type": 1,
  "page": 1,
  "campaign_id": "<campaign-id>",
  "page_size": 1000
}
```

实测响应：

- HTTP 200、`code=0`。
- 行位于 `data.table`，分页同样包含 `page/page_count/total_count`。
- 即使把 `campaign_id` 放进 `query_list`，商品行仍未返回该字段；落库必须使用 dump 外层的 `campaignId`。
- `product_id` 是自然键的必要部分；指标为十进制字符串，继续复用 `normalize_ad_metrics()`。

### 2.4 分页实测结果

同一匿名化店铺样本（2026-12-13 基线，分页上限更新见 2.6）：

| 请求 | `page_size=10` | `page_size=100` | `page_size=500` | 效果 |
| --- | ---: | ---: | ---: | --- |
| 今天计划列表，349 个计划 | 35 页 | 4 页 | **1 页** | 采用 500 后请求数最少 |
| 一个活动计划的商品明细，111 行 | 12 页 | 2 页 | **1 页** | 采用 500 后请求数最少 |

完整读取计划列表后：

- 当天报表范围共返回 349 个计划。
- 只有 1 个计划的消耗、订单、GMV 至少一项非零。
- 该计划商品明细为 111 行。
- 本样本一轮 T+0 列表请求为 **1 次（`page_size=500`）**，明细按需发起。

`start_time=end_time=今天` 返回的是“今天报表范围内的计划”，不是“今天新建的计划”。样本包含更早创建的计划。只查今天能限制日期范围，但并不保证计划数量很少。

### 2.5 仍需验证的接口边界

- `page_size=500` 已在本店两个核心接口验证成功并被插件采用（2026-12-14，见 2.6）；1000 / 2000 也被服务端接受，单店数据量增长后的稳定性仍需灰度验证。
- 商品按实时指标排序，分页期间数值变化可能造成行漂移。必须检查跨页 `product_id` 重复、`page_count/total_count` 变化和最终行数；异常时整计划重抓，不上传部分结果。
- 零活动过滤应在更多店铺对照 T-1 全量结果验证。`NULL`、空字符串或缺失指标必须视为未知并继续查明细，不能当作零跳过。
- 本轮没有分析或调用任何广告设置接口。

### 2.6 分页与过滤实测（2026-12-14）

2026-12-14 使用 `ziniao-cli` 在生产 6 店对同一组接口复测（方法与 2.1 相同，仅只读 POST）。基线店铺当天报表范围内共 349 个 campaign。

#### page_size 上限

| 接口 | `page_size` | 实测结果 |
| --- | --- | --- |
| `post_campaign_list_v2` | 500 / 1000 / 2000 | 服务端均接受；500 时 349 行单页返回（`pageCount=1`） |
| `post_product_list`（带 `campaign_id`） | 500 / 1000 | 接受；total 124 行单页返回（100 时为 2 页） |

两个接口的 `page_size=500` 均可把多页压缩为 1 页：T-1 discovery 的计划列表从 35 页（`page_size=10` 基线推算）降到 1 页，T+0 轮询的列表请求量从 4 页（`page_size=100`）降到 1 页。

#### `opt_status` 服务端过滤：曾被短暂启用后撤销

body 顶层支持 `filters:[{field,filter_type,in_field_values}]`：

- 正确的“开启中”过滤字段是 `opt_status`（`filter_type=0`）：`in_field_values=["1"]` 返回 347 行，`["0"]` 返回 2 行。
- **坑**：显示列名 `campaign_opt_status` 不是合法过滤字段——用它过滤会被服务端**静默忽略**，任何值都返回全量 349 行，且不报错。排查时曾误用该字段，浪费了一轮验证。
- `campaign_status`（投放状态枚举：`campaign_delivery_ok` / `campaign_disable` / `roi2_mutex_exclusive_product` / `tts_product_unavailable` / `campaign_delete`）也可过滤，且呈时间窗感知：历史窗口的过滤结果与窗口内实际投放一致。

#### `opt_status` 过滤的完整性代价

`opt_status` 按**当前**开关状态过滤，没有时间窗感知。实测某 campaign 当前 `opt_status=0`（已关停），但 2026-12-11 / 12 / 13 每天有消耗 97.98 / 19.60 / 13.93；用 `opt_status=["1"]` 过滤后，这三天的结果中该计划**全部消失**。

也就是说，“当天开着产生消耗、之后被关停”的广告，会在其关停后的下一次轮询中从过滤视图里消失。只要 T-1 不沿用同样的过滤，历史窗口数据就不缺失：被关停计划在「关停时刻 → 下一次轮询」之间的尾部消耗当天 T+0 漏采，由次日 T-1 全量校准兜底。

官方前端的做法佐证该过滤字段可行：Dashboard bundle 只把 `campaign_opt_status` 当显示列拉回前端自行筛选，服务端过滤仅用 `campaign_status: no_delete`——已删除广告不再产生消耗，官方才敢在服务端筛掉。

#### 最终决策（2026-12-14 二次决策）

- **T-1 discovery 不加过滤**：完整性优先，历史窗口零漏采风险（不变）。
- **T+0 轮询同样恢复全量、不加状态过滤**：`opt_status` 按**当前**开关状态过滤，会漏采“当天有消耗、之后被关停”的广告的尾部消耗（见上文完整性代价）；该过滤曾被短暂启用，同日经用户决策撤销，完整性优先于请求量优化。
- **采集参数**：轮询周期 60 分钟；两接口 `page_size=500` 单页拉全（campaign 349 行、product 124 行均已验证）。关停广告不再产生新消耗，其尾部消耗由后续轮次与次日 T-1 全量校准持续覆盖。

备注：仅当单店 campaign 量增长到 500+ 才需要重新评估分页与过滤策略；届时数学完备的组合是“开启 1 页 + 关闭辅查 1 页”两类并集 = 全量（当前关停仅 2 个，辅查开销可忽略）。

#### legacy GET 端点已废弃

`GET /oec_ads/shopping/v1/oec/stat/post_campaign_list`（无 `_v2`）实测已整体 404（“Not Found”，连 `page_size=100` 基线请求也 404），上游已下线。插件代码中 legacy GET 分支的传参行为保持不变（防御性）；其它文档如引用该端点应标注已废弃（dump 载荷中的 `endpoint` 字符串值不受影响，见 `docs/api/dumps-data-contract.md`）。


## 3. 后端总体设计

```text
每小时插件 T+0
  1. post_campaign_list_v2：今天、page_size=500、计划级指标、全部列表页、全量（不加状态过滤）
  2. 过滤(插件本地)：本轮非零/未知 + 上一周期有活动 + 已有当日事实
  3. post_product_list：今天、page_size=500、逐计划全部明细页
  4. kind=today + snapshotId + campaignId + day + 完整 rows
                         │
                         ▼
          POST /v2/analytics/sync/dumps
          POST /v2/analytics/sync/today-runs
          POST /v2/analytics/sync/today-runs/{snapshotId}/complete
                         │
          快照状态 + 条件 upsert + raw，同事务
                         ▼
                plugin.ad_daily
        T+0 与 T-1 按自然键保存最新观察
                         │
       ad_sync_snapshots + ad_sync_runs
       计划快照边界       scope/day 完成心跳
                         │
                         ▼
       广告日明细 / SPU ROI / 驾驶舱 / 店铺对比
```

## 4. 写入 API 设计

### 4.1 复用现有端点

```text
POST /v2/analytics/sync/dumps
protocolVersion: 4
dump.kind: today
```

示例：

```json
{
  "protocolVersion": 4,
  "requestId": "<request-uuid>",
  "scope": {"sellerId": "<seller>", "advertiserId": "<advertiser>"},
  "dump": {
    "kind": "today",
    "endpoint": "/oec_ads/shopping/v1/oec/stat/post_product_list",
    "method": "POST",
    "snapshotId": "<collection-cycle-uuid>",
    "day": "2026-12-13",
    "campaignId": "<campaign-id>",
    "chunkIndex": 1,
    "chunkCount": 1,
    "rows": [],
    "request": {"url": "<source-url>", "body": {}},
    "response": {"status": 200, "body": {}},
    "createdAt": "<actual-capture-time-with-timezone>"
  }
}
```

规则：

- `snapshotId` 在 `today` 分支必填，标识一轮采集；同一轮多个计划可以共用一个 ID，状态键仍包含计划。旧版显式 `source='tiktok-shop-data-sync'` 且无 `snapshotId` 的 `today` 请求保留原兼容行为，只归档 raw log，不写 `ad_daily`。`daily` 优先使用显式 `snapshotId`，其次使用有效 `requestId`；两者都缺失时，以“状态键 + observed_at + payload_hash”生成确定性 legacy ID。
- `day` 为单日期，请求体 `start_time/end_time` 必须都等于 `day`，防止把区间聚合写成单日。
- `createdAt` 是实际源观察时间，写入时映射为 `observed_at`；重试保持 `snapshotId/createdAt/requestId` 和正文不变。
- `campaignId` 是计划归属的权威字段，商品行提供 `product_id` 和指标。
- 每份 dump 必须包含该计划当天完整合并行。响应声明 `total_count` 时，服务端校验合并行数；`product_id` 重复、缺失或行数不符均返回 422，不能用部分结果覆盖完整快照。
- 单请求接近 2 MiB 时，插件在不改变源 `page_size=500` 的前提下，把已经完整采集的 rows 切成 `chunkIndex/chunkCount`。每个分片都小于上传上限；`chunkCount=1` 退化为普通单 dump。服务端收齐并校验全部分片后，才能推进该计划的快照状态。
- 分片键为 `(snapshotId,campaignId,day,chunkIndex)`，必须进入插件 Outbox 键，避免同计划的不同分片被 `already_enqueued` 合并。
- `today` 只支持商品级白名单 endpoint；计划操作日志不进入商品费用表。
- 商品指标继续复用 `normalize_ad_metrics()`，非法数值整批回滚。
- 快照状态、业务行和 raw log 在同一事务完成后才返回 2xx。

`GET /coverage` 继续只服务 daily。商品级 `SQL_COVERAGE_DAILY` 和 `SQL_COVERAGE_DAILY_COUNT` 都必须增加 `source_kind='daily'` 过滤，旧行默认值天然兼容；否则 T+0 的昨天行会让次日 T-1 被误判为已覆盖。campaign 变更日志 Coverage 保持现状。T+0 每小时必须重读，不按已有行或空结果跳过。

### 4.2 响应与发布能力识别

保留现有 `kind/rowCount/inserted/duplicates`，增加诊断字段：

```json
{
  "kind": "today",
  "storage": "plugin.ad_daily",
  "applied": true,
  "assembled": true,
  "snapshotId": "<collection-cycle-uuid>",
  "observedAt": "<actual-capture-time>"
}
```

`applied=false` 可表示相同快照重放或旧观察仅完成 raw 归档。未收齐分片使用 `storage='plugin.ad_sync_snapshot_parts'`、`assembled=false`；它表示该分片已经安全持久化，不表示计划快照已生效。完整组装后为 `storage='plugin.ad_daily'`、`assembled=true`。不同 `snapshotId` 的过期观察若仅归档 raw，无论单片或多片都返回 `storage='plugin.ad_raw_log'`、`assembled=false`、`applied=false`；旧轮次随即终止并由插件以新 `snapshotId` 重新采集。相同快照的合法重放仍返回完整快照回执，不能与过期观察混淆。HTTP 2xx 只表示响应中声明的持久化已完成，不作为另一套业务状态通道。

新插件应识别 `snapshotId` 以及允许的 `storage` 后再启用 T+0。旧服务端会对 `today` 返回 2xx 但只写 raw log，不能被误认为实时指标已进入报表。**T+0 交付器必须在 ack 前解析并校验这些能力字段；缺失或不匹配时保留 Outbox 条目并停止 T+0 启用。** 未组装分片可以按分片 ack，但轮次 complete 仍必须等待计划完整组装。现有 daily 的“2xx 即 ack”行为可以保持不变。

### 4.3 scope/day 轮次 API

仅靠 campaign dump 无法表达“完整列表成功，但所有计划都是零活动，所以没有任何商品 dump”。增加两个 ERP 内部采集端点，权限沿用 `readwrite + seller/advertiser scope`：

```text
POST /v2/analytics/sync/today-runs
POST /v2/analytics/sync/today-runs/{snapshotId}/complete
```

启动轮次：

```json
{
  "protocolVersion": 4,
  "requestId": "<request-uuid>",
  "scope": {"sellerId": "<seller>", "advertiserId": "<advertiser>"},
  "run": {
    "snapshotId": "<collection-cycle-uuid>",
    "endpoint": "/oec_ads/shopping/v1/oec/stat/post_product_list",
    "day": "2026-12-13",
    "observedAt": "<latest-source-observation>",
    "listedCampaignCount": 349,
    "selectedCampaignIds": ["<campaign-id>"]
  }
}
```

规则：

- 完整计划列表读取、去重和过滤成功后才能启动轮次；`page_count/total_count` 必须在翻页期间保持一致，且 `len(uniqueCampaignIds) == total_count == listedCampaignCount`，否则整份列表重抓，不能用部分目录启动。`selectedCampaignIds` 是所有需要商品明细的计划，包含上一周期有活动或本地已有当日事实的计划。
- 相同 `snapshotId` 的启动重放必须保持正文一致；冲突返回 422。
- 每个选中的计划仍通过 `/dumps` 上传完整商品快照。服务端根据 `ad_sync_snapshots` 检查这些计划是否均已收到同一 `snapshotId` 的有效 dump。
- 全部选中计划完成后才能调用 complete。complete 写入轮次完成记录后才返回 2xx；缺计划返回 `RUN_INCOMPLETE`，不能伪造完成。
- `selectedCampaignIds=[]` 是合法的全零活动轮次，可以立即 complete，不需要任何商品 dump。
- complete 携带本轮最新源 `observedAt`。业务新鲜度按已完成轮次中的最大 `observed_at` 判断；`completed_at` 只记录该轮实际完成时间。旧轮次重放和迟到完成不能把数据新鲜度倒退。
- 轮次只表示本轮采集完整，不进入 daily Coverage，也不代表 TikTok 数据已经最终固化。

## 5. 数据库设计

### 5.1 扩展 `plugin.ad_daily`

增加三个字段：

```sql
ALTER TABLE plugin.ad_daily
    ADD COLUMN observed_at TIMESTAMPTZ,
    ADD COLUMN source_kind TEXT NOT NULL DEFAULT 'daily',
    ADD COLUMN snapshot_id TEXT;
```

语义：

- `observed_at`：源响应实际采集时间。旧行允许 NULL，读取和条件更新用 `COALESCE(observed_at, created_at)` 兼容。
- `source_kind`：最近一次非空指标观察的来源 `daily` 或 `today`；旧行默认 `daily`。包含空快照的最新来源以状态表 `last_kind` 为准。
- `snapshot_id`：最近一次生效的非空指标快照，供追踪与重放判断。
- `created_at` 保留首次插入语义，`updated_at` 只在较新且实际生效的写入时更新。
- 唯一键和现有全部索引保持不变，无需增加另一套广告事实索引。

可为 `source_kind` 增加 CHECK；对既有大表按仓库惯例使用 `NOT VALID` 和独立验证步骤，避免在部署事务中扫描全表。

### 5.2 新增 `plugin.ad_sync_snapshots`

```sql
CREATE TABLE plugin.ad_sync_snapshots (
    seller_id          TEXT NOT NULL,
    advertiser_id      TEXT NOT NULL,
    endpoint           TEXT NOT NULL,
    campaign_id        TEXT NOT NULL,
    day                DATE NOT NULL,

    last_kind          TEXT NOT NULL,
    last_snapshot_id   TEXT NOT NULL,
    last_request_id    TEXT,
    observed_at        TIMESTAMPTZ NOT NULL,
    received_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_replay_at     TIMESTAMPTZ,
    row_count          INTEGER NOT NULL,
    payload_hash       TEXT NOT NULL,

    CONSTRAINT pk_ad_sync_snapshots PRIMARY KEY (
        seller_id, advertiser_id, endpoint, campaign_id, day
    )
);

CREATE INDEX ix_ad_sync_snapshots_seller_received
ON plugin.ad_sync_snapshots (seller_id, received_at DESC);
```

职责：

- 每个计划、接口、日期只保存最新接收边界，不保存商品行。
- `payload_hash` 由服务端对按 `product_id` 排序并规范化数值后的完整 rows 计算，用于识别重放并避免重复指标写入。
- 完整空快照也推进 `observed_at/received_at`，因此心跳不依赖是否有商品行。
- `last_kind` 表示最新生效来源是 `daily` 还是 `today`，包括空快照。
- `received_at` 只随被接受的新观察推进；`last_replay_at` 仅记录相同旧快照的传输活动，不能用于数据新鲜度。
- 单计划诊断同时读取 `observed_at` 和 `received_at`；scope/day 的业务新鲜度以 completed 轮次为准，不能只看某一个 campaign 行。

### 5.3 新增 `plugin.ad_sync_runs`

```sql
CREATE TABLE plugin.ad_sync_runs (
    snapshot_id           TEXT PRIMARY KEY,
    seller_id             TEXT NOT NULL,
    advertiser_id         TEXT NOT NULL,
    endpoint              TEXT NOT NULL,
    day                   DATE NOT NULL,
    started_observed_at   TIMESTAMPTZ NOT NULL,
    observed_at           TIMESTAMPTZ NOT NULL,
    listed_campaign_count INTEGER NOT NULL,
    selected_campaign_ids JSONB NOT NULL,
    started_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at          TIMESTAMPTZ,
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX ix_ad_sync_runs_scope_day_observed
ON plugin.ad_sync_runs (
    seller_id, advertiser_id, endpoint, day, observed_at DESC
)
WHERE completed_at IS NOT NULL;
```

每轮仅增加一条很小的元数据记录。`started_observed_at` 保存不可变的启动观察，确保 complete 后原始 start 仍可幂等重放；`observed_at` 保存最新源观察时间，`completed_at` 是服务端确认全部选中计划已完成的时间；`updated_at` 只作诊断。报表新鲜度按 completed 轮次中的最大 `observed_at` 查询，零选中计划也能完成并推进心跳，迟到旧轮次不会覆盖新观察。

### 5.4 新增 `plugin.ad_sync_snapshot_parts`

```sql
CREATE TABLE plugin.ad_sync_snapshot_parts (
    snapshot_id   TEXT NOT NULL,
    seller_id     TEXT NOT NULL,
    advertiser_id TEXT NOT NULL,
    endpoint      TEXT NOT NULL,
    campaign_id   TEXT NOT NULL,
    day           DATE NOT NULL,
    chunk_index   INTEGER NOT NULL,
    chunk_count   INTEGER NOT NULL,
    observed_at   TIMESTAMPTZ NOT NULL,
    request_id    TEXT,
    payload_hash  TEXT NOT NULL,
    total_count   INTEGER,
    rows          JSONB NOT NULL,
    received_at   TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT pk_ad_sync_snapshot_parts PRIMARY KEY (
        snapshot_id, seller_id, advertiser_id, endpoint,
        campaign_id, day, chunk_index
    )
);
```

这是快照分片的暂存与重放证据区，不是报表事实源：

- 每个分片与 raw log 同事务入库；相同分片重放必须具有相同 hash。
- 同一计划快照的 `chunkCount/observedAt/total_count` 必须一致（`total_count` 缺失也视为一种声明），分片序号必须恰好覆盖 `1..chunkCount`。
- 收齐后合并 rows，按 `product_id` 检查跨分片重复、缺失和总数，再计算完整 `payload_hash`。
- 组装、条件 upsert `ad_daily` 和推进 `ad_sync_snapshots` 在同一事务完成；raw log 已保留每片原文。最近已组装分片继续保留用于末片响应丢失后的幂等重放，较新快照生效后再清理被取代的旧分片，避免按小时无限累积。
- 未收齐时不推进计划快照状态，轮次 complete 因此不能通过。新 cycle 的完整快照生效后，旧 cycle 的迟到分片不能覆盖它。

### 5.5 条件 upsert

`daily` 与 `today` 共用同一条件，防止迟到的任一路径覆盖更新观察：

```sql
INSERT INTO plugin.ad_daily (
    seller_id, advertiser_id, endpoint, campaign_id, product_id, day,
    mixed_real_cost, onsite_roi2_shopping_sku, onsite_roi2_shopping_value,
    onsite_mixed_real_roi2_shopping, metrics_extra,
    observed_at, source_kind, snapshot_id, created_at
) VALUES (
    :seller_id, :advertiser_id, :endpoint, :campaign_id, :product_id, :day,
    :mixed_real_cost, :onsite_roi2_shopping_sku, :onsite_roi2_shopping_value,
    :onsite_mixed_real_roi2_shopping, CAST(:metrics_extra AS JSONB),
    :observed_at, :source_kind, :snapshot_id, :created_at
)
ON CONFLICT ON CONSTRAINT uq_ad_daily DO UPDATE SET
    mixed_real_cost = EXCLUDED.mixed_real_cost,
    onsite_roi2_shopping_sku = EXCLUDED.onsite_roi2_shopping_sku,
    onsite_roi2_shopping_value = EXCLUDED.onsite_roi2_shopping_value,
    onsite_mixed_real_roi2_shopping = EXCLUDED.onsite_mixed_real_roi2_shopping,
    metrics_extra = EXCLUDED.metrics_extra,
    observed_at = EXCLUDED.observed_at,
    source_kind = EXCLUDED.source_kind,
    snapshot_id = EXCLUDED.snapshot_id,
    updated_at = now()
WHERE COALESCE(plugin.ad_daily.observed_at, plugin.ad_daily.created_at)
      < EXCLUDED.observed_at;
```

数据量放大后，将当前逐行 SQL 往返改成 `executemany` 或单条集合式批量 upsert；数值校验仍在写入前统一执行。

## 6. 快照事务与合并语义

### 6.1 单 dump 事务顺序

1. 校验源响应成功、结构完整、日期和行数一致。
2. 多分片 dump 先写入 `ad_sync_snapshot_parts`；只有序号完整覆盖 `1..chunkCount` 才继续组装，未收齐的 dump 成功入暂存后即可 2xx，但不能完成计划或轮次。
3. 对完整 rows 按 `product_id` 排序并规范化数值，计算 `payload_hash`；所有被接受的 dump 都保留 raw log，后续分支只决定是否推进快照状态和业务行。
4. 锁定或条件 upsert 对应 `ad_sync_snapshots` 状态键。
5. 相同 `snapshotId + payload_hash`：视为重放，只更新 `last_replay_at`，不重复改写业务行；`observed_at/received_at` 均不变，因此旧数据不会因反复重传而伪装成新数据或新接收。
6. 相同 `snapshotId` 但完整 hash 不同：返回 422 `SNAPSHOT_CONFLICT`，不能静默选择一份内容。
7. `observed_at` 不新于已接收边界：仅归档 raw log，`applied=false`。
8. 不同 `snapshotId` 且 `observed_at` 更新、但 `payload_hash` 相同：推进状态，只更新业务行的 `observed_at/source_kind/snapshot_id` 元数据，无需重复改写指标值。
9. 包含新指标的新快照：推进状态表，按自然键条件 upsert 商品行。
10. 完整空快照：推进状态表，不伪造零指标商品行；已有日累计事实保持不变。
11. 组装、业务行、快照状态、轮次状态及 raw log 按各自事务边界提交后才返回 2xx；任何必要写入失败则回滚并返回可重试错误。

### 6.2 T+0 与 T-1 如何合并

合并发生在写入层：

```text
自然键 = seller + advertiser + endpoint + campaign + product + day
生效值 = 该自然键上 observed_at 最新的完整指标观察
```

- 同一轮内重放不会重复计算。
- 下一轮替换上一轮，不会把两个快照相加。
- T-1 次日校准通常拥有更晚的 `observed_at`，到达后替换 T+0，`source_kind` 变为 `daily`。
- 迟到的旧 T+0 不能覆盖已完成的 T-1。
- 跨日不需要复制或删除实时表，避免历史固化任务曾出现的迟到数据截断问题。

### 6.3 报表计算

- 可加字段：`mixed_real_cost`、`onsite_roi2_shopping_sku`、`onsite_roi2_shopping_value`。
- 不可加字段：ROI、商品状态、计划状态、快照时间。
- ROI 在后端合并后计算：

```text
weighted_roi = SUM(onsite_roi2_shopping_value) / SUM(mixed_real_cost)
```

净利润、汇率和费用继续由 SPU 盈利引擎统一负责，前端只展示后端结果。

### 6.4 空结果和商品缺席

- 空快照表示一次成功观察，只推进快照状态。
- 新快照未出现某商品时，保留已有日累计事实，不删除、不清零。商品从后续列表消失不等于它早前的消耗应被抹掉。
- 不根据单个响应页缺席推断商品或计划被移除。
- 如未来需要“当前商品集合”视图，应另建读模型，不能改写日累计广告事实。

## 7. 读路径与新鲜度

现有查询继续读 `ad_daily`，无需修改事实 SQL：

- `GET /v2/reporting/ad-daily`
- SPU ROI 窗口和逐日事实
- 驾驶舱现算与预聚合
- 店铺经营对比
- 广告数据窗口

增强项：

- 广告日明细可返回 `sourceKind/snapshotId/observedAt/isProvisional`；来源和是否临时值以快照状态为准，因此空快照也不会让来源判断倒退。
- 数据陈旧度按已完成 `ad_sync_runs` 中的最大 `observed_at` 判断，轮次接收完成时间看对应的 `completed_at`。空快照、零选中计划和相同内容的新观察都能完成轮次并推进数据时间；相同旧快照重放只更新 campaign 状态的 `last_replay_at`。
- 为广告消耗设置独立的约 2 小时数据 stale 阈值，不把共享的其他数据源阈值一起改小。campaign 状态的 `received_at` 用于单计划诊断，不能替代 scope/day 轮次完成记录。
- daily Coverage 仍按 T-1 工作；T+0 不表示历史已经固化。
- `campaignSnapshot` 与 `plugin.ad_campaigns` 继续独立，不与费用合并。
- raw log 不参与业务汇总。

现有 BI 预聚合每 10 分钟重算最近 30 天且已经包含今天，见 `tts_erp_v2/analytics/bi_preagg.py:119-126`。T+0 写入不逐 dump 触发利润重算；即时查询立即可见，预聚合最多增加一个运行周期的延迟。

## 8. 插件侧必要配合

`ads-data-sync` 0.1.267 起，`todayMetrics` 在 §2.3 调研时的商品字段基础上增加 `product_status` 和 `onsite_mixed_real_roi2_shopping`。`post_product_list` 的 `query_list` 包含 `product_id`、`product_status`、`mixed_real_cost`、`onsite_roi2_shopping_sku`、`onsite_roi2_shopping_value` 和 `onsite_mixed_real_roi2_shopping`。商品状态用于判定投放链接，源 ROI 用于日明细核对。计划选取规则不变，汇总 ROI 仍按 §6.3 计算。

小时轮次合并请求当天 V2 计划列表中的状态、名称、起止时间和活动指标。逐页按 `campaignSnapshot` 上报，复用同一批完整响应筛选需查商品的计划。商品状态与源 ROI 仅随商品 `today` 快照上报。其余时段保留每 10 分钟的状态同步。独立 V2 POST 状态查询新轮次优先用 500 条一页。大页不兼容时新轮次可退回 10 条；已有分页检查点按原大小恢复，待确认的页仍重放原报文。存在待重放页或上游不支持合并字段时可回退到独立查询，两个确认流程互不替代。

1. 新增独立 `todayMetrics` 60 分钟流水线，与 T-1 full/local 和 10 分钟状态快照分开。
2. 每轮固定一个 `shopToday`，列表和全部明细均使用 `start_time=end_time=shopToday`。
3. 列表使用 `page_size=500`、计划级指标，全量拉取、不加状态过滤；列表全部成功后才查明细。翻页期间校验 `page_count/total_count` 稳定，并要求去重计划数等于 `total_count`，否则整份列表重抓。
4. 本轮指标非零或未知的计划必须查询商品明细；**上一周期非零/未知、或本地已知当日已有事实的计划，即使本轮列表归零也必须继续查询**，避免旧非零值被跳过。只有无历史当日事实的零活动计划才可跳过。明细使用 `page_size=500`，每计划全页成功后才上传。
5. 设置独立预算：最大列表页数、每计划最大明细页数、每轮最大请求数。超预算标记本轮不完整，不能把部分结果当完整快照。
6. 跨页按 `campaign_id + product_id` 去重并检查分页总数；漂移时整计划重抓。
7. T+0 不读写 daily Coverage，也不复用历史 `emptyUnits`。
8. **扩展现有 Outbox 键**：当前键只有 `(baseUrl,seller,advertiser,endpoint,campaign,day)`，见 `plugins/ads-data-sync/src/extension/operational-repository.ts:211-224`。必须加入 `stream/kind` 或建立独立 T+0 键空间，否则跨日时 T+0 的昨天数据会与 T-1 同日数据碰撞。
9. 通过 IndexedDB schema 升级把存量条目按 `stream='daily'` 重建键，同时保留原 `seq/wireBody`；只改计键函数会让旧正文无法命中。
10. 采用独立 T+0 Outbox，或按 stream 分流并优先交付 T+0，避免它排在大量 T-1 正文后饿死。每个 stream 内仍保持 seq FIFO；同键旧正文尚未 2xx 时先重放旧正文，重试保持 `snapshotId/requestId/createdAt` 不变。
11. T+0 在 ack 前校验 `storage/snapshotId` 能力字段，不能沿用不解析响应体的直接 ack。
12. 保留现有全局 500ms 启动间隔和 8 在途限制，并为不同店铺的每小时任务加少量错峰，避免整点请求集中。
13. T+0 第一版只覆盖 `post_product_list`；变更日志和计划状态保持各自现有语义。

### 8.1 自身逻辑场景覆盖

| 场景 | 完整性处理 |
| --- | --- |
| A 关闭后重新开启并开始消耗 | 全量列表不按状态过滤，关停广告不再产生新消耗、其尾部消耗由后续轮次与次日 T-1 持续覆盖；重新开启并开始消耗后，下一轮立即出现在列表中，指标非零后读取完整商品明细，得到当天累计值 |
| D 当天新建后开始消耗 | 不依赖 T-1 计划集合；下一轮今天列表发现 D 后读取完整明细，新建后的早期消耗仍包含在当天累计值中 |
| 上一轮有指标，本轮列表归零 | 上一周期有活动或本地已有当日事实的计划仍强制查明细，不被零活动过滤跳过 |
| 全部计划本轮零活动 | `selectedCampaignIds=[]` 直接完成 scope/day 轮次，不伪造商品行，也不显示为未同步 |
| 计划中新增商品 | 商品明细全分页重新读取，新 `product_id` 按自然键新增，不影响已有商品 |
| 商品从后续明细缺席 | 保留当天累计事实，不按缺席删除或清零 |
| 计划或商品分页漂移 | 列表去重数必须等于 `total_count`；商品跨页去重并核对总数，异常时整份重抓 |
| 单计划超过 2 MiB | 完整采集后分片上传，收齐、去重并组装成功才推进快照；缺片不能完成轮次 |
| 跨店铺零点 | 一轮固定 `shopToday`；T+0/T-1 Outbox 分流，daily Coverage 只认 `source_kind='daily'` |
| 重试、乱序和旧快照 | 分片及完整 hash 识别重放，`observed_at` 防止旧观察回写；重放不刷新数据新鲜度 |
| Worker 重启 | 持久化分片、Outbox、计划快照和轮次状态可继续；未收齐或未交付完成不能标记 complete |

## 9. 性能评估

### 9.1 请求量

本店样本一轮为 2 次只读请求（1 次列表页 + 1 次明细页），每小时一轮、约 48 次/天。通用计算：

```text
列表页数 = ceil(当天报表计划数 / 500)
明细页数 = Σ ceil(需查询计划的商品行数 / 500)
```

T-1 与 T+0 均执行全量列表、不做状态过滤；单店计划数达到 500+ 之前，列表固定 1 页；此阈值上的分页与过滤再评估方案见 2.6。

### 9.2 数据库与读性能

- 同一业务键只保留最新行，不产生 24 倍轮次快照膨胀。
- 复用现有唯一约束、SPU ROI 和驾驶舱索引，不增加读侧 join、anti-join 或 JSONB 解析。
- `payload_hash` 识别重放并避免重复指标写入；不同新观察只更新必要的快照元数据，批量 upsert 减少数据库往返。
- 写入后不立即触发全店 30 天预聚合，避免写放大。
- 当前项目已有全店盈利查询约数秒的性能记录，因此不新增逐报表合并逻辑，见 `docs/testing/cockpit-projection-performance-2026-12-07.md:36-37`、`:95-106`。

### 9.3 原始日志

`ad_raw_log(kind='today')` 会按小时增长，粗略上限为：

```text
24 × 店铺数 × 有活动计划数 × 启用 endpoint 数 / 天
```

现有冷归档每 30 分钟运行、默认每轮最多 500 条、热窗口 14 天，见 `docs/ops/raw-cold-archive.md:73-101`。上线前需按真实店铺数核对归档吞吐和热库容量；业务查询不依赖 raw 行。

## 10. 发布顺序与验收

### 10.1 推荐顺序

1. 后端迁移：扩展 `ad_daily`，新建快照状态表、轮次表和分片暂存表，并给商品 daily Coverage 增加 `source_kind='daily'` 过滤。
2. 后端写入：快照事务、分片组装、条件 upsert、批量写入、轮次 start/complete 和 raw 同事务归档。
3. 广告日明细来源字段与基于 completed 轮次的独立新鲜度读取。
4. 发布后端。
5. 插件增加 T+0 独立流水线、Outbox 存量键迁移与 stream 优先级、分页预算；识别新响应能力后启用。
6. 单店灰度，对照次日 T-1 结果，再扩大店铺范围。

后端必须先于插件发布。文档同步时需更新 `docs/api/dumps-data-contract.md` 中“today 仅归档”的现行说明，并清理同文档仍残留的旧结构化描述。

### 10.2 必测场景

- 同一快照重复上传：不重写业务行，raw 可追踪重试，`observed_at/received_at` 不被人为刷新。
- 相同 `snapshotId` 不同内容：422 冲突。
- 旧 `createdAt` 晚到：不覆盖新快照。
- 连续两轮指标增长：只显示最新值，不累加两轮快照。
- 今天 T+0 + 历史 T-1：跨窗口消耗、订单、GMV 正确相加，ROI 由总和重算。
- T-1 到达后替换 T+0；迟到的旧 T+0 不回写；商品 Coverage 只计 `source_kind='daily'`，次日校准不被 T+0 跳过。
- 完整空快照推进计划状态；全部零活动时以空选中集合完成 scope/day 轮次并推进业务新鲜度。
- 上一周期有活动的计划本轮归零时仍查明细；无当日事实的零活动计划才跳过。
- 计划列表跨页重复、页数漂移或去重数与 `total_count` 不符时不启动轮次；商品明细跨页重复、总页数变化或部分请求失败时不上传该计划。
- 超过 2 MiB 的计划自动分片：乱序到达、分片重放、缺片、重复片、跨片 product_id 冲突均未收齐不完成；全部收齐后只生成一份完整快照；组装成功后末片响应丢失时，重放任一分片仍返回可确认的完整快照，不重新采集。
- 不同 `snapshotId` 的过期观察无论单片或多片都终止旧轮次；相同快照重放不被误判为过期。
- `NULL` 与真实 `0` 的区分；指标未知计划不能被零活动过滤跳过。
- 跨日 Outbox：T+0 与 T-1 同 campaign/day 不互相阻塞；存量键迁移保留 `seq/wireBody`，大量 T-1 不会饿死 T+0。
- 旧后端 2xx 缺少能力字段时不 ack T+0；2 MiB 上传上限、429、500。
- 对现有核心广告查询执行 `EXPLAIN (ANALYZE, BUFFERS)`，确认执行计划未因新增字段退化。

## 11. 方案取舍

| 方案 | 结论 | 原因 |
| --- | --- | --- |
| T+0 / T-1 同写 `ad_daily` | **采用** | 写入层自然键合并，现有索引、API、公式和预聚合全部复用 |
| 恢复独立 `ad_today` | 不采用 | 多处 UNION/去重、跨天固化和索引翻倍，旧机制还有迟到数据截断史 |
| 新增 `ad_intraday` + 合并视图 | 不采用 | 能隔离临时事实，但增加所有读路径的合并与反连接成本 |
| 查询时解析 `ad_raw_log` | 不采用 | JSONB 扫描和最新版本选择昂贵，违背字段化写入方向 |
| 每轮整表 delete/reinsert | 不采用 | 写入放大且会误删当天累计事实 |
| 新建独立 T+0 上传协议 | 不采用 | 现有 v4 已保留 `kind=today` |
| 每轮对所有计划查明细 | 作为完整回退 | 完整但请求量大；零活动过滤需 T-1 兜底和持续对账 |
| 每次写入立即重算 BI | 不采用 | 会造成写放大；沿用独立预聚合节奏并暴露快照时间 |

## 12. 上线前需要确认

- 在更多店铺验证 `page_size=500`、T+0 全量与 T-1 全量对照、分页漂移处理，并确定页预算默认值。计划状态服务端过滤的两个坑已确认并记录：`opt_status` 按“当前状态”过滤会漏采当天关停计划的尾部消耗（因此 T+0 已恢复全量）、`campaign_opt_status` 作过滤字段会被服务端静默忽略返回全量，依据见 2.6。
- 灰度对照 T+0 与次日 T-1 的计划级、商品级汇总，确认 T+0 全量与次日 T-1 校准没有系统性漏数。
- 核对 raw 冷归档吞吐和热库容量。
- 确认 BI 预聚合允许的最大额外展示延迟；T+0 采集周期是 60 分钟，预聚合与页面刷新还有各自调度延迟。
