<!-- 生成物:不要手改。python scripts/dump_api_contract.py 重新生成。 -->

# tts-erp v2 API 端点契约（生成物）

本文件由 `scripts/dump_api_contract.py` 从 `tts_erp_v2.app.build_app().openapi()` 与
`tts_erp_v2.access.required_role()` 生成，**不要手改**。

- 重新生成：`python scripts/dump_api_contract.py`
- 一致性检查（CI）：`python scripts/dump_api_contract.py --check`
- 机器权威：`GET /openapi.json`；本文件是它的可读投影

## 覆盖范围与限制

- **角色**列是 API 档位门（`readonly` < `readwrite` < `admin`）。页面级门（`page:*`）在
  `tts_erp_v2/accounts/route_pages.py`，不在本表内：同一条端点可能档位只读，但仍需页面权限。
- **状态码**只列 OpenAPI 声明的响应。鉴权（401/403）、限流（429）与进程级错误由中间件产生，
  不在 OpenAPI 里，本表不体现。
- 参数、请求体、响应体按 OpenAPI schema 渲染；模型引用的字段见文末「请求与响应模型」。
- 端点表只含 OpenAPI 声明的操作；`include_in_schema=False` 的路由见「未进入 OpenAPI 的路由」。
- 生成过程不连数据库、不读 `.env`；`TTS_ERP_EXTERNAL_PREFIX` 被清空，输出与部署前缀无关。

## 概览

| 项 | 数量 |
| --- | --- |
| 路径 | 290 |
| 操作（method × path） | 319 |
| 模型（components.schemas） | 187 |
| 未进入 OpenAPI 的路由 | 11 |

角色分布：公开 7 / readonly 135 / readwrite 156 / admin 21

## 端点

### `GET /endpoints` — Endpoints Index

- 角色：公开（豁免）

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |

说明：

```text
Operator index — v2 routes only.

The legacy public ``/db/*``, ``/orders/*``, ``/sync/*``, and
``/token/*`` endpoints are intentionally NOT exposed in v2
(hard switch — see docs/refactor-tech-plan-v2 §6).

Walks ``app.routes`` recursively so routers mounted via
``include_router`` (commerce / reporting / pages /
llm_context / auth / analytics_sync) all surface. FastAPI 0.141
wraps every ``include_router`` child in a lazy ``_IncludedRouter``
proxy that has no ``path`` attribute — a flat walk would
silently drop every business route. See
``tests/api/test_endpoints_index.py`` for the regression
guard.
```

### `POST /v2/admin/purge-plugin-data` — 一键清除所有插件同步数据（readwrite）

- 角色：`readwrite`

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| confirm | query | 否 | boolean | default=False |
| allow_prod | query | 否 | boolean | default=False |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Delete all Chrome extension synced data from the plugin schema.

**Admin role required.** Clears 9 tables in a single transaction:
- ads/logs: ad_daily, ad_raw_log, plugin_logs
- orders: orders, order_lines, shipments, tracking_events,
  settlements, settlement_details

Two safety gates (2026-09-13 hardening):
1. ``confirm=true`` query param required to actually delete; without it
   the endpoint returns row counts only (dry-run).
2. Refuses to run on prod-shape dbnames (``tts_erp`` / ``tts_erp_prod``)
   unless ``ALLOW_PROD_PURGE=1`` is set in the env (or the explicit
   ``allow_prod=true`` query param is passed AND ``TTS_ERP_ENVIRONMENT=dev``).
   Returns 403 with a clear refusal message — does NOT count or touch rows.

Returns per-table row counts, plus ``dry_run`` and ``executed`` flags.
```

### `GET /v2/admin/rate-limit` — Read current per-key rate-limit configuration (readwrite).

- 角色：`readwrite`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `RateLimitConfigResponse` |

说明：

```text
Return the in-process rate-limit singleton's current state and
the underlying env-var values so an operator can see what a reset
would do *before* triggering it.

No side effects. Safe to poll.
```

### `POST /v2/admin/reset-rate-limit` — Reset the rate-limit singleton (readwrite).

- 角色：`readwrite`

请求体（必填）：`application/json` → `ResetRateLimitBody`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `ResetRateLimitResponse` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Drop the in-process rate-limit singleton and rebuild with new config.

**Admin only.** This is the hot-reload path for the rate limit —
the middleware reads ``TTS_ERP_RATE_LIMIT_PER_MIN`` only on first
request, so changing the env var requires either a service
restart or this endpoint.

To re-read the current env var without changing the limit, POST
with an empty body ``{}``.

No persistence — the change lives in the worker process. After
restart the env var wins again.
```

### `POST /v2/admin/shops/register` — Register Shop

- 角色：`readwrite`

请求体（必填）：`application/json` → `ShopRegisterBody`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `ShopRegisterResponse` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `PATCH /v2/admin/shops/{shop_pk}` — Update Shop

- 角色：`readwrite`

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| shop_pk | path | 是 | integer | — |

请求体（必填）：`application/json` → `ShopUpdateBody`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `ShopUpdateResponse` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Edit alias, opening date or this shop's App; shop name and region are immutable.
```

### `PATCH /v2/admin/sync-jobs/{job_name}/enabled` — 启用或停用周期任务调度（readwrite）

- 角色：`readwrite`

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| job_name | path | 是 | string | — |

请求体（必填）：`application/json` → `SyncJobEnabledBody`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `SyncJobEnabledResponse` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Persistently enable/disable scheduled ticks for a registered job.

Manual triggers are still allowed while disabled; the flag only affects
APScheduler's periodic tick path in the sync-worker process.
```

### `GET /v2/admin/sync-jobs/{job_name}/runs` — List Runs

- 角色：`readwrite`

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| job_name | path | 是 | string | — |
| limit | query | 否 | integer | default=20, min=1, max=100 |
| cursor | query | 否 | integer nullable | max=9223372036854775807, exclusiveMin=0 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `RunPage` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
按批次号倒序读取，下一页不重复游标所在行。
```

### `GET /v2/admin/sync-jobs/{job_name}/runs/{run_id}` — Run Detail

- 角色：`readwrite`

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| job_name | path | 是 | string | — |
| run_id | path | 是 | integer | max=9223372036854775807, exclusiveMin=0 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `Detail` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
按快照目标列出业务尝试，只返回安全摘要。
```

### `POST /v2/admin/sync-jobs/{job_name}/runs/{run_id}/cancel` — Cancel Run

- 角色：`readwrite`

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| job_name | path | 是 | string | — |
| run_id | path | 是 | integer | max=9223372036854775807, exclusiveMin=0 |

请求体（必填）：`application/json` → `Cancel`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `Run` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
只取消尚未领取的批次。重复取消保留首次操作记录。
```

### `POST /v2/admin/sync-jobs/{job_name}/runs/{run_id}/replay` — Replay Run

- 角色：`admin`

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| job_name | path | 是 | string | — |
| run_id | path | 是 | integer | max=9223372036854775807, exclusiveMin=0 |

请求体（必填）：`application/json` → `Replay`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `Run` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
仅对已人工确认全部失败的批次单独补跑一次，重新核实目标资格。
```

### `POST /v2/admin/sync-jobs/{job_name}/runs/{run_id}/resolve` — Resolve Run

- 角色：`admin`

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| job_name | path | 是 | string | — |
| run_id | path | 是 | integer | max=9223372036854775807, exclusiveMin=0 |

请求体（必填）：`application/json` → `Resolution`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `Run` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
按审计、业务键和外部结果确认终态，不启动新执行。
```

### `POST /v2/admin/sync-jobs/{job_name}/runs/{run_id}/review` — Review Run

- 角色：`admin`

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| job_name | path | 是 | string | — |
| run_id | path | 是 | integer | max=9223372036854775807, exclusiveMin=0 |

请求体（必填）：`application/json` → `StopProof`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `Run` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
管理员核实旧执行已停止后转待核查，继续阻止同名提交。
```

### `POST /v2/admin/sync-jobs/{job_name}/trigger` — 立即触发一次周期任务（readwrite+）

- 角色：`readwrite`

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| job_name | path | 是 | string | — |

请求体（必填）：`application/json` → `SyncJobTriggerBody`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `SyncJobTriggerResponse` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Submit queued shop or system runs to the worker and keep legacy dispatch otherwise.
```

### `GET /v2/after-sales/cases` — Get After Sales Cases

- 角色：`readonly`
- 标签：after-sales

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| shopPk | query | 否 | integer nullable | min=1 |
| caseType | query | 否 | string nullable | maxLength=30 |
| status | query | 否 | string nullable | maxLength=60 |
| spuPk | query | 否 | integer nullable | min=1 |
| spuIdSearch | query | 否 | string nullable | — |
| externalCaseId | query | 否 | string nullable | — |
| reasonGroup | query | 否 | string nullable | — |
| reasonSearch | query | 否 | string nullable | maxLength=100 |
| orderIdSearch | query | 否 | string nullable | maxLength=40 |
| createdFrom | query | 否 | string nullable | maxLength=40 |
| createdTo | query | 否 | string nullable | maxLength=40 |
| handled | query | 否 | boolean nullable | — |
| limit | query | 否 | integer | default=50, min=1, max=200 |
| offset | query | 否 | integer | default=0, min=0 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `AfterSalesPageOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/after-sales/cases/{case_pk}/handled` — Post Case Handled

- 角色：`readwrite`
- 标签：after-sales

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| case_pk | path | 是 | integer | — |

请求体（必填）：`application/json` → `CaseHandledIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `CaseHandledOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
人工标注案例已处理/未处理；已处理案例退出原因告警命中。
```

### `GET /v2/after-sales/cohorts` — Cohorts

- 角色：`readonly`
- 标签：after-sales

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| scope | query | 否 | string enum[spu, shop] | default='shop' |
| days | query | 否 | integer | default=7 |
| metric | query | 否 | string enum[size, description, either] | default='size' |
| shopPk | query | 否 | integer nullable | — |
| spuPk | query | 否 | integer nullable | — |
| signedTo | query | 否 | string(date) nullable | — |
| onlyProblems | query | 否 | boolean | default=False |
| spuIdSearch | query | 否 | string | default='' |
| limit | query | 否 | integer | default=50, min=1, max=200 |
| offset | query | 否 | integer | default=0, min=0 |
| period | query | 否 | string enum[current, baseline] | default='current' |
| allScope | query | 否 | boolean | default=False |
| revision | query | 否 | string | default='' |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/after-sales/cohorts/evidence` — Cohorts

- 角色：`readonly`
- 标签：after-sales

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| scope | query | 否 | string enum[spu, shop] | default='shop' |
| days | query | 否 | integer | default=7 |
| metric | query | 否 | string enum[size, description, either] | default='size' |
| shopPk | query | 否 | integer nullable | — |
| spuPk | query | 否 | integer nullable | — |
| signedTo | query | 否 | string(date) nullable | — |
| onlyProblems | query | 否 | boolean | default=False |
| spuIdSearch | query | 否 | string | default='' |
| limit | query | 否 | integer | default=50, min=1, max=200 |
| offset | query | 否 | integer | default=0, min=0 |
| period | query | 否 | string enum[current, baseline] | default='current' |
| allScope | query | 否 | boolean | default=False |
| revision | query | 否 | string | default='' |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/after-sales/events/{eventId}/follow` — Follow

- 角色：`readwrite`
- 标签：after-sales

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| eventId | path | 是 | integer | — |

请求体（必填）：`application/json` → `Change`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/after-sales/monitor/groups` — Monitor Data

- 角色：`readonly`
- 标签：after-sales

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| groupKey | query | 否 | string nullable | — |
| scope | query | 否 | string enum[shop, spu] | default='spu' |
| shopPk | query | 否 | integer nullable | — |
| spuPk | query | 否 | integer nullable | — |
| spuIdSearch | query | 否 | string | default='' |
| reason | query | 否 | string | default='' |
| view | query | 否 | string enum[recent, history, all, followed] | default='recent' |
| from | query | 否 | string(date) nullable | — |
| to | query | 否 | string(date) nullable | — |
| limit | query | 否 | integer | default=50, min=1, max=200 |
| offset | query | 否 | integer | default=0, min=0 |
| revision | query | 否 | string | default='' |
| freqSpu | query | 否 | integer nullable | min=1 |
| freqShop | query | 否 | integer nullable | min=1 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/after-sales/monitor/groups/{groupKey}/evidence` — Monitor Data

- 角色：`readonly`
- 标签：after-sales

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| groupKey | path | 是 | string nullable | — |
| scope | query | 否 | string enum[shop, spu] | default='spu' |
| shopPk | query | 否 | integer nullable | — |
| spuPk | query | 否 | integer nullable | — |
| spuIdSearch | query | 否 | string | default='' |
| reason | query | 否 | string | default='' |
| view | query | 否 | string enum[recent, history, all, followed] | default='recent' |
| from | query | 否 | string(date) nullable | — |
| to | query | 否 | string(date) nullable | — |
| limit | query | 否 | integer | default=50, min=1, max=200 |
| offset | query | 否 | integer | default=0, min=0 |
| revision | query | 否 | string | default='' |
| freqSpu | query | 否 | integer nullable | min=1 |
| freqShop | query | 否 | integer nullable | min=1 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/after-sales/monitor/overview` — Monitor Data

- 角色：`readonly`
- 标签：after-sales

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| groupKey | query | 否 | string nullable | — |
| scope | query | 否 | string enum[shop, spu] | default='spu' |
| shopPk | query | 否 | integer nullable | — |
| spuPk | query | 否 | integer nullable | — |
| spuIdSearch | query | 否 | string | default='' |
| reason | query | 否 | string | default='' |
| view | query | 否 | string enum[recent, history, all, followed] | default='recent' |
| from | query | 否 | string(date) nullable | — |
| to | query | 否 | string(date) nullable | — |
| limit | query | 否 | integer | default=50, min=1, max=200 |
| offset | query | 否 | integer | default=0, min=0 |
| revision | query | 否 | string | default='' |
| freqSpu | query | 否 | integer nullable | min=1 |
| freqShop | query | 否 | integer nullable | min=1 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/after-sales/shops` — Shops

- 角色：`readonly`
- 标签：after-sales

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| includeCohortStatus | query | 否 | boolean | default=False |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/after-sales/statuses` — Get After Sales Statuses

- 角色：`readonly`
- 标签：after-sales

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `AfterSalesStatusesOut` |

### `POST /v2/alibaba-sync/dumps` — Post Dumps

- 角色：`readwrite`
- 标签：alibaba-sync

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |

说明：

```text
接收 dump → 解析 → 幂等 upsert，并记录 plugin_logs 健康日志。
```

### `POST /v2/alibaba-sync/has-data` — Post Has Data

- 角色：`readwrite`
- 标签：alibaba-sync

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |

说明：

```text
批量查业务表存在性：id → bool。
```

### `GET /v2/alibaba/refunds` — Listing

- 角色：`readonly`
- 标签：alibaba-refunds

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| accountId | query | 否 | string nullable | minLength=1, maxLength=128, pattern='\\S' |
| scope | query | 否 | string enum[today, older, all] | default='today' |
| q | query | 否 | string | default='' |
| titleType | query | 否 | string nullable | maxLength=100 |
| multipleOnly | query | 否 | boolean | default=False |
| pickupDate | query | 否 | string nullable | pattern='^[0-9]{4}-[0-9]{2}-[0-9]{2}$' |
| offset | query | 否 | integer | default=0, min=0, max=9223372036854775807 |
| limit | query | 否 | integer | default=20, min=1, max=100 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/alibaba/refunds/detail` — Detail

- 角色：`readonly`
- 标签：alibaba-refunds

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| accountId | query | 是 | string | minLength=1, maxLength=128, pattern='\\S' |
| refundId | query | 是 | string | minLength=1, maxLength=128, pattern='\\S' |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/alibaba/refunds/logs` — Logs

- 角色：`readonly`
- 标签：alibaba-refunds

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| accountId | query | 否 | string nullable | minLength=1, maxLength=128, pattern='\\S' |
| limit | query | 否 | integer | default=10, min=1, max=50 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/alibaba/refunds/reconciliation` — Reconciliation

- 角色：`readonly`
- 标签：alibaba-refunds

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| accountId | query | 否 | string nullable | minLength=1, maxLength=128, pattern='\\S' |
| orderId | query | 否 | string nullable | minLength=1, maxLength=128, pattern='\\S' |
| offset | query | 否 | integer | default=0, min=0, max=9223372036854775807 |
| limit | query | 否 | integer | default=20, min=1, max=100 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
按采购账号和订单核对商品行、详情退款件数及售后卡片。
```

### `GET /v2/analytics/spu-roi` — List Spu Roi

- 角色：`readonly`
- 标签：analytics

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| q | query | 否 | string nullable | maxLength=200 |
| spu_ids | query | 否 | string nullable | maxLength=4096 |
| scope | query | 否 | string enum[focused, all] nullable | — |
| sort | query | 否 | string | default='roi_real' |
| order | query | 否 | string | default='asc' |
| limit | query | 否 | integer | default=100, min=1, max=500 |
| offset | query | 否 | integer | default=0, min=0 |
| listed_only | query | 否 | boolean | default=False |
| delisted_only | query | 否 | boolean | default=False |
| ad_delivery | query | 否 | string enum[all, active, inactive] | default='all' |
| shop_pk | query | 否 | integer nullable | min=1 |
| w_start | query | 否 | string(date) nullable | — |
| w_end | query | 否 | string(date) nullable | — |
| projection_lookback_days | query | 否 | integer | default=30 |
| report_version | query | 否 | string const='2' nullable | — |
| focus | query | 否 | string enum[include, only] nullable | — |
| view | query | 否 | string enum[overview, table] | default='overview' |
| profit_basis | query | 否 | string enum[model, model_projection] nullable | — |
| stage | query | 否 | string enum[current, forecast, rows] nullable | — |
| batch | query | 否 | string nullable | minLength=16, maxLength=64 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/analytics/sync/collection-lease` — Post Collection Lease

- 角色：`readwrite`
- 标签：analytics

请求体（必填）：`application/json` → `LeaseRequest`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Acquire, renew or release the caller's current shop advertising lease.
```

### `GET /v2/analytics/sync/coverage` — Get Coverage Endpoint

- 角色：`readwrite`
- 标签：analytics

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| sellerId | query | 是 | string | minLength=1, maxLength=128 |
| advertiserId | query | 是 | string | minLength=1, maxLength=128 |
| endpoint | query | 是 | string | minLength=1, maxLength=512 |
| kind | query | 是 | string | maxLength=16 |
| startDay | query | 否 | string(date) nullable | — |
| endDay | query | 否 | string(date) nullable | — |
| campaignId | query | 否 | array<string> | default=[] |
| page | query | 否 | integer | default=1 |
| pageSize | query | 否 | integer | default=500 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Coverage 批量查询（方案 B）：分页返回 campaign 的覆盖数据。

docs/design/daily-sync-with-coverage.md §5.1。
仅支持 kind=daily。
响应新增 pagination 字段：{page, pageSize, totalCampaigns, totalPages, hasMore}。
```

### `POST /v2/analytics/sync/dumps` — Post Dumps

- 角色：`readwrite`
- 标签：analytics

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |

说明：

```text
v4 结构化 rows 写入协议。

协议契约（docs/design/daily-sync-with-coverage.md §5）：
- protocolVersion = 4
- dump.kind ∈ {daily, today}
- dump.rows = 结构化行数组
- 2 MB body 上限
```

