# `GET /v2/tiktok-shop/products/{product_id}` — Spec

**Single source of truth** for the TikTok Shop Get Product read-through.
If anything in the codebase (`tts_erp_v2/api/v2/tiktok_shop.py`,
`tts_erp_v2/proxy/tts_shop/products_api.py`) disagrees with this file,
this file wins — open an issue / fix the code, don't paper over the drift.

Upstream contract reference: `tts-partner-api-docs/Get Product.md`
(`GET /product/202309/products/{product_id}`).

> 机器可读契约（method / path / 角色 / 参数 / 状态码 / 响应模型字段）见
> [`_generated/endpoints.md`](_generated/endpoints.md)：由 `scripts/dump_api_contract.py`
> 从 `app.openapi()` 与 `access/_policy.py::required_role()` 生成，CI 校验一致性。
> 本文件只保留生成物推不出来的内容：服务端凭据、错误 `detail` 体、示例、语义与实现指针。

---

## 1. URL

`GET /v2/tiktok-shop/products/{product_id}?shop_pk={ca_id}[&return_under_review_version=][&return_draft_version=][&locale=]`

`product_id` 是路径参数；`shop_pk` 是必填 query 参数（int ≥ 1，内部 `commerce.shops.id`）。
其余三个 query 参数的类型、默认值与长度约束以生成物为准。

---

## 2. Auth

| Layer | Requirement |
| --- | --- |
| Header | `Authorization: Bearer <key>` **or** `X-API-Key: <key>` |
| Cookie | browser session cookie (`tts_erp_session`) — see `docs/archive/browser-login-design.md` |
| Upstream scope (TikTok app side) | **`seller.product.basic`** must be enabled on the Partner App. Missing → upstream returns `code=105005 "Access denied"` → our 502 with `upstream_code=105005`. |

角色档位是 `readonly`，分类来源是 `tts_erp_v2/access/_policy.py::_READONLY_PREFIXES`
的 `/v2/tiktok-shop/` 前缀；档位本身见生成物。

---

## 3. Required server-side credentials

| Item | Source | Purpose |
| --- | --- | --- |
| Issuing `service_id` | `integration.credentials.service_id` | Binds the shop token to the TikTok Partner App that issued it |
| App Key | `integration.tiktok_app_credentials.app_key` | Placed in the `app_key` query param + HMAC canonical |
| App Secret | `integration.tiktok_app_credentials.app_secret_ciphertext` | Fernet-decrypted in memory for HMAC-SHA256 signing |
| `TTS_ERP_FERNET_KEY` | `.env` | Decrypts token and App Secret ciphertext |

Legacy rows with `integration.credentials.service_id IS NULL` may use
`TIKTOK_SERVICE_ID/TIKTOK_APP_KEY/TIKTOK_APP_SECRET` only as one exact
single-app fallback until reauthorization. Missing or unresolved credentials →
500 with `detail: "signing/config error: ..."`.

---

## 4. 200 response shape

The upstream `data` payload returned **verbatim**. The upstream envelope
(`{code, message, request_id}`) is stripped after the success check.

We do **not** validate / model the response with Pydantic — the upstream
schema has hundreds of fields and changes without notice; the client
controls its own consumption of the shape.

Abridged example (real payload is far larger — see `tts-partner-api-docs/Get Product.md`):

```json
{
  "id": "1729592969712207008",
  "title": "Premium Yoga Leggings - Black",
  "status": "ACTIVATE",
  "audit": { "status": "APPROVED", "pre_approved_reasons": [] },
  "brand": { "id": "7082427311584347905", "name": "Bridge nook" },
  "category_chains": [
    { "id": "853000", "local_name": "Botol & Stoples Penyimpanan", "is_leaf": true, "parent_id": "851848" }
  ],
  "main_images": [ { "uri": "...", "urls": ["..."], "width": 600, "height": 600 } ],
  "skus": [ { "id": "10001", "seller_sku": "sku_name", "price": { "currency": "USD", "sale_price": "117.5" } } ],
  "create_time": 1234567890,
  "...": "...(see upstream docs for the full schema)..."
}
```

---

## 5. 错误响应体

状态码与触发条件见生成物；下表只保留生成物里没有的 `detail` 体形状。

| Status | `detail` body |
| --- | --- |
| **401** | (auth middleware JSON `{"detail": "..."}`) |
| **403** | (auth middleware JSON `{"detail": "requires readonly"}`) |
| **404** | `{"detail": "<message>"}` |
| **422** | standard FastAPI validation array OR `{"detail": "return_under_review_version and return_draft_version are mutually exclusive ..."}` |
| **429** | `{"detail": "upstream rate limit: ..."}` |
| **502** | `{"detail": {"message": "upstream returned a non-zero business code", "upstream_code": <int>, "upstream_message": <str>, "upstream_request_id": <str \| null>}}` |
| **502** | `{"detail": "upstream auth rejected: ..."}` |
| **502** | `{"detail": "upstream http error: ..."}` |
| **502** | `{"detail": "transient upstream error: ..."}` |
| **500** | `{"detail": "signing/config error: ..."}` |

