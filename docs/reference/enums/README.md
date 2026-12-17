# `docs/reference/enums/` — 枚举值参考手册

> **目的**：把所有"枚举型"字段（status / type / mode / reason / event code / role / …）的合法值、来源、边界条件**集中沉淀**，避免到处 grep "这个 int 码是啥意思"。
>
> **背景**：本项目对账 / 反查 / 写同步 job 时，经常遇到"上游返回了一个 int/text，但我不知道它代表什么"的问题。状态码散落在：
>
> - 自己的 SQL 表结构 (`tts_erp_v2/db/models/`)
> - 上游 API 响应（`integration.raw_records.payload` / `plugin.intercepted_requests.response_body`）
> - 各处 `docs/*.md` 的"实战笔记"
>
> 没有一处把它们**集中 + 标注来源**。本目录就是为这个目的建的。

---

## 怎么读

每个文件一个独立枚举值空间，文件名 = 字段名（或组合字段名）。文件结构统一：

```markdown
# <枚举名>

> <一句话定义>

## 来源
- DB column: `<schema>.<table>.<column>`
- 类型: int | text
- 上游: <TikTok API path | Chrome ext endpoint | 内部定义>
- 文档锚点: <相关 tech-doc 链接>

## 取值
| 值 | 含义 | 实测样本 | 出现条件 |
| --- | --- | --- | --- |
| `1` | 含义 | n=... | ... |

## 已知 gap
- <任何未固化的部分>

## 引用
- 代码: `<file:line>`
- 文档: `<file:line>`
```

---

## 索引

### 订单 / 物流（核心交易域）

| 字段 | 类型 | 文件 |
| --- | --- | --- |
| `commerce.sales_orders.status` | text | [`order-status.md`](order-status.md) |
| `plugin.orders.main_order_status` | int (卖家中心) | [`main-order-status.md`](main-order-status.md) |
| `plugin.orders.sku_display_status` | int (卖家中心) | [`sku-display-status.md`](sku-display-status.md) |
| `fulfillment_type` | text / int 双口径 | [`fulfillment-type.md`](fulfillment-type.md) |
| `pay_method` | text (自由文本) | [`pay-method.md`](pay-method.md) |
| `sale_region` | text (ISO 3166-1) | [`sale-region.md`](sale-region.md) |
| `sales_order_lines.line_status` | text | [`line-status.md`](line-status.md) |

### 物流事件（关键！）

| 字段 | 类型 | 文件 |
| --- | --- | --- |
| `tracking_events.action_code` | int (TikTok) | [`action-code.md`](action-code.md) |
| 物流终态白名单 | int (项目自有) | [`logistics-terminal-codes.md`](logistics-terminal-codes.md) |
| Chrome ext `track_status` | text (自由) | [`track-status.md`](track-status.md) |

### 售后 / 取消

| 字段 | 类型 | 文件 |
| --- | --- | --- |
| `after_sales.cases.case_type` | text (内部定义) | [`case-type.md`](case-type.md) |
| `plugin.after_sales.cancel_type` | text (TikTok) | [`cancel-type.md`](cancel-type.md) |
| `plugin.after_sales.cancel_status` | text (TikTok) | [`cancel-status.md`](cancel-status.md) |
| `plugin.after_sales.reason` / `cancel_reason` | text (TikTok 自由) | [`cancel-reason.md`](cancel-reason.md) |
| `order/list reverse_module.reverse_type` | int (卖家中心) | [`reverse-type.md`](reverse-type.md) |
| `order/list reverse_module.reverse_status` | int (卖家中心) | [`reverse-status.md`](reverse-status.md) |

### 结算

| 字段 | 类型 | 文件 |
| --- | --- | --- |
| `plugin.settlement_details.settlement_status` | int / text | [`settlement-status.md`](settlement-status.md) |
| `plugin.settlements.payment_status` | int | [`payment-status.md`](payment-status.md) |
| `plugin.settlements.statement_type` | int | [`statement-type.md`](statement-type.md) |
| `plugin.settlements.payment_pending_reason` | int | [`payment-pending-reason.md`](payment-pending-reason.md) |
| `finance.settlement_components.component_code` | text (EAV 58 字段) | [`settlement-component-code.md`](settlement-component-code.md) |

### 商品

| 字段 | 类型 | 文件 |
| --- | --- | --- |
| `commerce.products_spu.status` | text (TikTok) | [`product-status.md`](product-status.md) |

### 成本 / 采购

| 字段 | 类型 | 文件 |
| --- | --- | --- |
| `procurement.procurement_products.product_type` | text (内部) | [`procurement-product-type.md`](procurement-product-type.md) |
| `procurement.procurement_products.status` / `accounts.status` | text (妙手 free-text) | [`procurement-products-status.md`](procurement-products-status.md) |

