# 妙手开放平台

> 本文档包含 tts-erp 项目中妙手开放平台的详细信息。
> 通用约束和边界规则见 `AGENTS.md`。

## 1. 概述

**平台名称**：妙手开放平台（apifox 标题）

**底层 endpoint**：`openapi.wanshifu.com`

**SDK 包位置**：`miaoshou/`（`MiaoshouClient` / `MiaoshouErpClient` + `miaoshou_signing.py`）

**规模**：38 出站 endpoint + 18 回调 payload

**运行方式**：进程内被 jobs 用，**不**单独起服务

## 2. 接入方式

**人类开发者操作**：申请 licenseId + companySecret 写 .env `MIAOSHOU_*`

**测试账号**：test-user.wanshifu.com

**agent 不代办**：接入申请是人类开发者操作，agent 不代办

## 3. 调度状态

**查看方式**：`tts_erp_v2/sync_worker/registry.py` 的 `JOBS` 注册表。

**说明**：当前可调度和可手动执行的任务以注册表为准；旧开关不能重新注册已退役任务。

## 4. 签名规范

**参考文档**：apifox doc-824327

**签名算法**：

```python
busData = base64(json.dumps(params, ensure_ascii=False))
sign = MD5(busData + companySecret).upper()
```

**envelope 格式**：

- licenseId
- companySecret
- sign
- busData
- timestamp（毫秒）

**锁定向量**：`tests/miaoshou/test_signing.py::test_build_sign_doc_824327_vector`

## 5. 包裹列表与详情

- Apifox：获取包裹详情 `api-457111980`；批量获取包裹列表 `api-457209915`。
- SDK：`MiaoshouErpClient.packages.get_info()` / `.search()`。
- 列表请求：`POST /open/v1/order/package/fetch/search_package_list`，必填
  `page` / `pageSize`；支持妙手创建/修改时间、订单号、店铺、平台、状态和顶层 tab 过滤。
- 详情请求：`POST /open/v1/order/package/fetch/get_package_info`，必填
  `opOrderPackageId`。
- 响应：列表为 `data.orderPackageList`，带 `total` / `page` / `pageSize`；详情为
  `data.orderPackageInfo`。两者共用订单、商品、赠品、物流和尾程物流字段结构。
- Schema 边界：妙手包裹域数据全部属于 `miaoshou` schema，不投影到
  `commerce` / `fulfillment` / 通用 `integration.raw_records`。迁移
  `0045_miaoshou_package_schema` 建立并维护：
  - `miaoshou.package_raw_records`：每次列表/详情原始 payload（不可变审计历史）；
  - `miaoshou.packages`：包裹最新归一化状态；
  - `miaoshou.package_items` / `miaoshou.package_gift_items`：普通商品与赠品；
  - `miaoshou.sync_cursors` / `miaoshou.sync_issues`：妙手自己的增量水位和数据问题。
- 商品数组是权威快照：明确返回空数组时，旧子项软标记为 `active=false` 并保留历史；字段或数组未返回时，
  不用 NULL/空值覆盖已知状态。
- 增量：`miaoshou.packages` 每 30 分钟运行，按 Miaoshou credential 独立保存最新
  `gmtOrderModified`，下次请求回退 5 分钟重叠以避免边界漏数；分页未达到上游 `total`
  时整次事务失败且不推进 cursor。调度层为 `miaoshou.*` 保留 1 个专用执行槽，
  避免被两个 TikTok 长任务同时阻塞；系统级同步任务对瞬时上游失败（含妙手通用
  `[code=fail]`）最多尝试两次，签名/参数等确定性错误不重试。
- `integration.sync_jobs` 只保留跨数据源统一的任务执行状态，不承载妙手业务 payload、cursor 或 issue。
- 单包修复：`sync_package_detail(session, op_order_package_id=...)` 调详情接口并复用相同的归一化逻辑；
  详情接口不单独定时全量调用，避免 N+1 请求。
- Apifox 同样展示可选 `timerToken` 和 `Cookie`，当前 HMAC ERP 客户端不依赖二者。

### 6.1 生产迁移一键命令

生产迁移由人工执行；脚本会先停 sync worker、备份所有受影响行、应用 0045、验证搬迁和定向清理、
立即补跑 package sync，再恢复 worker：