### `POST /v2/analytics/sync/plugin-logs` — Post Plugin Logs

- 角色：`readwrite`
- 标签：analytics

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |

说明：

```text
插件日志上传端点。
```

### `POST /v2/analytics/sync/today-runs` — Post Today Run

- 角色：`readwrite`
- 标签：analytics

请求体（必填）：`application/json` → `TodayRunStartRequest`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/analytics/sync/today-runs/{snapshot_id}/complete` — Complete Today Run Endpoint

- 角色：`readwrite`
- 标签：analytics

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| snapshot_id | path | 是 | string | — |

请求体（必填）：`application/json` → `TodayRunCompleteRequest`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/auth/change-password` — Change Password

- 角色：`readonly`
- 标签：auth

请求体（必填）：`application/json` → `ChangePasswordBody`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
登录用户改自己的密码；成功后吊销其他会话。
```

### `GET /v2/auth/login` — Login Page

- 角色：公开（豁免）
- 标签：auth

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

说明：

```text
Render the login form (public). Injects the validated ``next``
(prepended with the NGINX prefix so the post-login redirect lands
on a path NGINX actually serves).
```

### `POST /v2/auth/login` — Login

- 角色：公开（豁免）
- 标签：auth

请求体（必填）：`application/json` → `LoginBody`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
用户名+密码认证并签发服务端会话 cookie。
```

### `POST /v2/auth/logout` — Logout

- 角色：公开（豁免）
- 标签：auth

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |

说明：

```text
吊销当前会话并清 cookie（幂等，公开）。
```

### `GET /v2/auth/me` — Me

- 角色：公开（豁免）
- 标签：auth

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |

说明：

```text
会话状态（公开；自校验 cookie + 回库复查，吊销/禁用即时反映）.
```

### `GET /v2/bi/business` — Get Business

- 角色：`readonly`
- 标签：bi

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| shop_pk | query | 否 | integer nullable | min=1 |
| start_date | query | 否 | string(date) nullable | — |
| end_date | query | 否 | string(date) nullable | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Shop comparison and operating trend from shared daily facts.
```

### `GET /v2/bi/cockpit` — Get Cockpit

- 角色：`readonly`
- 标签：bi

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| shop_pk | query | 否 | integer nullable | min=1 |
| start_date | query | 否 | string(date) nullable | — |
| end_date | query | 否 | string(date) nullable | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
One cockpit payload: window totals, daily series, shop split, top SPUs.
```

### `GET /v2/bi/outstanding-profit` — Get Outstanding Profit

- 角色：`readonly`
- 标签：bi

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| as_of_date | query | 否 | string(date) nullable | — |
| shop_pk | query | 否 | integer nullable | min=1 |
| run_id | query | 否 | string(uuid) nullable | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Frozen Vietnam-close contributions before ads, with same-order reconciliation.
```

### `GET /v2/bi/roi-daily` — Get Roi Daily

- 角色：`readonly`
- 标签：bi

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| shop_pk | query | 否 | integer nullable | min=1 |
| start_date | query | 否 | string(date) nullable | — |
| end_date | query | 否 | string(date) nullable | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Four daily ROI ratios for the selected window.
```

### `GET /v2/bi/shop-comparison` — Get Shop Comparison

- 角色：`readonly`
- 标签：bi

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| period | query | 否 | string enum[today, yesterday, week, month, all] | default='week' |
| start_date | query | 否 | string(date) nullable | — |
| end_date | query | 否 | string(date) nullable | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Preset windows, or one explicitly chosen range.

``start_date`` and ``end_date`` must be sent together; they replace
``period`` with an absolute window shared by every shop.
```

### `POST /v2/browser-security/reports` — Receive Report

- 角色：公开（豁免）
- 标签：browser-security

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 204 | Successful Response | — |

### `GET /v2/buy-assistant/suppliers` — Get Suppliers

- 角色：`readonly`
- 标签：buy-assistant

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| names | query | 否 | array<string> nullable | maxItems=200 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
按店铺名批量查询；插件图搜页查到的直接展示支揽率，不再点按钮。
```

### `POST /v2/buy-assistant/suppliers` — Post Suppliers

- 角色：`readwrite`
- 标签：buy-assistant

请求体（必填）：`application/json` → `SupplierUpsertRequest`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
上报供应商 shopcard 数据；按稳定卖家身份 upsert，值变化写日志。

结果列表元素为该记录的数字 sellerUserId；登录名身份没有数字 id，回退
sellerMemberId。
```

### `GET /v2/commerce/channel-accounts` — List Shops

- 角色：`readonly`
- 标签：commerce

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| platform | query | 否 | string nullable | maxLength=32 |
| limit | query | 否 | integer | default=100, min=1, max=500 |
| offset | query | 否 | integer | default=0, min=0 |
| view | query | 否 | string const='management' nullable | — |
| q | query | 否 | string nullable | maxLength=200 |
| source | query | 否 | string enum[ads-data-sync, monitor] nullable | — |
| app_state | query | 否 | string enum[configured, unconfigured] nullable | — |
| auth_state | query | 否 | string enum[unauthorized, authorized, reauthorize, unknown] nullable | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → array<`ChannelAccountOut`> |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/commerce/channel-accounts/by-external/{shop_id}` — Look up a channel account by its upstream (external) account id

- 角色：`readonly`
- 标签：commerce

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| shop_id | path | 是 | string | — |
| platform | query | 否 | string | default='tiktok', maxLength=32 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Matching channel account. | `application/json` → `ChannelAccountOut` |
| 401 | Missing / invalid / disabled API key. | — |
| 403 | API key role < readonly. | — |
| 404 | No `commerce.shops` row matches `(platform, shop_id)`. | — |
| 422 | TikTok account exists but its required region is not configured. | `application/json` → any |

说明：

