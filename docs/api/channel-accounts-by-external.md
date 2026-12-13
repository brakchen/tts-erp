# `GET /v2/commerce/channel-accounts/by-external/{shop_id}` — Spec

**Single source of truth** for the channel-account reverse-lookup
endpoint. If anything in `tts_erp_v2/api/v2/commerce.py` disagrees
with this file, this file wins.

> 机器可读契约（method / path / 角色 / 参数 / 状态码 / 响应模型字段）见
> [`_generated/endpoints.md`](_generated/endpoints.md)：由 `scripts/dump_api_contract.py`
> 从 `app.openapi()` 与 `access/_policy.py::required_role()` 生成，CI 校验一致性。
> 本文件只保留生成物推不出来的内容：错误 `detail` 体、示例、语义与实现指针。

---

## 1. URL

`GET /v2/commerce/channel-accounts/by-external/{shop_id}?platform={platform_string}`

`shop_id` 是路径参数；`platform` 是可选 query 参数，默认 `tiktok`、≤ 32 字符。
参数的类型与约束以生成物为准。

> **2026-09-05 rename**: path param was historically documented as
> `external_account_id` (when `commerce.shops` had that column). Per
> ADR-0003 §2.6 the column was renamed to `shop_id` and the path parameter
> followed. This doc is the spec — the path is `/by-external/{shop_id}`
> regardless of the historical column name.

---

## 2. Auth

| Layer | Requirement |
| --- | --- |
| Header | `Authorization: Bearer <key>` **or** `X-API-Key: <key>` |

角色档位是 `readonly`，分类来源是 `tts_erp_v2/access/_policy.py::_READONLY_PREFIXES`
的 `/v2/commerce/` 前缀；档位本身见生成物。

---

## 3. 200 response shape

单个 `ChannelAccountOut`；字段清单与类型见生成物的「请求与响应模型」。

响应由 `tts_erp_v2/api/v2/commerce.py::_row_to_channel_account` 构造，键集等于 `ChannelAccountOut` 的 19 个字段。`created_at` / `updated_at` 不由该映射器填充，恒为 `null`；`auth_state` 取 `unauthorized` / `authorized` / `reauthorize` / `unknown`。

---

## 4. 错误响应体

状态码与触发条件见生成物；下表只保留生成物里没有的 `detail` 体形状。

| Status | `detail` body |
| --- | --- |
| **401** | (auth middleware JSON `{"detail": "..."}`) |
| **403** | (auth middleware JSON `{"detail": "requires readonly"}`) |
| **404** | `{"detail": "channel account not found for platform='tiktok' shop_id='XYZ'"}` |

---

## 5. Examples

### 5.1 Happy path (default platform)

```bash
curl -sS -H "X-API-Key: $KEY" \
  "http://127.0.0.1:9877/v2/commerce/channel-accounts/by-external/7494763368967603447"
```

→ 200, body = `ChannelAccountOut`.

### 5.2 Explicit platform (foreseeable when miaoshou is onboarded)

```bash
curl -sS -H "X-API-Key: $KEY" \
  "http://127.0.0.1:9877/v2/commerce/channel-accounts/by-external/7494763368967603447?platform=miaoshou"
```

→ 200 if a miaoshou row with that external id exists, 404 otherwise.

### 5.3 Unknown shop_id

```bash
curl -sS -H "X-API-Key: $KEY" \
  "http://127.0.0.1:9877/v2/commerce/channel-accounts/by-external/DOES_NOT_EXIST"
```

→ 404:

```json
{
  "detail": "channel account not found for platform='tiktok' shop_id='DOES_NOT_EXIST'"
}
```

### 5.4 Known row, wrong platform

```bash
# TikTok row exists for "7494763368967603447"; ask for platform=miaoshou → 404
curl -sS -H "X-API-Key: $KEY" \
  "http://127.0.0.1:9877/v2/commerce/channel-accounts/by-external/7494763368967603447?platform=miaoshou"
```

→ 404 (prevents accidental cross-platform collisions).

---

## 6. Properties

| Property | Value |
| --- | --- |
| HTTP method | `GET` (idempotent) |
| Side effects | **none** |
| Caching | safe — channel_account rows are mutated rarely. Client-side caching is fine. |
| Pagination | n/a (single record) |
| Rate limiting | inherits the app-wide per-key bucket |

---

## 7. Implementation pointers

| Concern | File |
| --- | --- |
| Router | `tts_erp_v2/api/v2/commerce.py::get_channel_account_by_external` |
| SQL constant | `tts_erp_v2/api/v2/commerce.py::SQL_GET_CHANNEL_ACCOUNT_BY_EXTERNAL` |
| Row mapper | `tts_erp_v2/api/v2/commerce.py::_row_to_channel_account` |
| Response schema | `tts_erp_v2/api/schemas.py::ChannelAccountOut` |
| Role classification | `tts_erp_v2/access/_policy.py::_READONLY_PREFIXES` (`/v2/commerce/`) |
| Tests | `tests/api/test_commerce_by_external.py` (6 functional + 4 OpenAPI regression) |

---

## 8. Related routes

`GET /v2/commerce/channel-accounts`（列表，可按 `?platform=` 过滤）、
`GET /v2/commerce/channel-accounts/{shop_pk}`（按内部 bigint PK 查）与本端点
（按上游 shop_id 反查）合起来覆盖正向与反向两种查找，不必让调用方拉全表。
三条路由的 method / path / 参数见生成物。

## 店铺接入管理更新（2026-10-31）

该业务查询入口仅返回已授权店铺；未授权店铺返回 404。插件在授权前读取本店元数据请使用 `GET /v2/plugin/shops/{shop_id}`，需要 readwrite 及对应 seller scope。店铺管理列表/详情使用 `view=management` 查看全部登记记录。名称、区域不再通过 PATCH 编辑，由插件重新同步补齐空值。