### 集成 / 同步 / 安全

| 字段 | 类型 | 文件 |
| --- | --- | --- |
| `integration.credentials.provider` | text (内部) | [`provider.md`](provider.md) |
| `commerce.shops.platform` | text (内部) | [`platform.md`](platform.md) |
| `integration.sync_jobs.status` | text (内部) | [`sync-job-status.md`](sync-job-status.md) |
| `plugin.plugin_logs.level` | text (CK) | [`plugin-log-level.md`](plugin-log-level.md) |
| `plugin.ad_raw_log.kind` | text (CK) | [`ad-raw-log-kind.md`](ad-raw-log-kind.md) |
| `security.api_keys.role` | text (内部) | [`api-key-role.md`](api-key-role.md) |
| `security.api_keys.status` | text (内部) | [`api-key-status.md`](api-key-status.md) |
| `plugin.intercept_configs.mode` | text (内部) | [`intercept-mode.md`](intercept-mode.md) |

### 通用（地理 / 货币）

| 字段 | 类型 | 文件 |
| --- | --- | --- |
| `commerce.shops.region` | text (ISO 3166-1) | [`region.md`](region.md) |
| ISO 4217 currency | text | [`currency.md`](currency.md) |

---

## 约定

详见 [`conventions.md`](conventions.md)。

---

## 当前覆盖

以下数字全部由 `python scripts/check_enum_values.py` 结束时按固定口径机械统计并打印（只用于展示，不作为门禁条件）：

- **枚举文件数** `34`：`docs/reference/enums/` 下的 `*.md`，排除 `README.md` 与 `conventions.md`。
- **含「等级」列的文件数** `32`：文件里任一 Markdown 表格的表头行含有名为 `等级` 的列。
- **取值表含 🟡/🔴 行的文件数** `18`：在「取值 / 实测样本 / 已知值」段的表格里，第一列是 🟡 或 🔴 的数据行至少有一条。
- **取值表无任何值行的文件数** `2`：在「取值 / 实测样本 / 已知值」段的表格里，没有任何以 ✅/🟡/🔴 开头的值行。

## 未固化值汇总（按文件列举）

| 文件 | 🟡 实测 | 🔴 未观测 | 备注 |
| --- | ---: | ---: | --- |
| `action-code.md` | 24 | 0 | 海外取消判据 38301 在内 |
| `main-order-status.md` | 5 | 0 | plugin 卖家中心 int 码 |
| `sku-display-status.md` | 7 | 0 | plugin 卖家中心 SKU 状态 |
| `fulfillment-type.md` | 1 | 3 | 双口径（text + int） |
| `reverse-type.md` | 3 | 3 | `2`/其它未观测 |
| `reverse-status.md` | 2 | 5 | |
| `cancel-type.md` | 0 | 0 | 全部 ✅ |
| `cancel-status.md` | 1 | 2 | PENDING/REJECTED 未观测 |
| `cancel-reason.md` | 10 | 0 | 文档仅列 1 种，实际 ≥10 |
| `settlement-status.md` | 1 | 0 |  |
| `payment-status.md` | 1 | 0 |  |
| `statement-type.md` | 0 | 0 | 表内无任何值（NULL） |
| `payment-pending-reason.md` | 0 | 0 | 同上 |
| `api-key-status.md` | 1 | 3 | |
| `line-status.md` | 0 | 0 | 无任何样本 |
| `pay-method.md` | 2 | 0 |  |
| `procurement-products-status.md` | 6 | 0 | |
| `track-status.md` | 2 | 0 | |
| `sale-region.md` | 1 | 5 | VN 已观测，其他未观测 |
| `region.md` | 1 | 0 | |
| `currency.md` | 7 | 2 | CNY/EUR 未观测 |

> 随时手补：`scripts/annotate_enums.py` 顶部 `PER_FILE_STATUS` dict 是状态知识库的唯一来源。
> 运行 `python3 scripts/annotate_enums.py` 可重新写入等级列；`python3 scripts/add_unfixed_summary.py` 重生成速查段。
> `python scripts/check_enum_values.py` 是值集门禁（CI 的 lint job 也跑）：文档"## 来源"里写了 `DB constraint:` 或 `固化常量:` 的文件，其 ✅ 行值集必须与 `tts_erp_v2/db/models/` 的 CheckConstraint / `db/constants.py` 常量完全一致；同时文档里指向来源定义文件的 `path:LINE` / `path:START-END` 锚点区间必须包含该约束或常量的定义行（没写锚点不算失败，但会打印说明）。没有机器来源的文件打印 `skipped (no machine source)` 后跳过。