```text
**Single-source spec:** `docs/api/channel-accounts-by-external.md`.

Reverse-lookup endpoint: given the upstream shop_id (`shop_id`) and a `platform` filter, return the internal `commerce.shops` row. Replaces the list-and-filter pattern (`GET /channel-accounts?platform=...` + client-side search) with one round-trip and a clean 404.

**Auth.** `Authorization: Bearer <key>` or `X-API-Key: <key>`; role = `readonly` (whole `/v2/commerce/*` prefix is readonly).

**Path.** `{shop_id}` — upstream shop_id (string, e.g. `7494763368967603447`).

**Query.** `platform` (string, default `"tiktok"`, ≤ 32 chars). **Required for uniqueness:** `shop_id` is only unique within a platform — once we onboard miaoshou accounts, the same external id may exist under `tiktok` and `miaoshou` separately.

**Response.** 200 with `ChannelAccountOut`; 404 when no row matches; 401 without key; 403 for role < readonly.
```

### `GET /v2/commerce/channel-accounts/{shop_pk}` — Get Channel Account

- 角色：`readonly`
- 标签：commerce

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| shop_pk | path | 是 | integer | — |
| view | query | 否 | string const='management' nullable | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `ChannelAccountOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/commerce/channel-accounts/{shop_pk}/order-stats` — Per-account order aggregate — distinct order count + sum of payment_amount

- 角色：`readonly`
- 标签：commerce

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| shop_pk | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Lightweight aggregate: distinct order count + sum of payment_amount.

Returns 0/0 when no orders exist (the COALESCE handles NULL from SUM).
```

### `GET /v2/commerce/channel-product-options` — List Channel Product Options

- 角色：`readonly`
- 标签：commerce

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| shop_pk | query | 是 | integer | min=1 |
| q | query | 否 | string nullable | maxLength=200 |
| spu_ids | query | 否 | string nullable | maxLength=4096 |
| limit | query | 否 | integer | default=50, min=1, max=100 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → array<`ChannelProductOptionOut`> |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Return bounded SPU labels for the ROI Bootstrap multi-select.
```

### `GET /v2/commerce/channel-products` — List Products Spu

- 角色：`readonly`
- 标签：commerce

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| shop_pk | query | 否 | integer nullable | — |
| status | query | 否 | string nullable | — |
| q | query | 否 | string nullable | maxLength=200 |
| has_orders | query | 否 | boolean | default=False |
| missing_purchase_cost | query | 否 | boolean | default=False |
| missing_manual_cost | query | 否 | boolean | default=False |
| sort | query | 否 | string | default='id', pattern='^(id\|created_at\|updated_at\|unit_cost\|status)$' |
| order | query | 否 | string | default='asc', pattern='^(asc\|desc)$' |
| limit | query | 否 | integer | default=100, min=1, max=500 |
| offset | query | 否 | integer | default=0, min=0 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → array<`ChannelProductOut`> |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/commerce/channel-products/{spu_pk}` — Get Channel Product

- 角色：`readonly`
- 标签：commerce

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| spu_pk | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `ChannelProductOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/commerce/channel-products/{spu_pk}/variants` — List Products Sku

- 角色：`readonly`
- 标签：commerce

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| spu_pk | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → array<`ChannelProductVariantOut`> |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/commerce/sales-orders` — List Sales Orders

- 角色：`readonly`
- 标签：commerce

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| shop_pk | query | 否 | integer nullable | — |
| status | query | 否 | string nullable | — |
| limit | query | 否 | integer | default=100, min=1, max=500 |
| offset | query | 否 | integer | default=0, min=0 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → array<`SalesOrderOut`> |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/commerce/sales-orders/{order_pk}` — Get Sales Order

- 角色：`readonly`
- 标签：commerce

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| order_pk | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `SalesOrderOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/commerce/sales-orders/{order_pk}/lines` — List Sales Order Lines

- 角色：`readonly`
- 标签：commerce

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| order_pk | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → array<`SalesOrderLineOut`> |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/config/enum-map` — Get Enum Map

- 角色：`readonly`
- 标签：config

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |

说明：

```text
Project only the active published runtime key.
```

### `GET /v2/config/runtime/items` — List Runtime Config Items

- 角色：`readwrite`
- 标签：config

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| includeRetired | query | 否 | boolean | default=False |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
List runtime keys; retired records are operator-only and opt-in.
```

### `POST /v2/config/runtime/items` — Create Runtime Config Item

- 角色：`readwrite`
- 标签：config

请求体（必填）：`application/json` → `RuntimeConfigCreate`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 201 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/config/runtime/items/{config_key}` — Get Runtime Config Item

- 角色：`readwrite`
- 标签：config

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| config_key | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `PUT /v2/config/runtime/items/{config_key}/draft` — Save Runtime Config Draft

- 角色：`readwrite`
- 标签：config

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| config_key | path | 是 | string | — |

请求体（必填）：`application/json` → `RuntimeDraftUpdate`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/config/runtime/items/{config_key}/preview` — Preview Runtime Config Candidate

- 角色：`readwrite`
- 标签：config

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| config_key | path | 是 | string | — |

请求体（必填）：`application/json` → `RuntimeCandidatePreview`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Check a candidate against the observed versions without writing anything.
```

### `POST /v2/config/runtime/items/{config_key}/publish` — Publish Runtime Config Item

- 角色：`readwrite`
- 标签：config

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| config_key | path | 是 | string | — |

请求体（必填）：`application/json` → `RuntimePublish`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/config/runtime/items/{config_key}/restore` — Restore Runtime Config Item

- 角色：`readwrite`
- 标签：config

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| config_key | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/config/runtime/items/{config_key}/retire` — Retire Runtime Config Item

- 角色：`readwrite`
- 标签：config

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| config_key | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Retire a key without deleting its immutable audit history.
```

### `GET /v2/config/runtime/items/{config_key}/revisions` — List Runtime Config Revisions

- 角色：`readwrite`
- 标签：config

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| config_key | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/config/runtime/items/{config_key}/rollback` — Rollback Runtime Config Item

- 角色：`readwrite`
- 标签：config

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| config_key | path | 是 | string | — |

请求体（必填）：`application/json` → `RuntimeRollback`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Republish a historical revision as a higher immutable version.
```

### `POST /v2/config/runtime/schema/preview` — Preview Runtime Config Schema

- 角色：`readwrite`
- 标签：config

请求体（必填）：`application/json` → `RuntimeSchemaPreview`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Infer the same permissive schema used when an item is created without one.
```

### `GET /v2/config/runtime/secrets` — List Runtime Config Secrets

- 角色：`readwrite`
- 标签：config

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| includeRetired | query | 否 | boolean | default=False |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
List secret metadata; encrypted values are never returned.
```

### `PUT /v2/config/runtime/secrets/{name}` — Save Runtime Config Secret

- 角色：`readwrite`
- 标签：config

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| name | path | 是 | string | — |

请求体（必填）：`application/json` → `RuntimeSecretUpsert`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/config/runtime/secrets/{name}/restore` — Restore Runtime Config Secret

- 角色：`readwrite`
- 标签：config

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| name | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/config/runtime/secrets/{name}/retire` — Retire Runtime Config Secret

- 角色：`readwrite`
- 标签：config

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| name | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Retire an unreferenced secret; history remains encrypted and intact.
```

### `GET /v2/config/runtime/snapshot` — Runtime Config Snapshot

- 角色：`readwrite`
- 标签：config

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |

说明：

```text
Return each active published default payload/version with ETag caching.

Secret references stay references here: no HTTP route ever decrypts them.
```

### `POST /v2/daily-video/actions/{action_id}/reconcile` — Reconcile

- 角色：`readwrite`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| action_id | path | 是 | string | — |

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/daily-video/batches` — Batches

- 角色：`readonly`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| status | query | 否 | string nullable | — |
| cursor | query | 否 | string nullable | — |
| limit | query | 否 | integer | default=50, min=1, max=100 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/batches` — Create Batch

- 角色：`readwrite`
- 标签：daily-video

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Ensure the day's root batch; publishing hosts register videos as they go.
```

### `GET /v2/daily-video/batches/{batch_id}` — Batch

- 角色：`readonly`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/batches/{batch_id}/pause` — Pause

- 角色：`readwrite`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/batches/{batch_id}/resume` — Resume

- 角色：`readwrite`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/daily-video/batches/{batch_id}/videos` — Videos

- 角色：`readonly`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |
| cursor | query | 否 | string nullable | — |
| limit | query | 否 | integer | default=50, min=1, max=100 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/batches/{batch_id}/void` — Void

- 角色：`readwrite`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/daily-video/controls` — Controls

- 角色：`readwrite`
- 标签：daily-video

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |

### `POST /v2/daily-video/controls/pause` — Pause Scope

- 角色：`readwrite`
- 标签：daily-video

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/controls/resume` — Resume Scope

- 角色：`readwrite`
- 标签：daily-video

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/daily-video/days` — Inventory Days

- 角色：`readonly`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| businessDate | query | 否 | string nullable | — |
| shopPk | query | 否 | integer nullable | — |
| exceptions | query | 否 | boolean | default=False |
| incomplete | query | 否 | boolean | default=False |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/daily-video/days/{batch_id}/shops/{shop_pk}` — Inventory Shop

- 角色：`readonly`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |
| shop_pk | path | 是 | integer | — |
| deviceSerial | query | 否 | string nullable | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/daily-video/days/{batch_id}/shops/{shop_pk}/items` — Inventory Items

- 角色：`readonly`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |
| shop_pk | path | 是 | integer | — |
| deviceSerial | query | 否 | string nullable | — |
| accountSlot | query | 否 | integer nullable | — |
| productId | query | 否 | string nullable | — |
| bucket | query | 否 | string nullable | — |
| cursor | query | 否 | string nullable | — |
| limit | query | 否 | integer | default=50 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/daily-video/device-bindings` — Device Bindings

- 角色：`readonly`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| shopPk | query | 否 | integer nullable | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/device-bindings/batch-delete` — Device Bindings Delete

- 角色：`readwrite`
- 标签：daily-video

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Soft-delete bindings; rows stay for audit while the machine slot is freed.
```

### `PUT /v2/daily-video/device-bindings/{serial}` — Device Binding

- 角色：`readwrite`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| serial | path | 是 | string | — |

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/device-control/session` — Device Control Session

- 角色：`readwrite`
- 标签：daily-video

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Acquire a TTL-bound control lease and mint a host-side bridge token.
```

### `POST /v2/daily-video/device-control/session/{session_id}/heartbeat` — Device Control Heartbeat

- 角色：`readwrite`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| session_id | path | 是 | string | — |

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/device-control/session/{session_id}/release` — Device Control Release

- 角色：`readwrite`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| session_id | path | 是 | string | — |

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/device-control/session/{session_id}/token` — Device Control Refresh Token

- 角色：`readwrite`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| session_id | path | 是 | string | — |

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Re-issue the bridge token for a still-current control session.
```

### `POST /v2/daily-video/device-presence` — Device Presence

- 角色：`readwrite`
- 标签：daily-video

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Host bridge reports the current ADB device list.
```

### `GET /v2/daily-video/events` — Events

- 角色：`readonly`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| cursor | query | 否 | string nullable | — |
| batchId | query | 否 | string nullable | — |
| limit | query | 否 | integer | default=50, min=1, max=100 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/daily-video/executor-grants` — Grants

- 角色：`readwrite`
- 标签：daily-video

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |

### `POST /v2/daily-video/executor-grants` — Grant

- 角色：`readwrite`
- 标签：daily-video

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/daily-video/executor/actions/{action_id}` — Action

- 角色：`readonly`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| action_id | path | 是 | string | — |
| executionSessionId | query | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/executor/actions/{action_id}/authorize-step` — Authorize

- 角色：`readwrite`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| action_id | path | 是 | string | — |

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/executor/actions/{action_id}/events` — Append Events

- 角色：`readwrite`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| action_id | path | 是 | string | — |

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/executor/actions/{action_id}/finish` — Finish

- 角色：`readwrite`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| action_id | path | 是 | string | — |

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/executor/actions/{action_id}/heartbeat` — Heartbeat

- 角色：`readwrite`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| action_id | path | 是 | string | — |

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/executor/actions/{action_id}/publication` — Start Publication

- 角色：`readwrite`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| action_id | path | 是 | string | — |

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Declare one video before upload; returns a leased publish_one action or a skip reason.
```

### `POST /v2/daily-video/executor/claim` — Claim

- 角色：`readwrite`
- 标签：daily-video

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/daily-video/executor/day-context` — Day Context

- 角色：`readonly`
- 标签：daily-video

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |

### `POST /v2/daily-video/executor/days/begin` — Begin Day

- 角色：`readwrite`
- 标签：daily-video

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/executor/days/{batch_id}/shops/{shop_pk}/commit-plan` — Commit Plan

- 角色：`readwrite`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |
| shop_pk | path | 是 | integer | — |

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/executor/days/{batch_id}/shops/{shop_pk}/inventory` — Inventory

- 角色：`readwrite`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |
| shop_pk | path | 是 | integer | — |

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/executor/days/{batch_id}/shops/{shop_pk}/probes` — Open Probe

- 角色：`readwrite`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |
| shop_pk | path | 是 | integer | — |

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/executor/days/{batch_id}/shops/{shop_pk}/scan-failed` — Scan Failed

- 角色：`readwrite`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |
| shop_pk | path | 是 | integer | — |

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/executor/days/{batch_id}/shops/{shop_pk}/scan-start` — Scan Start

- 角色：`readwrite`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |
| shop_pk | path | 是 | integer | — |

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/executor/sessions` — Register

- 角色：`readwrite`
- 标签：daily-video

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/daily-video/holds` — Holds

- 角色：`readonly`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| status | query | 否 | string nullable | — |
| cursor | query | 否 | string nullable | — |
| limit | query | 否 | integer | default=50, min=1, max=100 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/daily-video/holds/{incident_id}` — Hold

- 角色：`readonly`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| incident_id | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/holds/{incident_id}/ack` — Ack

- 角色：`readwrite`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| incident_id | path | 是 | string | — |

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/daily-video/holds/{incident_id}/request-recheck` — Recheck

- 角色：`readwrite`
- 标签：daily-video

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| incident_id | path | 是 | string | — |

请求体（必填）：`application/json` → object

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/daily-video/me` — Identity

- 角色：`readonly`
- 标签：daily-video

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |

### `GET /v2/daily-video/resources` — Resources

- 角色：`readonly`
- 标签：daily-video

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |

### `GET /v2/db/query/{schema}/{table}` — Query Database Table

- 角色：`readonly`
- 标签：db

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| schema | path | 是 | string | — |
| table | path | 是 | string | — |
| limit | query | 否 | integer | default=100, min=1, max=500 |
| offset | query | 否 | integer | default=0, min=0 |
| order_by | query | 否 | string nullable | — |
| order | query | 否 | string enum[asc, desc] | default='asc' |
| cursor | query | 否 | string nullable | — |
| include_total | query | 否 | boolean | default=True |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
读取单表的白名单列，支持精确等值过滤、排序与分页。
```

### `GET /v2/db/tables` — List Database Tables

- 角色：`readonly`
- 标签：db

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| schema | query | 否 | string nullable | maxLength=63 |
| q | query | 否 | string nullable | maxLength=127 |
| limit | query | 否 | integer nullable | min=1, max=100 |
| offset | query | 否 | integer nullable | min=0 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
按 schema 精确匹配、q 搜索表名或全名。裸 GET 保留旧版含列的完整响应。
```

### `GET /v2/db/tables/{schema}/{table}` — Describe Database Table

- 角色：`readonly`
- 标签：db

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| schema | path | 是 | string | — |
| table | path | 是 | string | — |
| limit | query | 否 | integer | default=100, min=1, max=100 |
| offset | query | 否 | integer | default=0, min=0 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
分页查看单表可读字段、类型、可空性和主键标记。
```

### `GET /v2/device-agents` — Hosts

- 角色：`admin`

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| limit | query | 否 | integer | default=50, min=1, max=100 |
| offset | query | 否 | integer | default=0, min=0 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/device-agents/enrollments` — Create Enrollment

- 角色：`admin`

请求体（必填）：`application/json` → `EnrollmentCreate`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 201 | Successful Response | `application/json` → `EnrollmentIssued` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/device-agents/register` — Register By Token

- 角色：`readwrite`

请求体（必填）：`application/json` → `TokenRegistration`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 201 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/device-agents/register/shops` — Registration Shops

- 角色：`readwrite`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |

### `GET /v2/device-agents/updates` — Release Status

- 角色：`admin`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |

### `POST /v2/device-agents/updates` — Release Control

- 角色：`admin`

请求体（必填）：`application/json` → `Rollout`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/device-agents/{agentId}` — Detail

- 角色：`admin`

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| agentId | path | 是 | string(uuid) | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `PUT /v2/device-agents/{agentId}/policy` — Assign Policy

- 角色：`admin`

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| agentId | path | 是 | string(uuid) | — |

请求体（必填）：`application/json` → `Assignment`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/device-agents/{agentId}/revoke` — Revoke

- 角色：`admin`

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| agentId | path | 是 | string(uuid) | — |

请求体（必填）：`application/json` → `Revoke`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `PUT /v2/device-agents/{agentId}/routes/{serial}` — Assign Route

- 角色：`admin`

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| agentId | path | 是 | string(uuid) | — |
| serial | path | 是 | string | pattern='^[A-Za-z0-9]{4,64}$' |

请求体（必填）：`application/json` → `Approval`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/finance/bootstrap` — Bootstrap

- 角色：`readonly`
- 标签：finance

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `Bootstrap` |

### `GET /v2/finance/components` — Components

- 角色：`readonly`
- 标签：finance

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| fx_snapshot_id | query | 否 | integer nullable | min=0, max=9223372036854775807 |
| display_currency | query | 否 | string const='CNY' nullable | — |
| all_time | query | 否 | boolean | default=False |
| start | query | 否 | string(date) nullable | — |
| end | query | 否 | string(date) nullable | — |
| shop_pk | query | 否 | string nullable | pattern='^[1-9][0-9]{0,18}$' |
| as_of | query | 是 | string(date-time) | — |
| currency | query | 是 | string | pattern='^[A-Z]{3}$' |
| payout_id | query | 否 | string nullable | minLength=1, maxLength=128 |
| statement_id | query | 否 | string nullable | minLength=1, maxLength=128 |
| limit | query | 否 | integer nullable | min=1, max=100 |
| cursor | query | 否 | string nullable | — |
| direction | query | 否 | string enum[asc, desc] nullable | — |
| q | query | 否 | string nullable | minLength=1, maxLength=128 |
| category | query | 否 | string nullable | — |
| nonzero | query | 否 | boolean nullable | — |
| sort | query | 否 | string enum[sourceOrder, paid, processing, nonzeroCount] nullable | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `ComponentList` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/finance/lookup` — Lookup

- 角色：`readonly`
- 标签：finance

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| fx_snapshot_id | query | 否 | integer nullable | min=0, max=9223372036854775807 |
| display_currency | query | 否 | string const='CNY' nullable | — |
| shop_pk | query | 否 | string nullable | pattern='^[1-9][0-9]{0,18}$' |
| as_of | query | 是 | string(date-time) | — |
| q | query | 是 | string | minLength=1, maxLength=128 |
| entity | query | 否 | string enum[PAYOUT, STATEMENT, ORDER, TRANSACTION] nullable | — |
| limit | query | 否 | integer nullable | min=1, max=100 |
| cursor | query | 否 | string nullable | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `HitList` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/finance/order` — Order

- 角色：`readonly`
- 标签：finance

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| fx_snapshot_id | query | 否 | integer nullable | min=0, max=9223372036854775807 |
| display_currency | query | 否 | string const='CNY' nullable | — |
| shop_pk | query | 是 | string | pattern='^[1-9][0-9]{0,18}$' |
| as_of | query | 是 | string(date-time) | — |
| order_id | query | 是 | string | minLength=1, maxLength=128 |
| currency | query | 是 | string | pattern='^[A-Z]{3}$' |
| include_adjustments | query | 否 | boolean nullable | — |
| limit | query | 否 | integer nullable | min=1, max=100 |
| cursor | query | 否 | string nullable | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `OrderDetail` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/finance/orders` — Orders

- 角色：`readonly`
- 标签：finance

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| fx_snapshot_id | query | 否 | integer nullable | min=0, max=9223372036854775807 |
| display_currency | query | 否 | string const='CNY' nullable | — |
| all_time | query | 否 | boolean | default=False |
| start | query | 否 | string(date) nullable | — |
| end | query | 否 | string(date) nullable | — |
| shop_pk | query | 否 | string nullable | pattern='^[1-9][0-9]{0,18}$' |
| as_of | query | 是 | string(date-time) | — |
| currency | query | 是 | string | pattern='^[A-Z]{3}$' |
| payout_id | query | 否 | string nullable | minLength=1, maxLength=128 |
| statement_id | query | 否 | string nullable | minLength=1, maxLength=128 |
| limit | query | 否 | integer nullable | min=1, max=100 |
| cursor | query | 否 | string nullable | — |
| direction | query | 否 | string enum[asc, desc] nullable | — |
| q | query | 否 | string nullable | minLength=1, maxLength=128 |
| status | query | 否 | string enum[PAID, PROCESSING, MIXED, OTHER, INCOMPLETE] nullable | — |
| sort | query | 否 | string enum[orderTime, paidNet, processingNet] nullable | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `OrderList` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/finance/overview` — Overview

- 角色：`readonly`
- 标签：finance

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| fx_snapshot_id | query | 否 | integer nullable | min=0, max=9223372036854775807 |
| display_currency | query | 否 | string const='CNY' nullable | — |
| all_time | query | 否 | boolean | default=False |
| start | query | 否 | string(date) nullable | — |
| end | query | 否 | string(date) nullable | — |
| shop_pk | query | 否 | string nullable | pattern='^[1-9][0-9]{0,18}$' |
| as_of | query | 是 | string(date-time) | — |
| currency | query | 是 | string | pattern='^[A-Z]{3}$' |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `Overview` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/finance/payout` — Payout

- 角色：`readonly`
- 标签：finance

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| fx_snapshot_id | query | 否 | integer nullable | min=0, max=9223372036854775807 |
| display_currency | query | 否 | string const='CNY' nullable | — |
| shop_pk | query | 是 | string | pattern='^[1-9][0-9]{0,18}$' |
| as_of | query | 是 | string(date-time) | — |
| payout_id | query | 是 | string | minLength=1, maxLength=128 |
| limit | query | 否 | integer nullable | min=1, max=100 |
| cursor | query | 否 | string nullable | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `PayoutDetail` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/finance/payouts` — Payouts

- 角色：`readonly`
- 标签：finance

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| fx_snapshot_id | query | 否 | integer nullable | min=0, max=9223372036854775807 |
| display_currency | query | 否 | string const='CNY' nullable | — |
| all_time | query | 否 | boolean | default=False |
| start | query | 否 | string(date) nullable | — |
| end | query | 否 | string(date) nullable | — |
| shop_pk | query | 否 | string nullable | pattern='^[1-9][0-9]{0,18}$' |
| as_of | query | 是 | string(date-time) | — |
| currency | query | 是 | string | pattern='^[A-Z]{3}$' |
| limit | query | 否 | integer nullable | min=1, max=100 |
| cursor | query | 否 | string nullable | — |
| direction | query | 否 | string enum[asc, desc] nullable | — |
| q | query | 否 | string nullable | minLength=1, maxLength=128 |
| status | query | 否 | string enum[PAID, PROCESSING, FAILED, OTHER, UNKNOWN] nullable | — |
| check | query | 否 | string enum[MATCH, AMOUNT_MISMATCH, MISSING_AMOUNT, CURRENCY_MISMATCH, NO_BILLS, INCOMPARABLE] nullable | — |
| sort | query | 否 | string enum[paidAt, settlementAmount, delta, absDelta] nullable | — |
| currency_basis | query | 否 | string enum[SETTLEMENT, PAYMENT] nullable | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `PayoutList` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/finance/statement` — Statement

- 角色：`readonly`
- 标签：finance

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| fx_snapshot_id | query | 否 | integer nullable | min=0, max=9223372036854775807 |
| display_currency | query | 否 | string const='CNY' nullable | — |
| shop_pk | query | 是 | string | pattern='^[1-9][0-9]{0,18}$' |
| as_of | query | 是 | string(date-time) | — |
| statement_id | query | 是 | string | minLength=1, maxLength=128 |
| limit | query | 否 | integer nullable | min=1, max=100 |
| cursor | query | 否 | string nullable | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `StatementDetail` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/finance/statements` — Statements

- 角色：`readonly`
- 标签：finance

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| fx_snapshot_id | query | 否 | integer nullable | min=0, max=9223372036854775807 |
| display_currency | query | 否 | string const='CNY' nullable | — |
| all_time | query | 否 | boolean | default=False |
| start | query | 否 | string(date) nullable | — |
| end | query | 否 | string(date) nullable | — |
| shop_pk | query | 否 | string nullable | pattern='^[1-9][0-9]{0,18}$' |
| as_of | query | 是 | string(date-time) | — |
| currency | query | 是 | string | pattern='^[A-Z]{3}$' |
| payout_id | query | 否 | string nullable | minLength=1, maxLength=128 |
| limit | query | 否 | integer nullable | min=1, max=100 |
| cursor | query | 否 | string nullable | — |
| direction | query | 否 | string enum[asc, desc] nullable | — |
| q | query | 否 | string nullable | minLength=1, maxLength=128 |
| status | query | 否 | string enum[PAID, PROCESSING, FAILED, OTHER, UNKNOWN] nullable | — |
| check | query | 否 | string enum[MATCH, AMOUNT_MISMATCH, MISSING_AMOUNT, UNVERIFIED, NO_DETAILS, COUNT_MISMATCH, BILL_ISSUE] nullable | — |
| link | query | 否 | string enum[LINKED, WAITING, NO_REFERENCE] nullable | — |
| sort | query | 否 | string enum[statementTime, net, delta] nullable | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `StatementList` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/finance/transaction` — Transaction

- 角色：`readonly`
- 标签：finance

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| fx_snapshot_id | query | 否 | integer nullable | min=0, max=9223372036854775807 |
| display_currency | query | 否 | string const='CNY' nullable | — |
| shop_pk | query | 是 | string | pattern='^[1-9][0-9]{0,18}$' |
| as_of | query | 是 | string(date-time) | — |
| statement_id | query | 是 | string | minLength=1, maxLength=128 |
| transaction_id | query | 是 | string | minLength=1, maxLength=128 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `TransactionDetail` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/finance/transactions` — Transactions

- 角色：`readonly`
- 标签：finance

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| fx_snapshot_id | query | 否 | integer nullable | min=0, max=9223372036854775807 |
| display_currency | query | 否 | string const='CNY' nullable | — |
| all_time | query | 否 | boolean | default=False |
| start | query | 否 | string(date) nullable | — |
| end | query | 否 | string(date) nullable | — |
| shop_pk | query | 否 | string nullable | pattern='^[1-9][0-9]{0,18}$' |
| as_of | query | 是 | string(date-time) | — |
| currency | query | 是 | string | pattern='^[A-Z]{3}$' |
| payout_id | query | 否 | string nullable | minLength=1, maxLength=128 |
| statement_id | query | 否 | string nullable | minLength=1, maxLength=128 |
| limit | query | 否 | integer nullable | min=1, max=100 |
| cursor | query | 否 | string nullable | — |
| direction | query | 否 | string enum[asc, desc] nullable | — |
| q | query | 否 | string nullable | minLength=1, maxLength=128 |
| status | query | 否 | string enum[PAID, PROCESSING, FAILED, OTHER, UNKNOWN] nullable | — |
| type | query | 否 | string nullable | — |
| component_code | query | 否 | string nullable | minLength=1, maxLength=128 |
| nonzero | query | 否 | boolean nullable | — |
| sort | query | 否 | string enum[statementTime, net, selectedAmount] nullable | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `TransactionList` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/fx/convert` — Convert Fx

- 角色：`readonly`
- 标签：fx

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| amount | query | 是 | number \| string | — |
| from_code | query | 是 | string | minLength=3, maxLength=12 |
| to_code | query | 是 | string | minLength=3, maxLength=12 |
| base_code | query | 否 | string | default='USD', minLength=3, maxLength=12 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `FxConvertOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Convert ``amount`` from ``from_code`` to ``to_code`` using the
latest cached snapshot for ``base_code`` — pure local math, zero
upstream requests.

404 when fx.sync has not fetched a snapshot for ``base_code`` yet;
400 when either currency code has no cached rate.
```

### `GET /v2/fx/latest` — Latest Fx

- 角色：`readonly`
- 标签：fx

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| base_code | query | 否 | string | default='USD', minLength=3, maxLength=12 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `FxLatestOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Full latest rate map (1 unit of base_code in every target code).

Rates are JSON strings (Decimal, 8 dp). ``stale`` is true when the
upstream has refreshed past the stored horizon but fx.sync has not
refetched yet — clients should treat stale data as approximate.
```

### `GET /v2/github-downloads/files/{ticket}` — Download

- 角色：`admin`
- 标签：GitHub

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| ticket | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `HEAD /v2/github-downloads/files/{ticket}` — Download

- 角色：`admin`
- 标签：GitHub

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| ticket | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/github-downloads/resolve` — Resolve

- 角色：`admin`
- 标签：GitHub

请求体（必填）：`application/json` → `Resolve`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `Result` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/github-downloads/tokens` — Tokens

- 角色：`admin`
- 标签：GitHub

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → array<object> |

### `POST /v2/github-downloads/tokens` — Issue

- 角色：`admin`
- 标签：GitHub

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |

### `POST /v2/github-downloads/tokens/{token_id}/revoke` — Revoke

- 角色：`admin`
- 标签：GitHub

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| token_id | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 204 | Successful Response | — |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/github-git/{owner}/{repo}.git/git-upload-pack` — Git Fetch

- 角色：`admin`
- 标签：GitHub

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| owner | path | 是 | string | — |
| repo | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/github-git/{owner}/{repo}.git/info/refs` — Git Fetch

- 角色：`admin`
- 标签：GitHub

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| owner | path | 是 | string | — |
| repo | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/intercept/config` — Get Config For Plugin

- 角色：`readonly`
- 标签：intercept

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |

说明：

```text
配置下发（插件用）
```

### `GET /v2/intercept/configs` — List Configs

- 角色：`readwrite`
- 标签：intercept

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| enabled | query | 否 | boolean nullable | — |
| domain | query | 否 | string nullable | — |
| limit | query | 否 | integer | default=100, min=1, max=500 |
| offset | query | 否 | integer | default=0, min=0 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
查询配置列表
```

### `POST /v2/intercept/configs` — Create Config

- 角色：`readwrite`
- 标签：intercept

请求体（必填）：`application/json` → `InterceptConfigIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 201 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
创建配置
```

### `POST /v2/intercept/configs/batch` — Batch Configs

- 角色：`readwrite`
- 标签：intercept

请求体（必填）：`application/json` → `InterceptConfigBatch`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
批量操作
```

### `GET /v2/intercept/configs/export` — Export Configs

- 角色：`readwrite`
- 标签：intercept

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |

说明：

```text
导出配置
```

### `POST /v2/intercept/configs/import` — Import Configs

- 角色：`readwrite`
- 标签：intercept

请求体（必填）：`application/json` → `InterceptConfigImport`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
批量导入配置
```

### `GET /v2/intercept/configs/{config_id}` — Get Config

- 角色：`readwrite`
- 标签：intercept

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| config_id | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
查询单个配置
```

### `PUT /v2/intercept/configs/{config_id}` — Update Config

- 角色：`readwrite`
- 标签：intercept

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| config_id | path | 是 | integer | — |

请求体（必填）：`application/json` → `InterceptConfigIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
更新配置
```

### `DELETE /v2/intercept/configs/{config_id}` — Delete Config

- 角色：`readwrite`
- 标签：intercept

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| config_id | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
删除配置
```

### `PATCH /v2/intercept/configs/{config_id}/toggle` — Toggle Config

- 角色：`readwrite`
- 标签：intercept

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| config_id | path | 是 | integer | — |

请求体（必填）：`application/json` → `InterceptConfigToggle`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
启停用配置
```

### `GET /v2/intercept/requests` — List Requests

- 角色：`readonly`
- 标签：intercept

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| limit | query | 否 | integer | default=100, min=1, max=500 |
| offset | query | 否 | integer | default=0, min=0 |
| seller_id | query | 否 | string nullable | — |
| endpoint_host | query | 否 | string nullable | — |
| endpoint_path | query | 否 | string nullable | — |
| is_whitelisted | query | 否 | boolean nullable | — |
| method | query | 否 | string nullable | — |
| status | query | 否 | integer nullable | — |
| hasError | query | 否 | boolean nullable | — |
| from | query | 否 | string nullable | — |
| to | query | 否 | string nullable | — |
| allTime | query | 否 | boolean | default=False |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
查询拦截记录（列表只读元数据，不拉取 headers/body 等大 JSON）。
```

### `GET /v2/intercept/requests/stats` — Get Requests Stats

- 角色：`readonly`
- 标签：intercept

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| days | query | 否 | integer | default=7, min=1, max=31 |
| seller_id | query | 否 | string nullable | — |
| endpoint_host | query | 否 | string nullable | — |
| endpoint_path | query | 否 | string nullable | — |
| is_whitelisted | query | 否 | boolean nullable | — |
| method | query | 否 | string nullable | — |
| status | query | 否 | integer nullable | — |
| hasError | query | 否 | boolean nullable | — |
| from | query | 否 | string nullable | — |
| to | query | 否 | string nullable | — |
| allTime | query | 否 | boolean | default=False |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
获取拦截统计
```

### `GET /v2/intercept/requests/{request_id}` — Get Request

- 角色：`readonly`
- 标签：intercept

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| request_id | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
查询单条记录
```

### `POST /v2/intercept/sync` — Sync Intercepted Requests

- 角色：`readwrite`
- 标签：intercept

请求体（必填）：`application/json` → `InterceptSyncRequest`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
数据同步（插件用）
```

### `GET /v2/llm-context` — Self-describing system + data dictionary for LLM agents

- 角色：`readonly`
- 标签：llm-context

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| format | query | 否 | string | default='md', pattern='^(md\|markdown\|json)$' |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Return the business guide and a table directory for the current caller.
```

### `GET /v2/media/assets` — List Assets

- 角色：`readonly`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| kind | query | 否 | string nullable | — |
| status | query | 否 | `AssetStatus` | — |
| keyword | query | 否 | string nullable | maxLength=120 |
| tag | query | 否 | string nullable | — |
| digitalHumanId | query | 否 | integer nullable | min=1 |
| excludeDigitalHumanId | query | 否 | integer nullable | min=1 |
| packId | query | 否 | integer nullable | min=1 |
| excludePackId | query | 否 | integer nullable | min=1 |
| limit | query | 否 | integer | default=50, min=1, max=200 |
| offset | query | 否 | integer | default=0, min=0 |
| cursor | query | 否 | string nullable | maxLength=256 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `AssetListOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
List live assets with optional filters and a total count.
```

### `GET /v2/media/assets/tags` — List Asset Tags

- 角色：`readonly`
- 标签：media

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → array<string> |

说明：

```text
Read tag candidates from ready, undeleted assets.
```

### `POST /v2/media/assets/upload-url` — Create Upload Url

- 角色：`readwrite`
- 标签：media

请求体（必填）：`application/json` → `tts_erp_v2__api__v2__media___schemas__UploadUrlIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 201 | Successful Response | `application/json` → `tts_erp_v2__api__v2__media___schemas__UploadUrlOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Issue a presigned PUT URL so the browser can upload straight to MinIO.
```

### `GET /v2/media/assets/{asset_id}` — Get Asset Detail

- 角色：`readonly`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| asset_id | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `AssetDetailOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Return one asset with a read URL and its live persona references.
```

### `PATCH /v2/media/assets/{asset_id}` — Update Asset

- 角色：`readwrite`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| asset_id | path | 是 | integer | — |

请求体（必填）：`application/json` → `AssetUpdateIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `AssetOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Edit the human-readable metadata of one asset.
```

### `DELETE /v2/media/assets/{asset_id}` — Delete Asset

- 角色：`readwrite`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| asset_id | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 204 | Successful Response | — |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Reject referenced assets, otherwise delete their metadata and object.
```

### `POST /v2/media/assets/{asset_id}/caption/confirm` — Confirm Caption

- 角色：`readwrite`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| asset_id | path | 是 | integer | — |

请求体（必填）：`application/json` → `CaptionUploadIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `AssetOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/media/assets/{asset_id}/caption/upload-url` — Create Caption Upload Url

- 角色：`readwrite`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| asset_id | path | 是 | integer | — |

请求体（必填）：`application/json` → `CaptionUploadIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 201 | Successful Response | `application/json` → `CaptionUploadOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/media/assets/{asset_id}/confirm` — Confirm Upload

- 角色：`readwrite`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| asset_id | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `tts_erp_v2__api__v2__media___schemas__ConfirmOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
HEAD the object; a size match flips the asset to ``ready``.
```

### `GET /v2/media/digital-humans` — List Digital Humans

- 角色：`readonly`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| keyword | query | 否 | string nullable | maxLength=120 |
| status | query | 否 | `DigitalHumanStatus` | — |
| limit | query | 否 | integer | default=50, min=1, max=200 |
| offset | query | 否 | integer | default=0, min=0 |
| cursor | query | 否 | string nullable | maxLength=256 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → array<`DigitalHumanOut`> \| `DigitalHumanPageOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
List live personas with their linked asset ids.
```

### `POST /v2/media/digital-humans` — Create Digital Human

- 角色：`readwrite`
- 标签：media

请求体（必填）：`application/json` → `DigitalHumanIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 201 | Successful Response | `application/json` → `DigitalHumanOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Create one persona record.
```

### `GET /v2/media/digital-humans/{digital_human_id}` — Get Digital Human

- 角色：`readonly`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| digital_human_id | path | 是 | integer | — |
| includeAssets | query | 否 | boolean | default=True |
| includePackVideos | query | 否 | boolean | default=False |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `DigitalHumanDetailOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Return one persona with the full asset records it references.
```

### `PATCH /v2/media/digital-humans/{digital_human_id}` — Update Digital Human

- 角色：`readwrite`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| digital_human_id | path | 是 | integer | — |

请求体（必填）：`application/json` → `DigitalHumanUpdateIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `DigitalHumanOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Edit one persona.
```

### `DELETE /v2/media/digital-humans/{digital_human_id}` — Delete Digital Human

- 角色：`readwrite`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| digital_human_id | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 204 | Successful Response | — |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Soft-delete one persona and drop its asset links.

The assets themselves stay in the global pool — deleting a persona never
destroys media.
```

### `POST /v2/media/digital-humans/{digital_human_id}/assets` — Link Asset

- 角色：`readwrite`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| digital_human_id | path | 是 | integer | — |

请求体（必填）：`application/json` → `LinkAssetIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `DigitalHumanOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Attach one asset to one persona. Idempotent.
```

### `POST /v2/media/digital-humans/{digital_human_id}/assets/batch-remove` — Unlink Assets

- 角色：`readwrite`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| digital_human_id | path | 是 | integer | — |

请求体（必填）：`application/json` → `UnlinkAssetsIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 204 | Successful Response | — |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Remove multiple links in one transaction. Repeating the request is safe.
```

### `DELETE /v2/media/digital-humans/{digital_human_id}/assets/{asset_id}` — Unlink Asset

- 角色：`readwrite`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| digital_human_id | path | 是 | integer | — |
| asset_id | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 204 | Successful Response | — |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Detach one asset from one persona. Idempotent.
```

### `POST /v2/media/digital-humans/{digital_human_id}/packs` — Attach Pack

- 角色：`readwrite`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| digital_human_id | path | 是 | integer | — |

请求体（必填）：`application/json` → `PackLinkIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `PackOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `DELETE /v2/media/digital-humans/{digital_human_id}/packs/{pack_id}` — Detach Pack

- 角色：`readwrite`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| digital_human_id | path | 是 | integer | — |
| pack_id | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 204 | Successful Response | — |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/media/packs` — List Packs

- 角色：`readonly`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| digitalHumanId | query | 否 | integer nullable | min=1 |
| excludeDigitalHumanId | query | 否 | integer nullable | min=1 |
| category | query | 否 | string nullable | maxLength=80 |
| keyword | query | 否 | string nullable | maxLength=120 |
| cursor | query | 否 | string | default='', maxLength=2048 |
| limit | query | 否 | integer | default=12, min=1, max=200 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `PackPageOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/media/packs` — Create Pack

- 角色：`readwrite`
- 标签：media

请求体（必填）：`application/json` → `PackCreateIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 201 | Successful Response | `application/json` → `PackOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/media/packs/categories` — List Pack Categories

- 角色：`readonly`
- 标签：media

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → array<string> |

### `GET /v2/media/packs/{pack_id}` — Get Pack

- 角色：`readonly`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| pack_id | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `PackOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/media/packs/{pack_id}/videos` — List Pack Videos

- 角色：`readonly`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| pack_id | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `PackVideoListOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/media/packs/{pack_id}/videos` — Add Videos

- 角色：`readwrite`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| pack_id | path | 是 | integer | — |

请求体（必填）：`application/json` → `PackVideosIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `PackOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `PUT /v2/media/packs/{pack_id}/videos/order` — Reorder Videos

- 角色：`readwrite`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| pack_id | path | 是 | integer | — |

请求体（必填）：`application/json` → `PackVideosIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `PackVideoListOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `DELETE /v2/media/packs/{pack_id}/videos/{asset_id}` — Remove Video

- 角色：`readwrite`
- 标签：media

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| pack_id | path | 是 | integer | — |
| asset_id | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 204 | Successful Response | — |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/oauth/tiktok/authorize` — Start TikTok seller authorization

- 角色：`readonly`
- 标签：oauth-tiktok

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| redirect_to | query | 否 | string nullable | — |
| shop_pk | query | 是 | integer | exclusiveMin=0 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Create a single-use authorization link for this shop's own App.
```

### `GET /v2/oauth/tiktok/callback` — TikTok OAuth redirect target (public)

- 角色：公开（豁免）
- 标签：oauth-tiktok

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| code | query | 否 | string nullable | — |
| state | query | 否 | string nullable | — |
| error | query | 否 | string nullable | — |
| format | query | 否 | string nullable | — |
| app_key | query | 否 | string nullable | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Handle TikTok's redirect after the seller approves/rejects.

**Public** — TikTok hits this URL (browser redirect), so it is in
the auth-middleware exempt list and needs no API key.

Success: state validated + consumed, auth_code exchanged, and the
``integration.credentials`` + ``commerce.shops`` rows upserted.
The sync worker picks the new shop up automatically on its next
tick (it fans out over credentials rows).
```

### `GET /v2/oauth/tiktok/onboard` — 新店授权控制台页 (HTML)

- 角色：`readonly`
- 标签：oauth-tiktok

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

说明：

```text
Readonly instructions; the existing shop workbench owns authorization.
```

### `POST /v2/order-sync/dumps` — Post Dumps

- 角色：`readwrite`
- 标签：order-sync

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |

说明：

```text
接收 dump → 解析 → 写业务表，并记录 plugin_logs 健康日志。
```

### `POST /v2/order-sync/has-data` — Post Has Data

- 角色：`readwrite`
- 标签：order-sync

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |

说明：

```text
批量查业务表存在性。

插件拿到 id 列表后，一次请求查出哪些已有数据，只对缺失的发 TikTok 请求。
```

### `POST /v2/order-sync/reconcile` — Post Reconcile

- 角色：`readwrite`
- 标签：order-sync

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |

说明：

```text
统一返回订单增量校验锚点和物流可恢复同步候选。
```

### `GET /v2/pages/ad-daily` — Ad Daily Page

- 角色：`readonly`
- 标签：ad-daily

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

说明：

```text
Render after the existing readonly/page-permission gates.
```

### `GET /v2/pages/after-sales` — After Sales Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

说明：

```text
售后管理页：退货/取消/退款案例列表浏览（含售后原因）。

功能：按店铺/类型/状态/原因筛选售后案例，分页浏览；数据 API 为
/v2/after-sales/*（数据源自 after_sales.cases / case_lines，由
tiktok.after_sales 同步任务每 15 分钟更新）。
已迁移内容在 frontend/src/pages/after-sales/。
```

### `GET /v2/pages/alibaba-refunds` — Alibaba Refunds Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

### `GET /v2/pages/bi-cockpit` — Bi Cockpit Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

说明：

```text
经营驾驶舱；窗口汇总、日趋势与店铺拆分均由 /v2/bi/cockpit 服务端计算。
```

### `GET /v2/pages/daily-video` — Daily Video Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

### `GET /v2/pages/daily-video-devices` — Daily Video Devices Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

说明：

```text
设备绑定管理页：店铺 ↔ 发布设备序列号的绑定、改绑与启停。
```

### `GET /v2/pages/dashboard` — Dashboard Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

说明：

```text
主页仪表板 — 快速导航 + 店铺概览 + 数据摘要。

用途：运营入口页，提供：
1. 快速跳转到三个现有页面（采购工作台/ROI 看板/店铺注册）
2. 已注册店铺列表（精简版）
3. 关键业务指标摘要（待录成本/SPU 总数/店铺数量）
4. 系统状态指示

设计风格：延续工业操作台视觉语言（暖纸/等宽/细线），
但更轻量 — 卡片式布局，适合快速扫描和点击。
```

### `GET /v2/pages/digital-humans` — Digital Humans Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

说明：

```text
Digital human (persona) console: manage personas and their assets.
```

### `GET /v2/pages/finance` — Finance Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

### `GET /v2/pages/focused-spus` — Focused Spus Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

说明：

```text
Shared React profitability page; all business values remain API-owned.
```

### `GET /v2/pages/github-download` — Github Download Page

- 角色：`admin`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

### `GET /v2/pages/intercept-configs` — Intercept Configs Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |

说明：

```text
拦截配置管理页面。

功能：配置列表、新增/编辑弹窗、批量操作、导入导出、筛选分页。
行为在 frontend/src/pages/intercept-configs/。
```

### `GET /v2/pages/intercept-requests` — Intercept Requests Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |

说明：

```text
拦截记录查询页面。

功能：记录列表、详情弹窗、筛选（域名/路径/状态码/白名单/时间）、分页。
行为在 frontend/src/pages/intercept-requests/。
```

### `GET /v2/pages/intercept-stats` — Intercept Stats Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

说明：

```text
拦截统计概览页面。

功能：总览统计卡片、按域名/方法/状态码分布、最近 7 天每日趋势。
已迁移内容在 frontend/src/pages/intercept-stats/。
```

### `GET /v2/pages/manual-costs` — Manual Costs Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

说明：

```text
Manual cost workbench; existing APIs own identities, currency and persistence.
```

### `GET /v2/pages/media-assets` — Media Assets Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

说明：

```text
Global media asset library: upload, browse, preview and delete media.
```

### `GET /v2/pages/runninghub` — Runninghub Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

说明：

```text
Outfit generation uses the shared authorized application shell.
```

### `GET /v2/pages/runtime-configs` — Runtime Configs Page

- 角色：`readwrite`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

说明：

```text
Versioned runtime configuration and encrypted secret-reference console.
```

### `GET /v2/pages/shops` — Shops Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

说明：

```text
店铺注册台（feature/shop-registration）。

用途：Chrome 插件同步的店铺没有 API credential，OAuth callback 不会给
它们建 commerce.shops 行，spu-roi 等 LEFT JOIN shops 的查询关联不上。
本页让运营人工注册这类店铺（credential_id=NULL, status='registered'）。
注册只影响查询关联，数据同步不依赖注册状态。

两段式：注册表单 / 已注册列表（GET /v2/commerce/channel-accounts）。
已迁移行为在 frontend/src/pages/shops/；写入端点 POST /v2/admin/shops/register 要 readwrite
会话（readonly 会话降级只读展示）。注：「待注册候选」section 已于
2026-10-31：候选端点移除；插件直接登记 commerce.shops 元数据。
```

### `GET /v2/pages/spu-roi` — Spu Roi Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

说明：

```text
Shared React profitability page; all business values remain API-owned.
```

### `GET /v2/pages/sync-jobs` — Sync Jobs Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

说明：

```text
定时任务管理页：启停周期调度，或手动触发系统/店铺级任务。
```

### `GET /v2/pages/users` — Users Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

说明：

```text
用户管理（设计 §9）：用户 + 角色权限两页签。

入口受 ``page:users`` 权限点控制（access 层按路由判定）；页面行为在
frontend/src/pages/users/，数据 API 为 /v2/users* 与 /v2/roles*。
```

### `GET /v2/pages/video-generation` — Video Generation Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

### `GET /v2/pages/video-qc` — Video Qc Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

### `GET /v2/pages/video-search` — Video Search Page

- 角色：`readonly`
- 标签：pages

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `text/html` → string |

### `POST /v2/plugin/shops/discover` — Discover Shop

- 角色：`readwrite`
- 标签：plugin-shops

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |

### `GET /v2/plugin/shops/{shop_id}` — Get Plugin Shop

- 角色：`readwrite`
- 标签：plugin-shops

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| shop_id | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/plugin/shops/{shop_id}/telemetry` — Monitor Telemetry

- 角色：`readwrite`
- 标签：plugin-shops

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| shop_id | path | 是 | string | pattern='^[0-9]{1,64}$' |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 204 | Successful Response | — |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/reporting/ad-daily` — List Ad Daily

- 角色：`readonly`
- 标签：ad-daily

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| seller_id | query | 否 | string nullable | maxLength=128 |
| advertiser_id | query | 否 | string nullable | maxLength=128 |
| endpoint | query | 否 | string nullable | maxLength=512 |
| day_from | query | 否 | string(date) nullable | — |
| day_to | query | 否 | string(date) nullable | — |
| q | query | 否 | string nullable | maxLength=200 |
| sort | query | 否 | string | default='day', maxLength=32 |
| order | query | 否 | string | default='desc', maxLength=8 |
| limit | query | 否 | integer | default=50, min=1, max=500 |
| offset | query | 否 | integer | default=0, min=0 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
List source-shaped daily ad rows, sortable by any table header.

``q`` is a literal substring search across campaign and product IDs.  Summary
values cover the full filtered set, not only the current page.

``sort`` must be one of :data:`_SORT_COLUMNS` and ``order`` must be ``asc``
or ``desc``; anything else is a 422 (see :func:`_order_clause`).
```

### `GET /v2/reporting/ad-daily/options` — Ad Daily Options

- 角色：`readonly`
- 标签：ad-daily

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |

说明：

```text
Return registered/observed shops and ad metadata regardless of OAuth.

Registered TikTok shops without ad rows have a zero count. Observed Sellers
remain searchable even when no matching shop metadata has been registered.
Route-level authentication and readonly access remain required.
```

### `GET /v2/reporting/coverage` — Coverage Report

- 角色：`readonly`
- 标签：reporting

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `CoverageReport` |

说明：

```text
Aggregate coverage / health snapshot.
```

### `GET /v2/reporting/focused-spus/{shop_pk}` — Get Focused Spus

- 角色：`readonly`
- 标签：focused-spus

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| shop_pk | path | 是 | integer | — |
| q | query | 否 | string nullable | maxLength=200 |
| limit | query | 否 | integer | default=50, min=1, max=500 |
| offset | query | 否 | integer | default=0, min=0 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `FocusedSpuPageOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `PATCH /v2/reporting/focused-spus/{shop_pk}` — Patch Focused Spus

- 角色：`readwrite`
- 标签：focused-spus

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| shop_pk | path | 是 | integer | — |

请求体（必填）：`application/json` → `FocusedSpuPatchIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `FocusedSpuPatchOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/reporting/missing-cost-products` — List Missing Cost Products

- 角色：`readonly`
- 标签：reporting

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| shop_pk | query | 否 | integer nullable | min=1 |
| limit | query | 否 | integer | default=200, min=1, max=500 |
| offset | query | 否 | integer | default=0, min=0 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Active SPUs without an effective purchase price.

Returns the table backing the manual-costs page form. The page
polls this endpoint with the operator's bearer token.

Extended per docs/archive/procurement-ui-redesign.md §3.5: the body is
now an object ``{items: [...], total_missing_photo: int}``. Each
item carries ``missing_photo`` (bool). Back-compat: existing
consumers that ignore the wrapper and read row fields keep working
because the per-row shape is unchanged.

``shop_pk`` scopes the list to one shop; when omitted,
the response spans all shops (legacy behaviour, used by the global
test_auth_login.py probe).
```

### `GET /v2/reporting/purchase-prices` — List Purchase Prices

- 角色：`readonly`
- 标签：reporting

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| shop_pk | query | 否 | integer nullable | min=1 |
| q | query | 否 | string nullable | maxLength=200 |
| limit | query | 否 | integer | default=50, min=1, max=500 |
| offset | query | 否 | integer | default=0, min=0 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Recently filed manual costs (newest first) — the 最近提交 tab.

Reads ``procurement.manual_product_costs`` directly, so a submission
appears immediately without any scheduled rebuild.

``shop_pk`` scopes to one shop; omit for all shops.
```

### `POST /v2/reporting/purchase-prices` — Submit Purchase Price

- 角色：`readwrite`
- 标签：reporting

请求体（必填）：`application/json` → `PurchasePriceIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 201 | Successful Response | `application/json` → `PurchasePriceOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Operator-entered unit cost for one SPU. Requires readwrite.

Resolves the matching ``spu_pk`` / ``spu_id`` pair, or an unambiguous
legacy external-only identity. Never chooses an arbitrary shop's first
matching row. Existing effective rows are closed and a new history row
appended only after this identity check and the shared per-SPU lock.

CSRF guard: session-cookie auth is auto-attached by the browser, so
every cookie-authed mutating request must carry the
``X-Requested-With: tts-erp`` custom header (the browser SOP blocks
cross-origin JS from setting it). Bearer-authed API clients are
exempt — they pick the header themselves and the request is
already a deliberate cross-site call.
```

### `POST /v2/reporting/purchase-prices/import` — Import Prices

- 角色：`readwrite`
- 标签：reporting

请求体（必填）：`application/json` → object
请求体（必填）：`application/vnd.openxmlformats-officedocument.spreadsheetml.sheet` → string(binary)

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 201 | Successful Response | `application/json` → object |

### `POST /v2/reporting/purchase-prices/import/confirm` — Confirm Import

- 角色：`readwrite`
- 标签：reporting
- 已标记 deprecated

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| fingerprint | query | 是 | string | minLength=64, maxLength=64, pattern='^[a-f0-9]{64}$' |

请求体（必填）：`application/json` → object
请求体（必填）：`application/vnd.openxmlformats-officedocument.spreadsheetml.sheet` → string(binary)

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 201 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/reporting/purchase-prices/import/preview` — Preview Import

- 角色：`readwrite`
- 标签：reporting
- 已标记 deprecated

请求体（必填）：`application/json` → object
请求体（必填）：`application/vnd.openxmlformats-officedocument.spreadsheetml.sheet` → string(binary)

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |

### `GET /v2/roles` — List Roles

- 角色：`readwrite`
- 标签：users

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |

### `POST /v2/roles` — Create Role

- 角色：`readwrite`
- 标签：users

请求体（必填）：`application/json` → `RoleCreate`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 201 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `PATCH /v2/roles/{code}` — Patch Role

- 角色：`readwrite`
- 标签：users

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| code | path | 是 | string | — |

请求体（必填）：`application/json` → `RolePatch`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `DELETE /v2/roles/{code}` — Delete Role

- 角色：`readwrite`
- 标签：users

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| code | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/runninghub/account` — Account

- 角色：`readwrite`
- 标签：runninghub

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |

### `GET /v2/runninghub/batches` — Batches

- 角色：`readonly`
- 标签：runninghub

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| limit | query | 否 | integer | default=30, min=1, max=100 |
| offset | query | 否 | integer | default=0, min=0 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/runninghub/batches` — Add Batch

- 角色：`readwrite`
- 标签：runninghub

请求体（必填）：`application/json` → `BatchIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 201 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/runninghub/batches/{batch_id}` — Batch Detail

- 角色：`readonly`
- 标签：runninghub

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/runninghub/batches/{batch_id}/continue` — Continue Batch

- 角色：`readwrite`
- 标签：runninghub

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |

请求体（必填）：`application/json` → `StartIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/runninghub/batches/{batch_id}/export` — Export

- 角色：`readonly`
- 标签：runninghub

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/runninghub/batches/{batch_id}/jobs` — Jobs

- 角色：`readonly`
- 标签：runninghub

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |
| limit | query | 否 | integer | default=100, min=1, max=500 |
| offset | query | 否 | integer | default=0, min=0 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/runninghub/batches/{batch_id}/terminate` — Terminate Batch

- 角色：`readwrite`
- 标签：runninghub

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |

请求体（必填）：`application/json` → `TerminateIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/runninghub/batches/{batch_id}/{action}` — Batch Action

- 角色：`readwrite`
- 标签：runninghub

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |
| action | path | 是 | string enum[start, pause, resume] | — |

请求体（必填）：`application/json` → `StartIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/runninghub/config` — Config

- 角色：`readonly`
- 标签：runninghub

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |

### `PUT /v2/runninghub/config` — Set Config

- 角色：`readwrite`
- 标签：runninghub

请求体（必填）：`application/json` → `ProfileIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/runninghub/dispatch/resume` — Resume Dispatch

- 角色：`readwrite`
- 标签：runninghub

请求体（必填）：`application/json` → `StartIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/runninghub/jobs/{job_id}` — Job Detail

- 角色：`readonly`
- 标签：runninghub

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| job_id | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/runninghub/jobs/{job_id}/artifacts` — Artifacts

- 角色：`readonly`
- 标签：runninghub

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| job_id | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/runninghub/jobs/{job_id}/artifacts/{artifact_id}/caption/confirm` — Confirm Artifact Caption

- 角色：`readwrite`
- 标签：runninghub

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| job_id | path | 是 | string | — |
| artifact_id | path | 是 | string | — |

请求体（必填）：`application/json` → `CaptionUploadIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/runninghub/jobs/{job_id}/artifacts/{artifact_id}/caption/upload-url` — Create Artifact Caption Upload Url

- 角色：`readwrite`
- 标签：runninghub

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| job_id | path | 是 | string | — |
| artifact_id | path | 是 | string | — |

请求体（必填）：`application/json` → `CaptionUploadIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 201 | Successful Response | `application/json` → `ArtifactCaptionUploadOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/runninghub/jobs/{job_id}/recover` — Recover

- 角色：`readwrite`
- 标签：runninghub

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| job_id | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/runninghub/jobs/{job_id}/resolve` — Resolve

- 角色：`readwrite`
- 标签：runninghub

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| job_id | path | 是 | string | — |

请求体（必填）：`application/json` → `ResolutionIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/runninghub/jobs/{job_id}/retry` — Retry

- 角色：`readwrite`
- 标签：runninghub

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| job_id | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/runninghub/plan` — Preview Plan

- 角色：`readwrite`
- 标签：runninghub

请求体（必填）：`application/json` → `PlanIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/runninghub/templates` — Templates

- 角色：`readonly`
- 标签：runninghub

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| limit | query | 否 | integer | default=100, min=1, max=500 |
| offset | query | 否 | integer | default=0, min=0 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/runninghub/templates` — Add Template

- 角色：`readwrite`
- 标签：runninghub

请求体（必填）：`application/json` → `TemplateIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 201 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/runninghub/workflow/check` — Check Workflow

- 角色：`readwrite`
- 标签：runninghub

请求体（必填）：`application/json` → `CheckIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/spu-images` — List Images

- 角色：`readonly`
- 标签：spu-images

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| spu_pk | query | 否 | integer nullable | min=1 |
| limit | query | 否 | integer | default=50, min=1, max=500 |
| offset | query | 否 | integer | default=0, min=0 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → array<`ImageOut`> |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
List ready (non-deleted) images, optionally filtered by SPU.
```

### `POST /v2/spu-images/upload-url` — Create Upload Url

- 角色：`readwrite`
- 标签：spu-images

请求体（必填）：`application/json` → `tts_erp_v2__api__v2__spu_images__UploadUrlIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 201 | Successful Response | `application/json` → `tts_erp_v2__api__v2__spu_images__UploadUrlOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Issue a presigned PUT URL for the browser to upload directly.
```

### `DELETE /v2/spu-images/{image_id}` — Delete Image

- 角色：`readwrite`
- 标签：spu-images

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| image_id | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 204 | Successful Response | — |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
Soft-delete (mark deleted_at) and best-effort remove from MinIO.
```

### `POST /v2/spu-images/{image_id}/confirm` — Confirm Upload

- 角色：`readwrite`
- 标签：spu-images

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| image_id | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `tts_erp_v2__api__v2__spu_images__ConfirmOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
HEAD the MinIO object; if it exists, mark the row ready.
```

### `GET /v2/sync/freshness` — Sync Freshness

- 角色：`readonly`
- 标签：sync

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| shop_pk | query | 是 | integer | min=1 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `SyncFreshnessOut` |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

说明：

```text
当前店铺四类数据的最近同步时间。只读，零上游外呼。
```

### `GET /v2/sync/freshness-overview` — Sync Freshness Overview

- 角色：`readonly`
- 标签：sync

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `FreshnessOverviewOut` |

说明：

```text
全店铺视角：广告 / 订单 / 售后 / 汇率的最近同步时间。只读，零上游外呼。
```

### `GET /v2/sync/jobs` — Sync Jobs

- 角色：`readonly`
- 标签：sync

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `SyncJobsOut` |

说明：

```text
返回周期任务定义、启停状态、最近运行状态和可选店铺。
```

### `GET /v2/sync/status` — Sync Status

- 角色：`readonly`
- 标签：sync

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → `SyncStatusOut` |

说明：

```text
返回每个注册周期作业的最近同步时间 / 预计下次同步 / 红灯判定。
```

### `GET /v2/tiktok-shop/products/{product_id}` — Get one product's full details from TikTok Shop

- 角色：`readonly`
- 标签：tiktok-shop

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| product_id | path | 是 | string | — |
| shop_pk | query | 是 | integer | min=1 |
| return_under_review_version | query | 否 | boolean | default=False |
| return_draft_version | query | 否 | boolean | default=False |
| locale | query | 否 | string nullable | maxLength=16 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Upstream `data` payload returned verbatim. Shape: see upstream docs (`tts-partner-api-docs/Get Product.md`). No Pydantic model — the client parses its own subset. | `application/json` → object |
| 401 | Missing / invalid / disabled API key. | — |
| 403 | API key role < readonly. | — |
| 404 | `shop_pk` not found, or not `platform='tiktok'`, or `integration.credentials` row missing, or `shop_cipher` empty. | — |
| 422 | Missing `shop_pk`, or `shop_pk < 1`, or mutually-exclusive flags set together. | — |
| 429 | Upstream rate-limit, internal retry budget exhausted. | — |
| 500 | The token's issuing service_id has no matching App Key/App Secret pair, or `TTS_ERP_FERNET_KEY` is unavailable. | — |
| 502 | Upstream `code != 0` (see `upstream_code` in detail), upstream auth rejected, upstream HTTP 4xx/5xx, or network blip after retries. | — |

说明：

```text
**Single-source spec:** `docs/api/tiktok-shop-get-product.md`. If this string disagrees with that file, the file wins.

Live read-through to TikTok Shop Partner API's
`GET /product/202309/products/{product_id}` — no DB caching. Returns the upstream `data` payload verbatim (hundreds of fields; the client controls its own consumption of the shape — we do not model it with Pydantic).

**Auth.** `Authorization: Bearer <key>` or `X-API-Key: <key>`; role = `readonly`. The TikTok Partner App must have scope `seller.product.basic` enabled (else upstream returns 105005).

**Required query.** `shop_pk` (int ≥ 1) — internal `commerce.shops.id`. Resolves upstream `shop_id` + `access_token` + `shop_cipher`. Must be `platform='tiktok'`.

**Optional query.** `return_under_review_version` (bool, default false), `return_draft_version` (bool, default false) — mutually exclusive per upstream docs; passing both yields 422. `locale` (BCP-47 ≤ 16 chars) — `None` → upstream uses shop default.

**Response.** 200 with the upstream `data` dict (envelope stripped). Errors: 401 (no key), 403 (role < readonly), 404 (channel_account or credentials missing), 422 (validation / mutually-exclusive flags), 429 (upstream rate-limit after retries), 502 (upstream code != 0 / auth / http / transient), 500 (issuing service_id has no App pair). See spec doc for the full status matrix + example payloads.
```

### `GET /v2/users` — List Users

- 角色：`readwrite`
- 标签：users

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |

### `POST /v2/users` — Create User

- 角色：`readwrite`
- 标签：users

请求体（必填）：`application/json` → `UserCreate`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 201 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/users/{user_id}` — Show User

- 角色：`readwrite`
- 标签：users

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| user_id | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `PATCH /v2/users/{user_id}` — Patch User

- 角色：`readwrite`
- 标签：users

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| user_id | path | 是 | integer | — |

请求体（必填）：`application/json` → `UserPatch`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/users/{user_id}/password` — Reset Password

- 角色：`readwrite`
- 标签：users

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| user_id | path | 是 | integer | — |

请求体（必填）：`application/json` → `PasswordReset`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/users/{user_id}/sessions` — List Sessions

- 角色：`readwrite`
- 标签：users

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| user_id | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `DELETE /v2/users/{user_id}/sessions` — Revoke All Sessions

- 角色：`readwrite`
- 标签：users

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| user_id | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `DELETE /v2/users/{user_id}/sessions/{session_id}` — Revoke One Session

- 角色：`readwrite`
- 标签：users

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| user_id | path | 是 | integer | — |
| session_id | path | 是 | integer | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/video-generation/batches` — List Batches

- 角色：`readonly`
- 标签：video-generation

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| limit | query | 否 | integer | default=30, min=1, max=100 |
| offset | query | 否 | integer | default=0, min=0 |
| status | query | 否 | string nullable | maxLength=32 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/video-generation/batches` — Create Batch

- 角色：`readwrite`
- 标签：video-generation

请求体（必填）：`application/json` → `VideoGenerationBatchIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 201 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/video-generation/batches/{batch_id}` — Get Batch

- 角色：`readonly`
- 标签：video-generation

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/video-generation/batches/{batch_id}/cancel` — Cancel Batch

- 角色：`readwrite`
- 标签：video-generation

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |

请求体（可选）：`application/json` → `VideoGenerationCancelIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/video-generation/batches/{batch_id}/estimate` — Estimate Batch

- 角色：`readwrite`
- 标签：video-generation

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |

请求体（必填）：`application/json` → `VideoGenerationEstimateIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/video-generation/batches/{batch_id}/start` — Start Batch

- 角色：`readwrite`
- 标签：video-generation

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| batch_id | path | 是 | string | — |

请求体（必填）：`application/json` → `VideoGenerationStartIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/video-generation/jobs/{job_id}` — Get Job

- 角色：`readonly`
- 标签：video-generation

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| job_id | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/video-generation/jobs/{job_id}/artifacts` — Get Job Artifacts

- 角色：`readonly`
- 标签：video-generation

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| job_id | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/video-generation/providers` — List Providers

- 角色：`readonly`
- 标签：video-generation

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |

### `PUT /v2/video-generation/providers/{provider_id}` — Put Provider

- 角色：`readwrite`
- 标签：video-generation

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| provider_id | path | 是 | string | — |

请求体（必填）：`application/json` → `VideoGenerationProviderProfileIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/video-generation/providers/{provider_id}/skus` — List Provider Skus

- 角色：`readonly`
- 标签：video-generation

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| provider_id | path | 是 | string | — |
| areaName | query | 是 | string | minLength=1, maxLength=100 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/video-generation/providers/{provider_id}/workflow-bindings` — Add Workflow Binding

- 角色：`readwrite`
- 标签：video-generation

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| provider_id | path | 是 | string | — |

请求体（必填）：`application/json` → `VideoGenerationWorkflowBindingIn`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/video-generation/workflows` — List Workflows

- 角色：`readonly`
- 标签：video-generation

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |

### `POST /v2/video-qc/claim` — Claim

- 角色：`readwrite`
- 标签：video-qc

请求体（必填）：`application/json` → `Bind`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/video-qc/dashboard` — Dashboard

- 角色：`readonly`
- 标签：video-qc

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| state | query | 否 | string enum[queued, running, error, done, expired] nullable | — |
| verdict | query | 否 | string enum[通过, 可修复, 不通过] nullable | — |
| offset | query | 否 | integer | default=0, min=0 |
| limit | query | 否 | integer | default=40, min=1, max=100 |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/video-qc/heartbeat` — Heartbeat

- 角色：`readwrite`
- 标签：video-qc

请求体（必填）：`application/json` → `Heartbeat`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/video-qc/jobs` — Submit

- 角色：`readwrite`
- 标签：video-qc

请求体（必填）：`application/json` → `Submit`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/video-qc/jobs/{jid}/failure` — Failure

- 角色：`readwrite`
- 标签：video-qc

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| jid | path | 是 | string | — |

请求体（必填）：`application/json` → `Failure`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/video-qc/jobs/{jid}/finish` — Finish

- 角色：`readwrite`
- 标签：video-qc

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| jid | path | 是 | string | — |

请求体（必填）：`application/json` → `Finish`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/video-qc/jobs/{jid}/preview` — Preview

- 角色：`readonly`
- 标签：video-qc

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| jid | path | 是 | string | — |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/video-qc/jobs/{jid}/review` — Review

- 角色：`readwrite`
- 标签：video-qc

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| jid | path | 是 | string | — |

请求体（必填）：`application/json` → `Review`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/video-qc/jobs/{jid}/upload` — Upload

- 角色：`readwrite`
- 标签：video-qc

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| jid | path | 是 | string | — |

请求体（必填）：`application/json` → `Finish`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/video-qc/local` — Local

- 角色：`readwrite`
- 标签：video-qc

请求体（必填）：`application/json` → `Local`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/video-qc/nodes/{node_id}` — Toggle

- 角色：`admin`
- 标签：video-qc

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| node_id | path | 是 | string | — |

请求体（必填）：`application/json` → `Toggle`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → object |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/video-search/drive-link` — Create Drive Link

- 角色：`readwrite`
- 标签：video-search

请求体（必填）：`application/json` → `DriveLinkRequest`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `POST /v2/video-search/rank` — Rank Seed

- 角色：`readonly`
- 标签：video-search

请求体（必填）：`application/json` → `RankRequest`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/video-search/seed` — Search Seed

- 角色：`readonly`
- 标签：video-search

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| awemeId | query | 是 | string | minLength=1, maxLength=32, pattern='^[0-9]+$' |
| near | query | 否 | boolean | default=False |
| datasetId | query | 否 | string | default='sq_v1', pattern='^[A-Za-z0-9_-]{1,64}$' |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

### `GET /v2/video-search/thumbnail` — Get Thumbnail

- 角色：`readonly`
- 标签：video-search

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| awemeId | query | 是 | string | minLength=1, maxLength=32, pattern='^[0-9]+$' |
| datasetId | query | 否 | string | default='sq_v1', pattern='^[A-Za-z0-9_-]{1,64}$' |

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Drive 原片缩略图 | `application/json` → any |
| 403 | Drive 授权失败 | — |
| 404 | 原片预览尚未生成 | — |
| 409 | Drive 原片索引冲突 | — |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |
| 503 | Drive 预览服务不可用 | — |

### `POST /v2/video-search/upload` — Search Upload

- 角色：`readonly`
- 标签：video-search

参数：

| 名称 | 位置 | 必填 | 类型 | 约束 / 默认 |
| --- | --- | --- | --- | --- |
| datasetId | query | 否 | string | default='sq_v1', pattern='^[A-Za-z0-9_-]{1,64}$' |

请求体（必填）：`multipart/form-data` → `Body_search_upload_v2_video_search_upload_post`

响应：

| 状态码 | 描述 | 响应体 |
| --- | --- | --- |
| 200 | Successful Response | `application/json` → any |
| 422 | Validation Error | `application/json` → `HTTPValidationError` |

## 未进入 OpenAPI 的路由

以下路由存在于 `app.routes`,但 `include_in_schema=False`(或由 FastAPI 内建),因此不在 `/openapi.json` 与上面的端点表里;这里只有 method / path / 角色,没有参数与响应 schema。`/static` 静态挂载不是 API 路由,不列出。

| 方法 | 路径 | 角色 |
| --- | --- | --- |
| GET | `/docs` | 公开（豁免） |
| GET | `/docs/oauth2-redirect` | 公开（豁免） |
| GET | `/healthz` | 公开（豁免） |
| GET | `/openapi.json` | 公开（豁免） |
| GET | `/redoc` | 公开（豁免） |
| GET | `/v2/reporting/manual-costs` | `readonly` |
| POST | `/mcp` | `readonly` |
| POST | `/v2/reporting/manual-costs` | `readwrite` |
| POST | `/v2/reporting/manual-costs/import` | `readwrite` |
| POST | `/v2/reporting/manual-costs/import/confirm` | `readwrite` |
| POST | `/v2/reporting/manual-costs/import/preview` | `readwrite` |

## 请求与响应模型

端点表里的模型引用在这里展开成字段;字段顺序保持模型声明顺序。

### `AfterSalesCaseOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| casePk | integer | 是 | — |
| externalCaseId | string | 是 | — |
| shopPk | integer | 是 | — |
| orderPk | integer | 是 | — |
| orderId | string | 是 | — |
| caseType | string | 是 | — |
| status | string nullable | 是 | — |
| reasonCode | string nullable | 是 | — |
| reasonText | string nullable | 是 | — |
| reasonLabelZh | string nullable | 是 | — |
| refundAmount | string nullable | 是 | — |
| currency | string nullable | 是 | — |
| createdAtSource | string(date-time) nullable | 是 | — |
| updatedAtSource | string(date-time) nullable | 是 | — |
| handledAt | string(date-time) nullable | 是 | — |
| handledBy | string nullable | 是 | — |
| lines | array<`AfterSalesLineOut`> | 是 | — |

### `AfterSalesLineOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| externalCaseLineId | string nullable | 是 | — |
| quantity | string nullable | 是 | — |
| refundAmount | string nullable | 是 | — |
| currency | string nullable | 是 | — |
| productName | string nullable | 是 | — |
| variantName | string nullable | 是 | — |
| shouldReplenishStock | boolean nullable | 是 | — |
| spuId | string nullable | 是 | — |
| imageUrl | string nullable | 是 | — |

### `AfterSalesPageOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| items | array<`AfterSalesCaseOut`> | 是 | — |
| total | integer | 是 | — |
| limit | integer | 是 | — |
| offset | integer | 是 | — |

### `AfterSalesStatusesOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| statusesByCaseType | object | 是 | — |

### `Approval`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| requestId | string(uuid) | 是 | — |
| expectedGeneration | integer | 是 | min=0.0 |
| expectedBindingVersion | integer | 是 | min=0.0 |
| reason | string | 是 | pattern='^[A-Z][A-Z0-9_]{0,63}$' |

### `ArtifactCaptionUploadOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| artifactId | string | 是 | — |
| object_key | string | 是 | — |
| upload_url | string | 是 | — |
| upload_expires_at | string(date-time) | 是 | — |
| required_headers | object | 是 | — |

### `AssetDetailOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| asset_id | integer | 是 | — |
| kind | string | 是 | — |
| filename | string | 是 | — |
| content_type | string | 是 | — |
| size_bytes | integer | 是 | — |
| description | string nullable | 否 | — |
| tags | array<string> | 否 | — |
| status | string | 是 | — |
| failure_reason | string nullable | 否 | — |
| uploaded_at | string(date-time) nullable | 否 | — |
| uploaded_by_prefix | string nullable | 否 | — |
| created_at | string(date-time) | 是 | — |
| url | string nullable | 否 | — |
| url_expires_at | string(date-time) nullable | 否 | — |
| captionUrl | string nullable | 否 | — |
| captionLanguage | string nullable | 否 | — |
| usageCount | integer nullable | 否 | — |
| usedByPacks | array<`PackReferenceOut`> | 是 | — |
| used_by | array<`DigitalHumanReferenceOut`> | 是 | — |

### `AssetListOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| items | array<`AssetOut`> | 是 | — |
| total | integer | 是 | — |
| limit | integer | 是 | — |
| offset | integer | 是 | — |
| nextCursor | string nullable | 否 | — |

### `AssetOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| asset_id | integer | 是 | — |
| kind | string | 是 | — |
| filename | string | 是 | — |
| content_type | string | 是 | — |
| size_bytes | integer | 是 | — |
| description | string nullable | 否 | — |
| tags | array<string> | 否 | — |
| status | string | 是 | — |
| failure_reason | string nullable | 否 | — |
| uploaded_at | string(date-time) nullable | 否 | — |
| uploaded_by_prefix | string nullable | 否 | — |
| created_at | string(date-time) | 是 | — |
| url | string nullable | 否 | — |
| url_expires_at | string(date-time) nullable | 否 | — |
| captionUrl | string nullable | 否 | — |
| captionLanguage | string nullable | 否 | — |
| usageCount | integer nullable | 否 | — |
| usedByPacks | array<`PackReferenceOut`> nullable | 否 | — |

### `AssetStatus`

```text
Lifecycle of one asset row.

``AWAITING_UPLOAD`` → the ticket was issued but the browser has not yet
confirmed the object. ``READY`` → the object exists in the bucket and its
size matched the declared size. ``FAILED`` → the object is missing or its
size mismatched; the row is kept for operator inspection.
```

类型：string enum[awaiting_upload, ready, failed]

### `AssetUpdateIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| filename | string nullable | 否 | minLength=1, maxLength=255 |
| description | string nullable | 否 | maxLength=2000 |
| tags | array<string> nullable | 否 | — |

### `Assignment`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| requestId | string(uuid) | 是 | — |
| sourceKey | string | 是 | pattern='^device[.]agent[.]v1([.][a-z0-9_]{1,32})?$' |
| expectedAssignmentVersion | integer | 是 | min=0.0 |

### `Attempt`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| display_status | string | 是 | — |
| attempt | integer | 是 | — |
| status | string | 是 | — |
| started_at | string(date-time) | 是 | — |
| finished_at | string(date-time) nullable | 是 | — |
| rows_inserted | integer | 是 | — |
| rows_total | integer | 是 | — |
| rows_failed | integer | 是 | — |
| reason | string nullable | 是 | — |
| forecast_run_ids | object nullable | 否 | — |

### `BatchIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| images | array<`ImageIn`> | 是 | minItems=1, maxItems=200 |
| templateIds | array<string> | 是 | minItems=1, maxItems=100 |
| single | boolean | 否 | default=False |
| requestId | string | 是 | pattern='^[A-Za-z0-9_-]{1,100}$' |
| mode | string enum[dry-run, live] | 否 | default='dry-run' |
| instructions | object | 否 | — |

### `Bind`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| nodeId | string | 是 | pattern='^[a-f0-9]{32}$' |

### `Body_search_upload_v2_video_search_upload_post`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| file | string(binary) | 是 | — |

### `Bootstrap`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| fxSnapshotId | string nullable | 否 | — |
| asOf | string(date-time) | 是 | — |
| today | string(date) | 是 | — |
| latestBillDay | string(date) nullable | 是 | — |
| shops | array<`Shop`> | 是 | — |
| currencies | array<string> | 是 | — |
| coverage | string enum[NO_SHOPS, NO_ROWS, PARTIAL, OBSERVED] | 是 | — |

### `Cancel`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| reason | string | 是 | minLength=1, maxLength=300 |

### `CaptionUploadIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| sizeBytes | integer | 是 | min=1.0, max=1048576.0 |
| language | string | 否 | default='zh-CN', minLength=2, maxLength=35, pattern='^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$' |

### `CaptionUploadOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| asset_id | integer | 是 | — |
| object_key | string | 是 | — |
| upload_url | string | 是 | — |
| upload_expires_at | string(date-time) | 是 | — |
| required_headers | object | 是 | — |

### `CaseHandledIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| handled | boolean | 是 | — |

### `CaseHandledOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| casePk | integer | 是 | — |
| handled | boolean | 是 | — |
| handledAt | string(date-time) nullable | 是 | — |
| handledBy | string nullable | 是 | — |

### `Change`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| state | string enum[IN_PROGRESS, OBSERVING, CLOSED] | 是 | — |
| expectedVersion | integer | 是 | — |
| owner | string | 否 | default='' |
| note | string | 否 | default='' |
| subtype | string | 否 | default='' |
| reviewOn | string(date) nullable | 否 | — |

### `ChangePasswordBody`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| oldPassword | string | 是 | minLength=1, maxLength=128 |
| newPassword | string | 是 | minLength=1, maxLength=128 |

### `ChannelAccountOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| id | integer | 是 | — |
| platform | string | 是 | — |
| shop_id | string | 是 | — |
| shop_code | string nullable | 否 | — |
| discovered_at | string(date-time) nullable | 否 | — |
| plugin_sources | array<`ShopPluginSourceOut`> | 否 | — |
| auth_state | string | 否 | default='unauthorized' |
| account_name | string nullable | 否 | — |
| shop_alias | string nullable | 否 | — |
| region | string nullable | 否 | — |
| seller_type | string nullable | 否 | — |
| status | string nullable | 否 | — |
| opened_date | string(date) nullable | 否 | — |
| credential_id | integer nullable | 否 | — |
| service_id | string nullable | 否 | — |
| app_credentials_configured | boolean | 否 | default=False |
| synced_at | string(date-time) nullable | 否 | — |
| created_at | string(date-time) nullable | 否 | — |
| updated_at | string(date-time) nullable | 否 | — |

### `ChannelProductOptionOut`

```text
Lightweight SPU option for searchable multi-select controls.
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| spu_id | string | 是 | — |
| title | string nullable | 否 | — |
| status | string nullable | 否 | — |

### `ChannelProductOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| id | integer | 是 | — |
| shop_pk | integer | 是 | — |
| spu_id | string | 是 | — |
| title | string nullable | 否 | — |
| status | string nullable | 否 | — |
| source_created_at | string(date-time) nullable | 否 | — |
| source_updated_at | string(date-time) nullable | 否 | — |
| unit_cost | string nullable | 否 | — |
| currency | string nullable | 否 | — |
| cost_method | string nullable | 否 | — |
| image_url | string nullable | 否 | — |
| main_image_url | string nullable | 否 | — |

### `ChannelProductVariantOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| id | integer | 是 | — |
| spu_pk | integer | 是 | — |
| sku_id | string | 是 | — |
| seller_sku | string nullable | 否 | — |
| variant_name | string nullable | 否 | — |
| created_at | string(date-time) nullable | 否 | — |
| updated_at | string(date-time) nullable | 否 | — |

### `CheckIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| graph | object nullable | 否 | — |

### `Component`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| code | string | 是 | — |
| label | string | 是 | — |
| category | string | 是 | — |
| role | string enum[NET, BRIDGE, DETAIL] | 是 | — |
| currency | string | 是 | — |
| paid | string nullable | 是 | — |
| processing | string nullable | 是 | — |
| other | string nullable | 是 | — |
| presentCount | integer | 是 | — |
| nonzeroCount | integer | 是 | — |

### `ComponentList`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| meta | `Meta` | 是 | — |
| totals | array<`Component`> | 是 | — |
| items | array<`Component`> | 是 | — |
| total | integer | 是 | — |
| nextCursor | string nullable | 是 | — |

### `CoverageReport`

```text
Coverage / health snapshot for the operator dashboard.

Counts resolve current purchase prices directly through the shared owner.
Historical derived-table versions are not part of this live read model.
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| total_spus | integer | 是 | — |
| active_spus | integer | 是 | — |
| costed_spus | integer | 是 | — |
| missing_cost_spus | integer | 是 | — |
| created_at | string(date-time) nullable | 否 | — |
| updated_at | string(date-time) nullable | 否 | — |

### `Detail`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| run_id | integer | 是 | — |
| source | string | 是 | — |
| status | string | 是 | — |
| queued_at | string(date-time) | 是 | — |
| started_at | string(date-time) nullable | 是 | — |
| finished_at | string(date-time) nullable | 是 | — |
| target_count | integer | 是 | — |
| successes | integer | 是 | — |
| failures | integer | 是 | — |
| replay_of | integer nullable | 是 | — |
| claim_id | string nullable | 是 | — |
| worker_instance | string nullable | 是 | — |
| child_pid | integer nullable | 是 | — |
| heartbeat_at | string(date-time) nullable | 是 | — |
| progress_at | string(date-time) nullable | 是 | — |
| progress | string nullable | 是 | — |
| actions | array<string const='cancel'> | 是 | — |
| reviews | array<`ReviewSummary`> | 是 | — |
| recovery_action | string enum[review, resolve, replay] nullable | 是 | — |
| targets | array<`Target`> | 是 | — |

### `DigitalHumanDetailOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| digital_human_id | integer | 是 | — |
| name | string | 是 | — |
| description | string nullable | 否 | — |
| status | string | 是 | — |
| created_at | string(date-time) | 是 | — |
| asset_ids | array<integer> | 否 | — |
| portraitUrl | string nullable | 否 | — |
| assets | array<`AssetOut`> | 否 | — |

### `DigitalHumanIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| name | string | 是 | minLength=1, maxLength=120 |
| description | string nullable | 否 | maxLength=2000 |
| portraitAssetId | integer nullable | 否 | min=1.0 |

### `DigitalHumanOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| digital_human_id | integer | 是 | — |
| name | string | 是 | — |
| description | string nullable | 否 | — |
| status | string | 是 | — |
| created_at | string(date-time) | 是 | — |
| asset_ids | array<integer> | 否 | — |
| portraitUrl | string nullable | 否 | — |

### `DigitalHumanPageOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| items | array<`DigitalHumanOut`> | 是 | — |
| total | integer | 是 | — |
| nextCursor | string nullable | 是 | — |

### `DigitalHumanReferenceOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| digital_human_id | integer | 是 | — |
| name | string | 是 | — |
| status | `DigitalHumanStatus` | 是 | — |

### `DigitalHumanStatus`

```text
Lifecycle of one digital-human (persona) record.
```

类型：string enum[active, archived]

### `DigitalHumanUpdateIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| name | string nullable | 否 | minLength=1, maxLength=120 |
| description | string nullable | 否 | maxLength=2000 |
| status | `DigitalHumanStatus` | 否 | — |
| portraitAssetId | integer nullable | 否 | min=1.0 |

### `DriveLinkRequest`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| datasetId | string | 否 | default='sq_v1', pattern='^[A-Za-z0-9_-]{1,64}$' |
| awemeId | string | 是 | minLength=1, maxLength=32, pattern='^[0-9]+$' |

### `EnrollmentCreate`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| requestId | string(uuid) | 是 | — |
| displayName | string | 是 | minLength=1, maxLength=64 |
| shopPks | array<integer> | 是 | minItems=1 |

### `EnrollmentIssued`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| enrollmentId | string(uuid) | 是 | — |
| code | string | 是 | — |
| expiresAt | string(date-time) | 是 | — |

### `Failure`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| nodeId | string | 是 | pattern='^[a-f0-9]{32}$' |
| lease | string | 是 | pattern='^[a-f0-9]{32}$' |
| message | string | 是 | minLength=1, maxLength=300 |

### `File`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| name | string | 是 | — |
| size | integer nullable | 否 | — |
| ticket | string | 是 | — |

### `Finish`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| nodeId | string | 是 | pattern='^[a-f0-9]{32}$' |
| lease | string | 是 | pattern='^[a-f0-9]{32}$' |
| result | `QCResult` | 是 | — |

### `FocusChangeOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| spuId | string | 是 | — |
| active | boolean | 是 | — |
| updatedAt | string(date-time) | 是 | — |

### `FocusedSpuItemOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| spuPk | integer | 是 | — |
| spuId | string | 是 | — |
| title | string nullable | 是 | — |
| status | string nullable | 是 | — |
| createdAt | string(date-time) | 是 | — |
| updatedAt | string(date-time) | 是 | — |

### `FocusedSpuPageOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| shopPk | integer | 是 | — |
| items | array<`FocusedSpuItemOut`> | 是 | — |
| total | integer | 是 | — |
| matchedTotal | integer | 是 | — |
| limit | integer | 是 | — |
| offset | integer | 是 | — |

### `FocusedSpuPatchIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| addSpuIds | array<string> | 否 | — |
| removeSpuIds | array<string> | 否 | — |
| undoIfUpdatedAt | string(date-time) nullable | 否 | — |

### `FocusedSpuPatchOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| changes | array<`FocusChangeOut`> | 是 | — |
| shopPk | integer | 是 | — |
| total | integer | 是 | — |
| addedSpuIds | array<string> | 是 | — |
| removedSpuIds | array<string> | 是 | — |

### `FreshnessOverviewOut`

```text
经营驾驶舱顶部「数据同步进度」：全店铺视角的四类数据源。
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| server_time | string(date-time) | 是 | — |
| sources | array<`FreshnessSourceOut`> | 是 | — |

### `FreshnessSourceOut`

```text
一个数据源的最近同步时间。
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| key | string | 是 | — |
| label | string | 是 | — |
| synced_at | string(date-time) nullable | 是 | — |
| scope | string | 是 | — |
| basis | string | 是 | — |
| job_name | string nullable | 否 | — |
| last_status | string nullable | 否 | — |
| severity | string | 是 | — |
| detail | string nullable | 否 | — |
| stale_48h | boolean | 是 | — |
| shop_summary | `ShopSummaryOut` | 否 | — |

### `FxConvertOut`

```text
One local currency conversion (never an upstream pair call).
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| base_code | string | 是 | — |
| upstream_last_update | string(date-time) | 是 | — |
| next_update_at | string(date-time) nullable | 是 | — |
| stale | boolean | 是 | — |
| amount | string | 是 | — |
| from_code | string | 是 | — |
| to_code | string | 是 | — |
| rate | string | 是 | — |
| converted | string | 是 | — |

### `FxLatestOut`

```text
Latest cached snapshot for a base code (rates as Decimal → JSON strings).
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| base_code | string | 是 | — |
| upstream_last_update | string(date-time) | 是 | — |
| next_update_at | string(date-time) nullable | 是 | — |
| fetched_at | string(date-time) | 是 | — |
| rate_count | integer | 是 | — |
| stale | boolean | 是 | — |
| rates | object | 是 | — |

### `HTTPValidationError`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| detail | array<`ValidationError`> | 否 | — |

### `Heartbeat`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| nodeId | string | 是 | pattern='^[a-f0-9]{32}$' |
| name | string | 是 | minLength=1, maxLength=80 |
| gpu | string | 是 | maxLength=120 |
| freeMiB | integer | 是 | min=0.0, max=1000000.0 |
| pending | integer | 是 | min=0.0, max=1000000.0 |
| status | string | 是 | maxLength=120 |
| version | string | 是 | maxLength=60 |
| jobId | string nullable | 否 | pattern='^[a-f0-9]{32}$' |
| lease | string nullable | 否 | pattern='^[a-f0-9]{32}$' |

### `Hit`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| entity | string enum[PAYOUT, STATEMENT, ORDER, TRANSACTION] | 是 | — |
| shop | `Shop` | 是 | — |
| externalId | string | 是 | — |
| statementId | string nullable | 是 | — |
| currency | string nullable | 是 | — |
| occurredAt | string nullable | 是 | — |

### `HitList`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| meta | `Meta` | 是 | — |
| items | array<`Hit`> | 是 | — |
| total | integer | 是 | — |
| nextCursor | string nullable | 是 | — |

### `ImageIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| source | string const='media' | 否 | default='media' |
| assetId | string | 是 | pattern='^[1-9][0-9]*$' |
| skuId | string | 是 | minLength=1, maxLength=120 |
| style | string | 是 | minLength=1, maxLength=120 |
| skuLabel | string nullable | 否 | maxLength=120 |

### `ImageOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| image_id | integer | 是 | — |
| spu_pk | integer | 是 | — |
| spu_id | string nullable | 否 | — |
| object_key | string | 是 | — |
| filename | string | 是 | — |
| content_type | string | 是 | — |
| size_bytes | integer | 是 | — |
| uploaded_at | string(date-time) | 是 | — |
| uploaded_by_key_prefix | string nullable | 否 | — |
| url | string nullable | 否 | — |
| url_expires_at | string(date-time) nullable | 否 | — |

### `Incident`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| start | number | 是 | min=0.0, max=3600.0 |
| end | number | 是 | max=3600.0, exclusiveMin=0.0 |
| reason | string | 是 | minLength=1, maxLength=120 |

### `InterceptConfigBatch`

```text
批量操作的请求体
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| action | string | 是 | pattern='^(enable\|disable\|delete)$' |
| ids | array<integer> | 是 | minItems=1 |

### `InterceptConfigImport`

```text
批量导入的请求体
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| configs | array<`InterceptConfigIn`> | 是 | minItems=1 |

### `InterceptConfigIn`

```text
创建/更新配置的请求体
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| domain | string | 是 | minLength=1, maxLength=255 |
| endpoint | string | 是 | minLength=1, maxLength=512 |
| mode | string | 否 | default='whitelist', pattern='^(whitelist\|blacklist)$' |
| capture_headers | boolean | 否 | default=True |
| capture_body | boolean | 否 | default=True |
| description | string nullable | 否 | — |
| tags | array<string> | 否 | default=[] |
| enabled | boolean | 否 | default=True |

### `InterceptConfigToggle`

```text
启停用配置的请求体
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| enabled | boolean | 是 | — |

### `InterceptScope`

```text
同步协议 scope（wire 字段统一使用 camelCase）。
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| sellerId | string nullable | 否 | — |
| advertiserId | string nullable | 否 | — |

### `InterceptSyncRequest`

```text
数据同步请求
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| protocolVersion | integer | 是 | — |
| requestId | string nullable | 否 | — |
| scope | `InterceptScope` | 是 | — |
| session | `SessionIn` | 是 | — |
| requests | array<`InterceptedRequestIn`> | 是 | — |

### `InterceptedRequestIn`

```text
拦截的请求记录
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| requestId | string | 是 | minLength=1, maxLength=128 |
| traceId | string nullable | 否 | — |
| sessionId | string | 是 | minLength=1, maxLength=128 |
| method | string | 是 | minLength=1, maxLength=16 |
| url | string | 是 | minLength=1 |
| endpointPath | string | 是 | minLength=1, maxLength=512 |
| endpointHost | string | 是 | minLength=1, maxLength=255 |
| isWhitelisted | boolean | 是 | — |
| matchedConfigId | integer nullable | 否 | — |
| requestHeaders | object nullable | 否 | — |
| requestBody | any nullable | 否 | — |
| responseStatus | integer nullable | 否 | — |
| responseStatusText | string nullable | 否 | — |
| responseHeaders | object nullable | 否 | — |
| responseBody | any nullable | 否 | — |
| durationMs | integer nullable | 否 | — |
| errorType | string nullable | 否 | — |
| errorMessage | string nullable | 否 | — |
| sellerId | string nullable | 否 | — |
| advertiserId | string nullable | 否 | — |
| businessContext | object nullable | 否 | — |
| pagination | object nullable | 否 | — |
| capturedAt | string(date-time) | 是 | — |

### `LatestRunOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| run_id | integer | 是 | — |
| source | string | 是 | — |
| status | string | 是 | — |

### `LeaseRequest`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| scope | `ScopeIn` | 是 | — |
| action | string enum[acquire, renew, release, discovery] | 是 | — |

### `LinkAssetIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| assetId | integer | 是 | min=1.0 |

### `Local`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| nodeId | string | 是 | pattern='^[a-f0-9]{32}$' |
| jobId | string | 是 | pattern='^[a-f0-9]{32}$' |
| name | string | 是 | minLength=1, maxLength=255, pattern='^[^/\\\\]+$' |
| settings | `Settings` | 是 | — |

### `LoginBody`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| username | string | 是 | minLength=1, maxLength=64 |
| password | string | 是 | minLength=1, maxLength=128 |
| next | string nullable | 否 | — |

### `Meta`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| displayCurrency | string const='CNY' nullable | 否 | — |
| fxUpdatedAt | string nullable | 否 | — |
| fxStale | boolean | 否 | default=False |
| missingRates | array<string> | 否 | — |
| asOf | string | 是 | — |
| basis | string enum[MIXED, PAID_AT, STATEMENT_TIME, ORDER_TIME, ALL_TIME] | 是 | — |
| start | string nullable | 是 | — |
| end | string nullable | 是 | — |
| currency | string nullable | 是 | — |
| coverage | string enum[NO_SHOPS, NO_ROWS, PARTIAL, OBSERVED] | 是 | — |
| observedShops | integer | 是 | — |
| selectedShops | integer | 是 | — |
| verifiedBills | integer nullable | 是 | — |
| bills | integer nullable | 是 | — |
| lastPublishedAt | string nullable | 是 | — |

### `Metrics`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| paidAmount | string nullable | 是 | — |
| paidCount | integer | 是 | — |
| billedAmount | string nullable | 是 | — |
| billCount | integer | 是 | — |
| processingAmount | string nullable | 是 | — |
| processingCount | integer | 是 | — |
| signedDelta | string nullable | 是 | — |
| absoluteDelta | string nullable | 是 | — |
| mismatchCount | integer | 是 | — |
| incomparableCount | integer | 是 | — |
| unverifiedCount | integer | 是 | — |
| paidNoReferenceCount | integer | 是 | — |
| pendingLinkCount | integer | 是 | — |
| billIssueCount | integer | 是 | — |

### `Order`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| shop | `Shop` | 是 | — |
| orderId | string | 是 | — |
| orderPk | string nullable | 是 | — |
| orderTime | string nullable | 是 | — |
| currency | string | 是 | — |
| status | string enum[PAID, PROCESSING, MIXED, OTHER, INCOMPLETE] | 是 | — |
| paidNet | string nullable | 是 | — |
| processingNet | string nullable | 是 | — |
| allObservedPaidNet | string nullable | 是 | — |
| paidCount | integer | 是 | — |
| processingCount | integer | 是 | — |
| otherCount | integer | 是 | — |
| missingCount | integer | 是 | — |
| txCount | integer | 是 | — |

### `OrderDetail`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| meta | `Meta` | 是 | — |
| item | `Order` | 是 | — |
| items | array<`Transaction`> | 是 | — |
| total | integer | 是 | — |
| nextCursor | string nullable | 是 | — |

### `OrderList`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| meta | `Meta` | 是 | — |
| items | array<`Order`> | 是 | — |
| total | integer | 是 | — |
| nextCursor | string nullable | 是 | — |

### `Overview`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| meta | `Meta` | 是 | — |
| totals | `Metrics` | 是 | — |
| days | array<`Trend`> | 是 | — |
| byShop | array<`StoreTotals`> | 是 | — |

### `PackCreateIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| assetIds | array<integer> | 是 | minItems=1, maxItems=200 |
| name | string | 是 | minLength=1, maxLength=80 |
| creationToken | string(uuid) | 是 | — |
| digitalHumanId | integer nullable | 否 | min=1.0 |

### `PackLinkIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| packId | integer | 是 | min=1.0 |

### `PackOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| packId | integer | 是 | — |
| name | string | 是 | — |
| videoCount | integer | 是 | — |
| category | string | 是 | — |
| templateNumber | integer | 是 | — |

### `PackPageOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| items | array<`PackOut`> | 是 | — |
| total | integer | 是 | — |
| nextCursor | string nullable | 是 | — |

### `PackReferenceOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| packId | integer | 是 | — |
| name | string | 是 | — |
| position | integer nullable | 否 | — |

### `PackVideoListOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| items | array<`PackVideoOut`> | 是 | — |
| total | integer | 是 | — |

### `PackVideoOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| position | integer | 是 | — |
| asset | `AssetOut` | 是 | — |

### `PackVideosIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| assetIds | array<integer> | 是 | minItems=1, maxItems=200 |

### `Part`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| code | string | 是 | — |
| label | string | 是 | — |
| category | string | 是 | — |
| role | string enum[NET, BRIDGE, DETAIL] | 是 | — |
| amount | string nullable | 是 | — |

### `PasswordReset`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| newPassword | string | 是 | minLength=1, maxLength=128 |

### `PaymentInfo`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| beforeExchangeAmount | string nullable | 是 | — |
| beforeExchangeCurrency | string nullable | 是 | — |
| reserveAmount | string nullable | 是 | — |
| reserveCurrency | string nullable | 是 | — |
| exchangeRate | string nullable | 是 | — |

### `Payout`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| shop | `Shop` | 是 | — |
| payoutId | string | 是 | — |
| paidAt | string nullable | 是 | — |
| status | string enum[PAID, PROCESSING, FAILED, OTHER, UNKNOWN] | 是 | — |
| rawStatus | string nullable | 是 | — |
| amount | string nullable | 是 | — |
| currency | string nullable | 是 | — |
| settlementAmount | string nullable | 是 | — |
| settlementCurrency | string nullable | 是 | — |
| billCount | integer | 是 | — |
| openBills | integer | 是 | — |
| billNet | string nullable | 是 | — |
| delta | string nullable | 是 | — |
| check | string enum[MATCH, AMOUNT_MISMATCH, MISSING_AMOUNT, CURRENCY_MISMATCH, NO_BILLS] | 是 | — |
| revision | integer | 是 | — |

### `PayoutDetail`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| meta | `Meta` | 是 | — |
| item | `Payout` | 是 | — |
| info | `PaymentInfo` | 是 | — |
| items | array<`Statement`> | 是 | — |
| total | integer | 是 | — |
| nextCursor | string nullable | 是 | — |

### `PayoutList`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| meta | `Meta` | 是 | — |
| items | array<`Payout`> | 是 | — |
| total | integer | 是 | — |
| nextCursor | string nullable | 是 | — |

### `PlanIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| images | array<`ImageIn`> | 是 | minItems=1, maxItems=200 |
| templateIds | array<string> | 是 | minItems=1, maxItems=100 |
| single | boolean | 否 | default=False |

### `ProfileIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| credentialRef | string | 否 | default='env:RUNNINGHUB_API_KEY', maxLength=150 |
| workflowId | string | 否 | default='2111762608670990337' |
| instanceType | string enum[default, plus, ultra] | 否 | default='plus' |
| concurrency | integer | 否 | default=5, min=1.0, max=5.0 |

### `PurchasePriceIn`

```text
Body for POST /v2/reporting/purchase-prices.

New callers provide the internal ``spu_pk`` and matching external
``spu_id`` from the selected row. Legacy external-only callers remain
supported only when the external identity resolves to a single product;
the same external ID can legitimately exist in different shops.
New submissions preserve history by closing the prior effective row.
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| spu_id | string | 是 | minLength=1, maxLength=128 |
| spu_pk | integer nullable | 否 | max=9.223372036854776e+18, exclusiveMin=0.0 |
| unit_cost | number \| string | 是 | — |
| currency | string | 是 | minLength=3, maxLength=3, pattern='^[A-Z]{3}$' |
| valid_from | string(date-time) nullable | 否 | — |
| note | string nullable | 否 | maxLength=500 |
| created_at | string(date-time) nullable | 否 | — |
| updated_at | string(date-time) nullable | 否 | — |

### `PurchasePriceOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| id | integer | 是 | — |
| spu_pk | integer | 是 | — |
| unit_cost | string | 是 | — |
| currency | string | 是 | — |
| valid_from | string(date-time) | 是 | — |
| valid_to | string(date-time) nullable | 否 | — |
| note | string nullable | 否 | — |
| created_by | string nullable | 否 | — |
| created_at | string(date-time) nullable | 否 | — |
| updated_at | string(date-time) nullable | 否 | — |

### `QCResult`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| initial | string enum[通过, 可修复, 不通过] | 是 | — |
| final | string enum[通过, 可修复, 不通过] | 是 | — |
| rechecked | boolean | 是 | — |
| duration | number | 是 | max=3600.0, exclusiveMin=0.0 |
| retained | number | 是 | min=0.0, max=3600.0 |
| seconds | number | 是 | min=0.0, max=604800.0 |
| reason | string | 是 | minLength=1, maxLength=2000 |
| incidents | array<`Incident`> | 是 | maxItems=100 |
| sha256 | string | 是 | pattern='^[a-f0-9]{64}$' |
| version | string | 是 | minLength=1, maxLength=60 |
| hasReference | boolean | 是 | — |

### `RankRequest`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| datasetId | string | 否 | default='sq_v1', pattern='^[A-Za-z0-9_-]{1,64}$' |
| awemeId | string | 是 | minLength=1, maxLength=32, pattern='^[0-9]+$' |
| throughPk | integer | 是 | min=0.0 |
| near | boolean | 否 | default=False |
| confirmed | array<string> | 否 | maxItems=20 |

### `RateLimitConfigResponse`

```text
Response shape for ``GET /v2/admin/rate-limit`` (read-only).
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| limit | integer nullable | 是 | — |
| window_s | number nullable | 是 | — |
| active_buckets | integer nullable | 是 | — |
| env_var_name | string | 是 | — |
| env_var_current_value | string nullable | 是 | — |
| env_var_effective_value | integer nullable | 是 | — |
| middleware_initialized | boolean | 是 | — |

### `Replay`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| claim_id | string nullable | 是 | — |
| reason | string | 是 | minLength=1, maxLength=600 |

### `ResetRateLimitBody`

```text
POST body for ``/v2/admin/reset-rate-limit``.

All fields are optional. With an empty body ``{}`` the endpoint
re-reads the current ``TTS_ERP_RATE_LIMIT_PER_MIN`` env var and
clears the per-key buckets — this is the canonical "hot-reload"
after editing ``.env`` without restarting the service.
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| new_limit | integer nullable | 否 | min=1.0, max=1000000.0 |
| reset_buckets | boolean | 否 | default=True |

### `ResetRateLimitResponse`

```text
Response shape for the reset endpoint.

Every value is also written to the access log via the standard
middleware, so ops can grep ``reset_by=abcdef123456`` to find the
admin that triggered a particular change.
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| old_limit | integer nullable | 是 | — |
| new_limit | integer | 是 | — |
| window_s | number | 是 | — |
| buckets_cleared | integer | 是 | — |
| active_buckets | integer | 是 | — |
| reset_buckets | boolean | 是 | — |
| limit_source | string | 是 | — |
| env_var_source | string | 是 | — |
| reset_by | string | 是 | — |
| reset_by_role | string | 是 | — |
| reset_at | string(date-time) | 是 | — |

### `Resolution`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| claim_id | string nullable | 是 | — |
| stop_evidence | string | 是 | minLength=1, maxLength=600 |
| outcome | string enum[succeeded, failed, partial] | 是 | — |
| failures | integer | 是 | min=0.0 |
| audit_evidence | string | 是 | minLength=1, maxLength=600 |
| business_evidence | string | 是 | minLength=1, maxLength=600 |
| external_evidence | string | 是 | minLength=1, maxLength=600 |

### `ResolutionIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| taskId | string nullable | 否 | pattern='^[A-Za-z0-9_-]{1,100}$' |
| confirmedNotCreated | boolean | 否 | default=False |
| note | string | 是 | minLength=1, maxLength=500 |

### `Resolve`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| source | string | 是 | minLength=1, maxLength=2048 |

### `Result`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| repository | string | 是 | — |
| tag | string nullable | 是 | — |
| files | array<`File`> | 是 | — |

### `Review`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| verdict | string enum[通过, 可修复, 不通过] | 是 | — |
| note | string | 否 | default='', maxLength=500 |
| revision | integer | 是 | min=0.0 |

### `ReviewSummary`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| action | string | 是 | — |
| created_at | string(date-time) | 是 | — |

### `Revoke`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| requestId | string(uuid) | 是 | — |
| reason | string | 是 | pattern='^[A-Z][A-Z0-9_]{0,63}$' |

### `RoleCreate`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| code | string | 是 | minLength=2, maxLength=32 |
| name | string | 是 | minLength=1, maxLength=64 |
| apiTier | string | 否 | default='readwrite' |
| permissions | array<string> | 否 | — |

### `RolePatch`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| name | string nullable | 否 | maxLength=64 |
| apiTier | string nullable | 否 | — |
| permissions | array<string> nullable | 否 | — |

### `Rollout`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| requestId | string(uuid) | 是 | — |
| generation | integer | 是 | min=0.0, exclusiveMax=9.223372036854776e+18 |
| version | string | 是 | pattern='^(?:0\|[1-9][0-9]{0,3})(?:\\.(?:0\|[1-9][0-9]{0,3})){2}$' |
| state | string enum[active, withdrawn] | 是 | — |

### `Run`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| run_id | integer | 是 | — |
| source | string | 是 | — |
| status | string | 是 | — |
| queued_at | string(date-time) | 是 | — |
| started_at | string(date-time) nullable | 是 | — |
| finished_at | string(date-time) nullable | 是 | — |
| target_count | integer | 是 | — |
| successes | integer | 是 | — |
| failures | integer | 是 | — |
| replay_of | integer nullable | 是 | — |
| claim_id | string nullable | 是 | — |
| worker_instance | string nullable | 是 | — |
| child_pid | integer nullable | 是 | — |
| heartbeat_at | string(date-time) nullable | 是 | — |
| progress_at | string(date-time) nullable | 是 | — |
| progress | string nullable | 是 | — |
| actions | array<string const='cancel'> | 是 | — |

### `RunPage`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| items | array<`Run`> | 是 | — |
| next_cursor | integer nullable | 是 | — |

### `RuntimeCandidatePreview`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| expectedDraftVersion | integer | 是 | min=0.0 |
| expectedPublishedVersion | integer nullable | 是 | min=1.0 |
| payload | object | 是 | — |
| sourceRevisionVersion | integer nullable | 否 | min=1.0 |

### `RuntimeConfigCreate`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| configKey | string | 是 | minLength=1, maxLength=128, pattern='^[a-z][a-z0-9_.-]*$' |
| displayName | string | 是 | minLength=1, maxLength=256 |
| jsonSchema | object nullable | 否 | — |
| draftPayload | object nullable | 否 | — |

### `RuntimeDraftUpdate`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| expectedDraftVersion | integer | 是 | min=0.0 |
| payload | object | 是 | — |

### `RuntimePublish`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| expectedDraftVersion | integer | 是 | min=0.0 |
| expectedPublishedVersion | integer nullable | 否 | min=1.0 |
| payload | object nullable | 否 | — |
| sourceRevisionVersion | integer nullable | 否 | min=1.0 |
| comment | string nullable | 否 | maxLength=2000 |

### `RuntimeRollback`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| expectedDraftVersion | integer | 是 | min=0.0 |
| targetVersion | integer | 是 | min=1.0 |
| comment | string nullable | 否 | maxLength=2000 |

### `RuntimeSchemaPreview`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| payload | object | 是 | — |

### `RuntimeSecretUpsert`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| value | string | 是 | minLength=1, maxLength=16384 |

### `SalesOrderLineOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| id | integer | 是 | — |
| order_pk | integer | 是 | — |
| external_line_id | string | 是 | — |
| spu_pk | integer nullable | 否 | — |
| sku_pk | integer nullable | 否 | — |
| quantity | string nullable | 否 | — |
| unit_price | string nullable | 否 | — |
| created_at | string(date-time) nullable | 否 | — |
| updated_at | string(date-time) nullable | 否 | — |

### `SalesOrderOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| id | integer | 是 | — |
| shop_pk | integer | 是 | — |
| order_id | string | 是 | — |
| status | string nullable | 否 | — |
| currency | string nullable | 否 | — |
| payment_amount | string nullable | 否 | — |
| total_amount | string nullable | 否 | — |
| order_time | string(date-time) nullable | 否 | — |
| order_modify_time | string(date-time) nullable | 否 | — |
| paid_at | string(date-time) nullable | 否 | — |

### `ScopeIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| sellerId | string | 是 | minLength=1, maxLength=128 |
| advertiserId | string | 是 | minLength=1, maxLength=128 |
| shopName | string nullable | 否 | — |

### `SessionIn`

```text
会话信息
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| sessionId | string | 是 | minLength=1, maxLength=128 |
| tabId | integer nullable | 否 | — |
| tabUrl | string nullable | 否 | — |
| startedAt | string(date-time) | 是 | — |

### `Settings`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| minimum | number | 否 | default=8, min=1.0, max=120.0 |
| maxJoins | integer | 否 | default=1, min=0.0, max=1.0 |
| requireReference | boolean | 否 | default=False |
| autoRepair | boolean | 否 | default=True |

### `Shop`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| shopPk | string | 是 | — |
| label | string | 是 | — |

### `ShopFreshnessOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| shop_id | string | 是 | — |
| name | string | 是 | — |
| synced_at | string(date-time) nullable | 是 | — |
| severity | string | 是 | — |

### `ShopOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| id | integer | 是 | — |
| platform | string | 是 | — |
| shop_id | string | 是 | — |
| shop_code | string nullable | 否 | — |
| discovered_at | string(date-time) nullable | 否 | — |
| plugin_sources | array<`ShopPluginSourceOut`> | 否 | — |
| auth_state | string | 否 | default='unauthorized' |
| account_name | string nullable | 否 | — |
| shop_alias | string nullable | 否 | — |
| region | string nullable | 否 | — |
| seller_type | string nullable | 否 | — |
| status | string nullable | 否 | — |
| opened_date | string(date) nullable | 否 | — |
| credential_id | integer nullable | 否 | — |
| service_id | string nullable | 否 | — |
| app_credentials_configured | boolean | 否 | default=False |
| synced_at | string(date-time) nullable | 否 | — |
| created_at | string(date-time) nullable | 否 | — |
| updated_at | string(date-time) nullable | 否 | — |

### `ShopPluginSourceOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| source | string | 是 | — |
| last_received_at | string(date-time) nullable | 否 | — |
| observed_at | string(date-time) nullable | 否 | — |
| plugin_version | string nullable | 否 | — |

### `ShopRegisterBody`

```text
POST body for ``/v2/admin/shops/register``.
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| platform | string const='tiktok' | 否 | default='tiktok' |
| shop_id | string | 是 | minLength=1, maxLength=64 |
| account_name | string nullable | 否 | maxLength=200 |
| region | string nullable | 否 | maxLength=16 |
| seller_type | string nullable | 否 | maxLength=32 |
| opened_date | string(date) nullable | 否 | — |
| service_id | string nullable | 否 | minLength=1, maxLength=64 |
| app_key | string nullable | 否 | minLength=1, maxLength=128 |
| app_secret | string(password) nullable | 否 | — |

### `ShopRegisterResponse`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| created | boolean | 是 | — |
| shop | `ShopOut` | 是 | — |

### `ShopSummaryOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| shops | array<`ShopFreshnessOut`> | 是 | — |
| healthy | integer | 是 | — |
| badge | string | 是 | — |
| threshold_minutes | integer | 是 | — |

### `ShopUpdateBody`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| opened_date | string(date) nullable | 否 | — |
| shop_alias | string nullable | 否 | maxLength=200 |
| service_id | string nullable | 否 | minLength=1, maxLength=64 |
| app_key | string nullable | 否 | minLength=1, maxLength=128 |
| app_secret | string(password) nullable | 否 | — |

### `ShopUpdateResponse`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| shop | `ShopOut` | 是 | — |

### `StartIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| confirmPaid | boolean | 否 | default=False |

### `Statement`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| shop | `Shop` | 是 | — |
| statementId | string | 是 | — |
| aliasId | string nullable | 否 | — |
| statementTime | string | 是 | — |
| currency | string | 是 | — |
| net | string nullable | 是 | — |
| status | string enum[PAID, PROCESSING, FAILED, OTHER, UNKNOWN] | 是 | — |
| rawStatus | string nullable | 是 | — |
| link | string enum[LINKED, WAITING, NO_REFERENCE] | 是 | — |
| payoutId | string nullable | 是 | — |
| check | string enum[MATCH, AMOUNT_MISMATCH, MISSING_AMOUNT, UNVERIFIED, NO_DETAILS, COUNT_MISMATCH] | 是 | — |
| verified | boolean | 是 | — |
| delta | string nullable | 是 | — |
| formulaDelta | string nullable | 是 | — |
| formulaIssues | integer nullable | 是 | — |
| revision | integer | 是 | — |

### `StatementDetail`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| meta | `Meta` | 是 | — |
| item | `Statement` | 是 | — |
| revenue | string nullable | 是 | — |
| fee | string nullable | 是 | — |
| adjustment | string nullable | 是 | — |
| paymentTime | string nullable | 是 | — |
| detailNet | string nullable | 是 | — |
| detailCount | integer nullable | 是 | — |
| items | array<`Transaction`> | 是 | — |
| total | integer nullable | 是 | — |
| nextCursor | string nullable | 是 | — |

### `StatementList`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| meta | `Meta` | 是 | — |
| items | array<`Statement`> | 是 | — |
| total | integer | 是 | — |
| nextCursor | string nullable | 是 | — |

### `StopProof`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| claim_id | string nullable | 是 | — |
| stop_evidence | string | 是 | minLength=1, maxLength=600 |

### `StoreTotals`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| shop | `Shop` | 是 | — |
| totals | `Metrics` | 是 | — |

### `Submit`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| jobId | string | 是 | pattern='^[a-f0-9]{32}$' |
| videoId | integer | 是 | exclusiveMin=0.0 |
| referenceId | integer nullable | 否 | exclusiveMin=0.0 |
| target | string nullable | 否 | pattern='^[a-f0-9]{32}$' |
| settings | `Settings` | 否 | — |

### `SupplierRecordInBody`

```text
一条供应商上报。

稳定身份：有数字 sellerUserId 用 user:<userId>，否则用 member:<sellerMemberId>。
sellerMemberId 是上报原始串（b2b-... 或店铺登录名），必填；sellerUserId 可空。
老客户端只带 sellerUserId 时沿用它作为 sellerMemberId。
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| sellerUserId | string nullable | 否 | maxLength=64 |
| sellerMemberId | string nullable | 否 | maxLength=128 |
| shopName | string | 是 | minLength=1, maxLength=128 |
| offerId | string nullable | 否 | maxLength=64 |
| zhilRate | string | 是 | minLength=1, maxLength=32 |
| shopData | array<object> nullable | 否 | — |

### `SupplierUpsertRequest`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| records | array<`SupplierRecordInBody`> | 是 | minItems=1, maxItems=500 |

### `SyncFreshnessOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| server_time | string(date-time) | 是 | — |
| shop_pk | integer | 是 | — |
| shop_id | string | 是 | — |
| sources | array<`FreshnessSourceOut`> | 是 | — |

### `SyncJobDefinitionOut`

```text
Registered scheduler job plus operator control state.
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| latest_run | `LatestRunOut` | 否 | — |
| job_name | string | 是 | — |
| module_path | string | 是 | — |
| entrypoint | string | 是 | — |
| interval_seconds | integer | 是 | — |
| queued | boolean | 是 | — |
| is_tiktok | boolean | 是 | — |
| enabled | boolean | 是 | — |
| scope_type | string | 是 | — |
| last_status | `SyncJobStatusOut` | 是 | — |
| is_exception | boolean | 是 | — |

### `SyncJobEnabledBody`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| enabled | boolean | 是 | — |

### `SyncJobEnabledResponse`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| job_name | string | 是 | — |
| enabled | boolean | 是 | — |
| updated_at | string(date-time) | 是 | — |

### `SyncJobShopOut`

```text
TikTok shop that can be selected for a per-shop manual run.
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| shop_pk | integer | 是 | — |
| shop_id | string | 是 | — |
| account_name | string nullable | 否 | — |
| shop_alias | string nullable | 否 | — |
| status | string nullable | 否 | — |

### `SyncJobStatusOut`

```text
一个周期作业的同步健康状态。
```

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| job_name | string | 是 | — |
| interval_seconds | integer nullable | 是 | — |
| last_run_at | string(date-time) nullable | 是 | — |
| last_finished_at | string(date-time) nullable | 是 | — |
| last_status | string nullable | 是 | — |
| last_error | string nullable | 是 | — |
| next_expected_at | string(date-time) nullable | 是 | — |
| lag_seconds | number nullable | 是 | — |
| cycles_late | number nullable | 是 | — |
| severity | string | 是 | — |

### `SyncJobTriggerBody`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| shop_id | string nullable | 否 | minLength=1, maxLength=64 |

### `SyncJobTriggerResponse`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| run_id | integer nullable | 否 | — |
| accepted | boolean | 是 | — |
| job_name | string | 是 | — |
| shop_id | string nullable | 是 | — |
| accepted_at | string(date-time) | 是 | — |
| message | string | 是 | — |

### `SyncJobsOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| server_time | string(date-time) | 是 | — |
| jobs | array<`SyncJobDefinitionOut`> | 是 | — |
| tiktok_shops | array<`SyncJobShopOut`> | 是 | — |

### `SyncStatusOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| server_time | string(date-time) | 是 | — |
| jobs | array<`SyncJobStatusOut`> | 是 | — |

### `Target`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| target | string | 是 | — |
| attempts | array<`Attempt`> | 否 | — |

### `TemplateIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| humanId | string | 是 | pattern='^[1-9][0-9]{0,18}$' |
| name | string | 是 | minLength=1, maxLength=80 |
| assetIds | array<string> | 是 | minItems=1 |

### `TerminateIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| confirmTerminate | boolean const=True | 是 | — |

### `TodayRunCompleteIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| observedAt | string(date-time) | 是 | — |

### `TodayRunCompleteRequest`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| protocolVersion | integer | 否 | default=4 |
| requestId | string nullable | 否 | minLength=1, maxLength=128 |
| scope | `ScopeIn` | 是 | — |
| run | `TodayRunCompleteIn` | 是 | — |

### `TodayRunStartIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| snapshotId | string | 是 | minLength=1, maxLength=128 |
| endpoint | string | 是 | minLength=1, maxLength=512 |
| day | string(date) | 是 | — |
| observedAt | string(date-time) | 是 | — |
| listedCampaignCount | integer | 是 | min=0.0 |
| selectedCampaignIds | array<string> | 是 | maxItems=10000 |

### `TodayRunStartRequest`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| protocolVersion | integer | 否 | default=4 |
| requestId | string nullable | 否 | minLength=1, maxLength=128 |
| scope | `ScopeIn` | 是 | — |
| run | `TodayRunStartIn` | 是 | — |

### `Toggle`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| enabled | boolean | 是 | — |

### `TokenRegistration`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| requestId | string(uuid) | 是 | — |
| displayName | string | 是 | minLength=1, maxLength=64 |
| shopPks | array<integer> | 否 | minItems=1 |
| installationId | string(uuid) | 是 | — |
| os | string enum[windows, linux] | 是 | — |
| agentVersion | string | 是 | pattern='^[a-zA-Z0-9.+_-]{1,64}$' |
| tokenHash | string | 是 | pattern='^[0-9a-f]{64}$' |

### `Transaction`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| shop | `Shop` | 是 | — |
| statementId | string | 是 | — |
| transactionId | string | 是 | — |
| statementTime | string | 是 | — |
| transactionTime | string nullable | 是 | — |
| orderCreatedAt | string nullable | 是 | — |
| currency | string | 是 | — |
| type | string | 是 | — |
| orderId | string nullable | 是 | — |
| adjustmentOrderId | string nullable | 是 | — |
| adjustmentId | string nullable | 是 | — |
| status | string enum[PAID, PROCESSING, FAILED, OTHER, UNKNOWN] | 是 | — |
| net | string nullable | 是 | — |
| revenue | string nullable | 是 | — |
| fee | string nullable | 是 | — |
| adjustment | string nullable | 是 | — |
| formulaDelta | string nullable | 是 | — |
| selectedAmount | string nullable | 是 | — |

### `TransactionDetail`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| meta | `Meta` | 是 | — |
| item | `Transaction` | 是 | — |
| parts | array<`Part`> | 是 | — |
| linkedOrderId | string nullable | 是 | — |

### `TransactionList`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| meta | `Meta` | 是 | — |
| items | array<`Transaction`> | 是 | — |
| total | integer | 是 | — |
| nextCursor | string nullable | 是 | — |

### `Trend`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| day | string | 是 | — |
| totals | `Metrics` | 是 | — |

### `UnlinkAssetsIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| assetIds | array<integer> | 是 | minItems=1 |

### `UserCreate`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| username | string | 是 | minLength=2, maxLength=32 |
| displayName | string | 是 | minLength=1, maxLength=64 |
| password | string | 是 | minLength=1, maxLength=128 |
| roles | array<string> | 否 | — |

### `UserPatch`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| displayName | string nullable | 否 | maxLength=64 |
| status | string nullable | 否 | — |
| roles | array<string> nullable | 否 | — |

### `ValidationError`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| loc | array<string \| integer> | 是 | — |
| msg | string | 是 | — |
| type | string | 是 | — |
| input | any | 否 | — |
| ctx | object | 否 | — |

### `VideoGenerationBatchIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| requestId | string | 是 | pattern='^[A-Za-z0-9_-]{1,100}$' |
| workflowId | string | 是 | minLength=1, maxLength=120 |
| workflowVersion | integer | 是 | min=1.0 |
| mode | string enum[dry-run, live] | 否 | default='dry-run' |
| items | array<`VideoGenerationBatchItemIn`> | 是 | minItems=1, maxItems=2000 |

### `VideoGenerationBatchItemIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| productImage | `VideoGenerationMediaRefIn` | 是 | — |
| referenceVideo | `VideoGenerationMediaRefIn` | 是 | — |
| seed | integer nullable | 否 | min=0.0, max=9007199254640991.0 |

### `VideoGenerationCancelIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| reason | string nullable | 否 | maxLength=500 |

### `VideoGenerationEstimateIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| providerProfileId | string | 是 | minLength=1, maxLength=100 |
| skuName | string | 是 | minLength=1, maxLength=150 |
| gpuCount | integer | 是 | min=1.0, max=8.0 |

### `VideoGenerationMediaRefIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| assetId | string | 是 | minLength=1, maxLength=32 |

### `VideoGenerationProviderProfileIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| provider | string nullable | 否 | pattern='^[a-z][a-z0-9_-]{0,31}$' |
| credentialRef | string nullable | 否 | maxLength=150 |
| config | object | 否 | — |
| concurrency | integer | 否 | default=1, min=1.0, max=8.0 |
| priority | integer | 否 | default=100, min=0.0, max=100000.0 |
| enabled | boolean | 否 | default=False |

### `VideoGenerationStartIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| providerProfileId | string | 是 | minLength=1, maxLength=100 |
| skuName | string | 是 | minLength=1, maxLength=150 |
| gpuCount | integer | 是 | min=1.0, max=8.0 |
| confirmPaid | boolean | 否 | default=False |

### `VideoGenerationWorkflowBindingIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| workflowId | string | 是 | minLength=1, maxLength=120 |
| workflowVersion | integer | 是 | min=1.0 |
| graph | object nullable | 否 | — |
| validation | object | 否 | — |
| workflowVersionId | string nullable | 否 | maxLength=100 |
| default | boolean | 否 | default=False |

### `tts_erp_v2__api__v2__media___schemas__ConfirmOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| asset_id | integer | 是 | — |
| status | string | 是 | — |
| object_key | string | 是 | — |
| size_bytes | integer | 是 | — |
| content_type | string | 是 | — |
| url | string nullable | 否 | — |
| url_expires_at | string(date-time) nullable | 否 | — |

### `tts_erp_v2__api__v2__media___schemas__UploadUrlIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| filename | string | 是 | minLength=1, maxLength=255 |
| contentType | string | 是 | minLength=1, maxLength=127 |
| sizeBytes | integer | 是 | min=1.0 |
| tags | array<string> | 否 | — |
| isPortrait | boolean | 否 | default=False |

### `tts_erp_v2__api__v2__media___schemas__UploadUrlOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| asset_id | integer | 是 | — |
| object_key | string | 是 | — |
| upload_url | string | 是 | — |
| upload_expires_at | string(date-time) | 是 | — |
| required_headers | object | 是 | — |

### `tts_erp_v2__api__v2__spu_images__ConfirmOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| image_id | integer | 是 | — |
| status | string | 是 | — |
| object_key | string | 是 | — |
| size_bytes | integer | 是 | — |
| content_type | string | 是 | — |
| url | string nullable | 否 | — |
| url_expires_at | string(date-time) nullable | 否 | — |

### `tts_erp_v2__api__v2__spu_images__UploadUrlIn`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| shop_pk | integer | 是 | min=1.0 |
| spu_pk | integer | 是 | min=1.0 |
| filename | string | 是 | minLength=1, maxLength=255 |
| content_type | string | 是 | minLength=1, maxLength=127 |
| size_bytes | integer | 是 | min=1.0 |

### `tts_erp_v2__api__v2__spu_images__UploadUrlOut`

| 字段 | 类型 | 必填 | 约束 / 默认 |
| --- | --- | --- | --- |
| image_id | integer | 是 | — |
| object_key | string | 是 | — |
| upload_url | string | 是 | — |
| upload_expires_at | string(date-time) | 是 | — |
| required_headers | object | 是 | — |