```bash
ALLOW_PROD_DESTRUCTIVE=1 bash scripts/oneoff_migrate_0045_miaoshou_package_schema.sh --confirm
```

备份默认写入 `$HOME/backups/tts_erp_manual/miaoshou_package_0045_*.jsonl.gz`，并生成带行数和 ID
清单的 `.meta.json`。脚本自身不会设置生产 destructive override；缺少环境变量或 `--confirm` 会拒绝执行。

## 6. 店铺目录同步（已退役）

2026-12-04 退役 `miaoshou.shops`：删除调度注册与专用实现，管理列表不再展示；
旧任务的触发、重新启用请求返回 404，历史 `enabled` 开关不能恢复执行。
现有 `procurement.procurement_accounts` 行、原始响应与执行历史保留，不新增数据库迁移。
共享 SDK 店铺接口及 `_common.resolve_miaoshou_context` / `ensure_procurement_account`
仍保留，其他妙手任务可自行创建或复用许可级采购账号，无需先运行店铺目录任务。
采购价维护、文件导入及盈利计算不受影响（采购价只取人工维护成本）。

## 7. 采购价同步（已退役）

`miaoshou.purchase_price_clean` 已退役：从调度注册、任务实现和测试中移除，
认证调用触发或重新启用返回 404。采购价唯一来源是
[采购价维护页面](../../prd/pages/manual-costs.md)和 `POST /v2/reporting/purchase-prices`
写入的 `procurement.manual_product_costs`（`valid_to IS NULL` 为当前有效）。
`miaoshou.purchase_prices` 和 `reporting.profit_forecast_purchase_versions` 仅保留历史数据，
不再参与任何定价。`miaoshou.purchase_order_raw_records` 作为历史原始报文保留，并被新采购单关联任务
复用作 raw 留证（见 §8），同样不参与定价。上述退役本身不删除历史数据、不新增数据库迁移。

此前任务每小时用现有妙手开放平台应用凭据调用采购记录列表；应用需具备
「包裹 → 采购记录 → 采购记录列表」权限，凭据由 `token_service` 加载，
配置入口与妙手包裹同步相同。停止的原因与下列接口核验记录保存备查。

### 7.1 开放 API 采购价核验

