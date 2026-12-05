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
采购价维护、文件导入、历史成交价解析及盈利计算不受影响。

## 7. 采购价同步（已停用）

2026-11-26 决定停用 `miaoshou.purchase_price_clean`，采购价通过
[采购价维护页面](../../prd/pages/manual-costs.md)和 `POST /v2/reporting/manual-costs` 人工维护。
任务注册入口已注释，Worker 发布并重启后不再定时执行、启动补跑或接受操作员手动触发；
历史 `enabled` 开关不能恢复此任务。历史采购记录、采购价及其读取优先级保留，人工成本仍优先。

以下为停用前的实现说明，保留供历史数据复核：

任务原先每小时使用现有妙手开放平台应用凭据调用采购记录列表。
应用需具备「包裹 → 采购记录 → 采购记录列表」权限。凭据由 `token_service` 加载，
配置入口与妙手包裹同步相同。

- 分页使用 `purchaseOrderStatus=finished`，在一次同步内固定查询截止时间。
  按 `gmtPurchaseOrderStart` 的日期将全历史递归拆成最多 10 页的小窗口；
  单日超过该阈值时仍完整翻页。相邻窗口使用不重叠的完整日历日，按响应内容指纹
  去重，保留同一采购单号下不同的记录。校验每个窗口的 `data.total`（生产接口可能
  返回十进制字符串）、每页记录数和日期范围，并核对叶窗口总数之和与全范围总数。
  总数变化时重抓该窗口，仍不稳定就继续拆窗；不能跳过校验或写入不完整的结果。
  若上游忽略日期筛选，任务直接失败，避免错误价格入库。
- TLS EOF 和 Broken pipe 使用现有的有限次数退避重试。生产 Sync Worker 的
  APScheduler 线程池最多并行运行 2 个任务子进程；任务自身仍禁止重叠。
  2026-11-24 生产只读探针确认 `gmtRangeFrom` 和 `gmtRangeTo` 忽略时分秒，
  起止日期均按整天包含。请求 11 月 1 日 12:00–13:00 仍返回当天 01:30–13:50
  的全部 10 条；此前只看全历史、11 月和最近 1 分钟的单页探针不足以识别此行为。
- 对采购平台为 `1688` 或 `1688妙手` 的记录，要求实付金额、采购行单价和数量均为正，
  并且单内货源标题唯一、有效关联指向同一个 TikTok SPU。同一货源的多个规格按
  `Σ(sourceUnitPrice×sourceQuantity)/Σ(sourceQuantity)` 算出 CNY 单位成本。
- 用 TikTok 订单号和 SPU 在同应用已同步的包裹中确定妙手店铺 ID，再匹配 ERP 店铺。
  多商品单、跨店、无法匹配、同时间不同价等情况写入 `miaoshou.sync_issues`。
  如果更新的采购记录无法确认价格，保留该店铺和 SPU 的已有价格。
- 原始采购记录写入 `miaoshou.purchase_order_raw_records`，结果写入
  `miaoshou.purchase_prices`。开放平台凭据接管有同等或更新证据的历史价格行，
  历史采购原文仍保留在原凭据名下。采购价同步独立于人工成本。
  已匹配店铺和 SPU、币种为 CNY 且单价为正的最新成交价进入成本解析链，
  人工成本仍优先。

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
  官方接口仍缺少货源行到 TikTok 商品行的直接关联键，当前按 §7 的条件产出价格。

## 8. 测试

```bash
# 妙手 jobs（每次使用独立 ephemeral test clone）
bash scripts/test_isolated.sh miaoshou
```

## 9. 注意事项

- **Miaoshou 已无任何 HTTP 面**：不要等它回来
- **出站代理和回调端点未挂 v2**：实测 404
- **签名调试**：`MIAOSHOU_DEBUG_SIGN=1` 在 stderr 打 canonical