---

## 6. Examples

### 6.1 Happy path

```bash
curl -sS -H "X-API-Key: $KEY" \
  "http://127.0.0.1:9877/v2/tiktok-shop/products/1729592969712207008?shop_pk=314"
```

→ 200, body = upstream `data` dict.

### 6.2 Under-review version with explicit locale

```bash
curl -sS -H "Authorization: Bearer $KEY" \
  "http://127.0.0.1:9877/v2/tiktok-shop/products/1729592969712207008?shop_pk=314&return_under_review_version=true&locale=en-US"
```

### 6.3 Mutually exclusive flags

```bash
curl -sS -H "X-API-Key: $KEY" \
  "http://127.0.0.1:9877/v2/tiktok-shop/products/1729592969712207008?shop_pk=314&return_under_review_version=true&return_draft_version=true"
```

→ 422, `{"detail": "return_under_review_version and return_draft_version are mutually exclusive ..."}`.

### 6.4 Upstream product not found

```bash
curl -sS -H "X-API-Key: $KEY" \
  "http://127.0.0.1:9877/v2/tiktok-shop/products/DOES_NOT_EXIST?shop_pk=314"
```

→ 502:

```json
{
  "detail": {
    "message": "upstream returned a non-zero business code",
    "upstream_code": 12000002,
    "upstream_message": "Product does not exist",
    "upstream_request_id": "202203070749000101890810281E8C70B7"
  }
}
```

### 6.5 Missing credentials

```bash
# commerce.shops has id=314, but integration.credentials
# has no row for provider='tiktok', external_account_id='7494763368967603447'
# (note: `integration.credentials.external_account_id` was NOT renamed by
# ADR-0003 §2.6 — only the commerce-side column became `shop_id`)
curl -sS -H "X-API-Key: $KEY" \
  "http://127.0.0.1:9877/v2/tiktok-shop/products/1729592969712207008?shop_pk=314"
```

→ 404, `{"detail": "integration.credentials missing for tiktok shop_id='7494763368967603447'"}`.

---

## 7. Properties

| Property | Value |
| --- | --- |
| HTTP method | `GET` (idempotent) |
| Side effects | **none** — pure read-through |
| Caching | **none** server-side. Every call hits upstream. Cache client-side if needed (the `data` shape is stable for the product's `status`; `audit` may change). |
| Pagination | n/a (single record) |
| Rate limiting | Internal: exponential backoff with jitter, 3 attempts total. Caller sees 429 only after budget exhausted. |

---

## 8. Implementation pointers

| Concern | File |
| --- | --- |
| Router | `tts_erp_v2/api/v2/tiktok_shop.py::router` |
| Proxy wrapper (credential resolve + envelope check) | `tts_erp_v2/proxy/tts_shop/products_api.py::get_product` |
| HTTP transport (HMAC signing, retry, classification) | `tts_erp_v2/proxy/tts_shop/client.py::TiktokShopClient` |
| Credential resolve | `tts_erp_v2/proxy/token_service.py::load_credentials` |
| App-key / app-secret resolve | `tts_erp_v2/proxy/token_service.py::resolve_tiktok_app_credentials` + `tiktok_auth.resolve_tiktok_app_credentials_for_shop` |
| Role classification (readonly) | `tts_erp_v2/access/_policy.py::_READONLY_PREFIXES` (`/v2/tiktok-shop/`) |
| Tests (proxy layer) | `tests/proxy/test_tts_shop_products_api.py` (14 cases) |
| Tests (API layer) | `tests/api/test_tiktok_shop_get_product.py` (14 + OpenAPI regression cases) |

---

## 9. Deferred endpoints

The 7 other Partner API product-domain GETs in `tts-partner-api-docs/` are
**not** yet wired:

- `GET /product/202312/prerequisites` — Check Listing Prerequisites
- `GET /product/202309/categories` — Get Categories
- `GET /product/202309/categories/{id}/attributes` — Get Attributes
- `GET /product/202309/brands` — Get Brands
- `GET /product/202309/categories/{id}/rules` — Get Category Rules
- `GET /product/202506/images/translation_tasks` — Get Image Translation Tasks (scope: `seller.product.optimize` — note typo in upstream docs)
- `GET /product/202604/opportunities/submissions` — Get Submission Records

When added they will live under `/v2/tiktok-shop/<resource>` and reuse
the proxy pattern + `_map_proxy_error` defined for Get Product.
