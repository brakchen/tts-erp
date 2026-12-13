# `GET /v2/commerce/channel-accounts/by-external/{shop_id}` — Spec

**Single source of truth** for the channel-account reverse-lookup
endpoint. If anything in `tts_erp_v2/api/v2/commerce.py` disagrees
with this file, this file wins.

---

## 1. URL

```
GET /v2/commerce/channel-accounts/by-external/{shop_id}
    ?platform={platform_string}     # optional, default "tiktok"
```

| Component | In | Required | Type | Notes |
| --- | --- | --- | --- | --- |
| `shop_id` | path | yes | string | Upstream shop_id (e.g. TikTok shop_id). Example: `7494763368967603447`. |
| `platform` | query | no | string, ≤ 32 chars | Default `"tiktok"`. **Required for uniqueness** — `shop_id` is only unique within a platform, not globally. |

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
| Role | **`readonly`** (whole `/v2/commerce/*` prefix is classified readonly in `tts_erp_v2/access/_policy.py::_READONLY_PREFIXES`) |

---

## 3. 200 response shape

A single `ChannelAccountOut` (see `tts_erp_v2/api/schemas.py`):

```json
{
  "id": 314,
  "platform": "tiktok",
  "shop_id": "7494763368967603447",
  "shop_code": null,
  "discovered_at": null,
  "plugin_sources": [],
  "auth_state": "authorized",
  "account_name": "Bridge nook",
  "shop_alias": null,
  "region": "VN",
  "seller_type": "CROSS_BORDER",
  "status": "active",
  "opened_date": null,
  "credential_id": null,
  "service_id": null,
  "app_credentials_configured": false,
  "synced_at": "2026-09-04T13:22:11Z",
  "created_at": null,
  "updated_at": null
}
```

响应由 `tts_erp_v2/api/v2/commerce.py::_row_to_channel_account` 构造，键集等于 `ChannelAccountOut` 的 19 个字段。`created_at` / `updated_at` 不由该映射器填充，恒为 `null`；`auth_state` 取 `unauthorized` / `authorized` / `reauthorize` / `unknown`。

---

## 4. Status code matrix

| Status | When | `detail` body |
| --- | --- | --- |
| **200** | row matches `(platform, shop_id)` | the `ChannelAccountOut` object |
| **401** | missing / invalid / disabled API key | (auth middleware JSON `{"detail": "..."}`) |
| **403** | key role < readonly | (auth middleware JSON `{"detail": "requires readonly"}`) |
| **404** | no row matches | `{"detail": "channel account not found for platform='tiktok' shop_id='XYZ'"}` |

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

## 7. Discovery

| Need | Where |
| --- | --- |
| Live route list | `GET /endpoints` |
| OpenAPI schema | `GET /openapi.json` |
| Swagger UI | `GET /docs` |
| ReDoc UI | `GET /redoc` |

---

## 8. Implementation pointers

| Concern | File |
| --- | --- |
| Router | `tts_erp_v2/api/v2/commerce.py::get_channel_account_by_external` |
| SQL constant | `tts_erp_v2/api/v2/commerce.py::SQL_GET_CHANNEL_ACCOUNT_BY_EXTERNAL` |
| Row mapper | `tts_erp_v2/api/v2/commerce.py::_row_to_channel_account` |
| Response schema | `tts_erp_v2/api/schemas.py::ChannelAccountOut` |
| Role classification | `tts_erp_v2/access/_policy.py::_READONLY_PREFIXES` (`/v2/commerce/`) |
| Tests | `tests/api/test_commerce_by_external.py` (6 functional + 4 OpenAPI regression) |

---

## 9. Related routes

| Route | Purpose |
| --- | --- |
| `GET /v2/commerce/channel-accounts` | List all accounts (filter `?platform=`) |
| `GET /v2/commerce/channel-accounts/{shop_pk}` | Look up by internal bigint PK |
| `GET /v2/commerce/channel-accounts/by-external/{shop_id}` | **This endpoint** — look up by upstream shop_id |

The three together cover both forward and reverse lookup patterns
without forcing callers to dump the table.


## 店铺接入管理更新（2026-10-31）

该业务查询入口仅返回已授权店铺；未授权店铺返回 404。插件在授权前读取本店元数据请使用 `GET /v2/plugin/shops/{shop_id}`，需要 readwrite 及对应 seller scope。店铺管理列表/详情使用 `view=management` 查看全部登记记录。名称、区域不再通过 PATCH 编辑，由插件重新同步补齐空值。