- [批量获取包裹列表](https://qrzmpphmpd.apifox.cn/492780556e0.md) 的
  `data.orderPackageList[].items[].originalPrice` 是平台商品原始售价，币种随包裹的
  `orderInfo.currency`。2026-11-11 用现有签名凭据实测，TikTok 样本的订单币种为 VND，
  单件商品的 `originalPrice` 与订单的 `productAmount` 相等。这个字段不能写入 CNY 采购成本。
- 代发采购记录另有两个签名接口。列表（Apifox `api-523326861`）为
  `POST /open/v1/order/purchase_order/purchase_record/search_list`，详情（`api-523329034`）为
  `POST /open/v1/order/purchase_order/purchase_record/get_detail`。两者都定义了顶层采购商品的
  `purchaseItems[].sourceUnitPrice` / `sourceQuantity`，以及关联包裹的
  `platformOrderSn` / `shopName` / `purchaseItems[].platformItemId`。
- 2026-11-13 权限生效后，现有应用用签名成功查询列表和详情。按日期筛选后与 100 张历史
  采购单的 Cookie 存档逐单核对，采购行的标题、规格、单价和数量，以及关联的 TikTok 订单
  与 SPU 全部一致。180 组 `platformOrderSn` 和 `platformItemId` 均在已同步的
  `miaoshou.packages` 与 `miaoshou.package_items` 中唯一定位到店铺。
- 列表和详情实测都省略了采购状态、币种、`shopId`、`sourceItemId` 和 `sourceSkuId`。
  已取消的采购单仍会出现在无状态筛选的列表里，且可能保留实付金额和有效关联。
  一段完整日期范围内，`finished` 与 `cancel` 无共同单号，但与 `has_send`、
  `wait_send` 共享部分单号，对应响应内容也不同。无筛选结果中有同一单号对应不同采购行和
  关联包裹的情况，因此不能仅按采购单号去重或以正金额推断成交。
- 对 857 张历史采购单复核，853 张货源组数与 SPU 数相等，用货源标题在单内分组的结果
  与存档中的 `sourceItemId` 分组一致，其中 97 张含多个 SPU。这个核对覆盖历史样本，
  官方接口仍缺少货源行到 TikTok 商品行的直接关联键。

## 8. 采购单关联（1688 → TikTok）

新任务 `miaoshou.purchase_order_links` 持久化妙手代发采购单（1688 `purchaseOrderSn`）与
TikTok 订单（`opOrderPackageList[].platformOrderSn`）之间的多对多关系，供后续核对使用。
本任务不参与任何定价或盈利计算，也不新增 API 或页面；采购价唯一来源仍是人工维护的
`procurement.manual_product_costs`。

### 8.1 表结构

新迁移建立 `miaoshou.tiktok_purchase_order_links`：

- 主键与关联列：`id`、`credential_id`（可空）、`raw_record_id`（非空）、`purchase_order_sn`、
  `platform_order_sn`、`order_pk`、`shop_pk`、`purchase_platform`、`purchase_order_status`、
  `relate_status`、`shop_name`、`source_purchase_at`、`source_endpoint`、`payload_hash`。
- 状态与时间列：`active`（默认 `true`，非空）、`removed_at`（可空）、`first_seen_at`、
  `last_seen_at`、`synced_at`、`created_at`、`updated_at`（均非空）。
- 外键：`credential_id → integration.credentials.id`（可空，删除置空）、`raw_record_id →
  miaoshou.purchase_order_raw_records.id`（非空，删除受限）、`order_pk →
  commerce.sales_orders.id`（可空，删除置空）、`shop_pk → commerce.shops.id`（可空，删除置空）。
- 约束：`purchase_order_sn` 与 `platform_order_sn` 均要求非空字符串；`(purchase_order_sn,
  platform_order_sn)` 全局唯一，跨妙手许可与 `miaoshou_web` 凭据共用同一行；同一采购单可关联多个
  TikTok 订单，同一 TikTok 订单也可关联多个采购单，不会折叠成一对一。重复包裹条目在单次响应内去重。
- `platform_order_sn`、`raw_record_id` 与 `active` 建有查询索引。软失效写入 `active=false` 与
  `removed_at`，保留历史行与 id，不物理删除。`first_seen_at` / `last_seen_at` 记录关系证据的
  首次/最近观测时间，历史回填使用原 raw 的 `captured_at`。
- `shop_pk` / `order_pk` 是可选 ERP 映射：仅当店铺与订单唯一解析时写入，规则见 §8.3。

### 8.2 抓取与调度

- 调度：每小时一次（3600 秒），`JobSpec.is_tiktok=False`，在妙手专用执行槽运行。
- 接口：`POST /open/v1/order/purchase_order/purchase_record/search_list`。请求不带
  `purchaseOrderStatus` 筛选，使用 `gmtRangeType=gmtPurchaseOrderStart` 与
  `gmtRangeFrom` / `gmtRangeTo`；`total` 按整数解析（字符串数字也接受），分页必须完整。
- 增量与每日全量：
  - 增量游标为 `miaoshou.sync_cursors` 中 `resource='purchase_order_links'`，保存
    Asia/Shanghai 自然日；下次运行从该日回退一个自然日重叠查询，避免边界漏数。
  - 每日全量标记为 `resource='purchase_order_links_full'`。当天无标记（或标记早于当天）时，
    默认运行先做全量扫描（`gmtRangeFrom` 为 `1970-01-01`），完整成功后记录当天标记；
    同一天后续运行只走增量。
  - 手动传入 `full_reconcile=True` 强制全量并刷新当天标记。
  - 任一页请求或解析失败时整次运行失败，游标与全量标记均不推进；
    全量分页未完成时不执行软失效。
- 关联提取：仅 `purchasePlatformName` 为 `1688` / `1688妙手` 且 `purchaseOrderSn`、包裹
  `platform == "tiktok"`、`platformOrderSn` 均非空的记录产生关联；非 1688 采购单或非 TikTok
  包裹忽略。TikTok 包裹缺订单号或采购单缺 `purchaseOrderSn` 时分别记录
  `ORDER_LINK_PLATFORM_ID_MISSING` / `ORDER_LINK_PURCHASE_ID_MISSING` issue。采购行标题、规格、
  单价和数量不用于关系判定。

### 8.3 ERP 店铺与订单映射

对每条 `(purchase_order_sn, platform_order_sn)`：

- 用 `platform_order_sn` 和 `platformItemId` 定位已同步的 `miaoshou.packages` /
  `miaoshou.package_items`，再以包裹 `shop_name`（必要时结合响应 `shopName`）匹配
  `commerce.shops`（`platform='tiktok'`、`account_name`）；历史数据可回退到
  `procurement.procurement_accounts` 保存的店铺名。最后用
  `(shop_pk, order_id=platform_order_sn)` 查找 `commerce.sales_orders`。
- 唯一命中时写入 `shop_pk` 与 `order_pk`。跨店歧义（同订单对应多个包裹店铺、重名店铺）或
  订单尚未同步时，仍保留外部关联并记录 `resource='purchase_order_links'` 的未解决 issue。
  新关系无法映射时两个内部主键留空；已有唯一映射遇到临时缺包/缺单时保留原值，不用 NULL 覆盖。
  唯一解析成功后解决该 pair 的未解决 issue。

### 8.4 软失效边界

- 最新明确证据的 `relateStatus` 为 `normal` 时关联有效；明确返回其他状态时写
  `active=false` 与 `removed_at`，包括增量与回填。新出现的 `normal` 关联可重新激活。
- 对“采购单仍返回但某个 pair 消失”的软失效，只在完整成功的全量核对中执行；全量响应中
  未出现的采购单不做处理。同步使用开始抓取时的观测时间；关系新鲜度取 `raw.captured_at`、
  `last_seen_at`、`removed_at` 中最晚值，因此相同 payload 的新观测仍可重新激活，旧快照即使较晚
  写入也不能覆盖或软失效新状态；写入与核对使用同一 pair 锁。
- 同一对关联重放保持幂等。

### 8.5 Raw 留证与历史回填

- 列表返回的每条采购单在关联写入前脱敏后落入既有 `miaoshou.purchase_order_raw_records`
  （`credential_id`、`external_purchase_order_id=purchaseOrderSn`、`endpoint`、脱敏
  `payload`、`payload_hash`、`captured_at`）。`autoLoginToken`、`cookie` 等敏感字段替换为
  `***REDACTED***`；关联行的 `raw_record_id` 指向该留证，可追溯。
- 较早采集的 raw 不覆盖较新关联；回填复用已有 raw 时不重复新增 raw 行。
- 历史回填入口：`scripts/oneoff_backfill_miaoshou_purchase_order_links.py`，复用任务导出的
  `backfill_purchase_order_links`。它读取 `miaoshou.purchase_order_raw_records`：
  - 热库 `payload` 存在时直接解析；
  - 热库正文已被冷库归档抽空（`payload` 为空且有冷库指针）时，从 MinIO raw 归档读取对象，
    并校验归档元数据声明的 `fields_sha256` 与行 `payload_hash`；摘要不一致或被篡改的对象跳过，
    不写入关联。
- 回填按批读取与写入，支持 `--batch-size` 和 `--max-rows`。使用
  `integration.sync_cursors(job_name='miaoshou.purchase_order_links.backfill', scope='all')`
  持久化 `(captured_at, id)` 断点；无关联、stale 或校验失败的 raw 也会推进断点，避免下批原地重扫。
  行级校验失败记录 issue 并计入 `rows_failed`，脚本以非零退出；MinIO 初始化或连接故障则中止
  当前批次且不推进断点，恢复后可重试。回填不新增 raw 行，也不因旧快照缺少某个 pair 而软失效
  既有关系。冷库读写与上传/归档由既有 `raw.cold_archive` 负责。
- 回填脚本为人工入口，不注册为定时任务；未运行回填不影响定时任务从当前游标开始积累关联。
  本仓库不据此声明生产已执行回填、已启用任务或已有实测结果。

## 9. 测试

```bash
# 妙手 jobs（每次使用独立 ephemeral test clone）
bash scripts/test_isolated.sh miaoshou
```

## 10. 注意事项

- **Miaoshou 已无任何 HTTP 面**：不要等它回来
- **出站代理和回调端点未挂 v2**：实测 404
- **签名调试**：`MIAOSHOU_DEBUG_SIGN=1` 在 stderr 打 canonical
