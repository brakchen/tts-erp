# Agent safety rules

This document contains detailed safety procedures referenced by the root `AGENTS.md`. The root safety boundaries remain authoritative.

## 1. Database environments

| Environment | Database | Agent policy |
| --- | --- | --- |
| Production | `tts_erp`, `tts_erp_prod`, `tts_erp_prod_*` | Read-only unless a documented guarded operation is explicitly authorized by the user |
| Tests | `tts_erp_test_template`, ephemeral `tts_erp_test_*` | Agents use only the isolated runner; every execution uses an ephemeral clone |

- `is_prod_shaped_db()` is implemented once in the standard-library-only `tts_erp_v2.db_safety` and re-exported by `tts_erp_v2.api.deps`. Passive test-run identity checks use the lightweight classifier; HTTP and destructive script operations still use the guards in `api.deps`.
- An unset `TTS_ERP_DB_URL` is treated as production-shaped (fail closed).
- Tests enter only through `scripts/test_isolated.sh`, which clones a per-run test DB and sets `TTS_ERP_DB_URL_TEST`; agents have no shared-database fallback.
- `tests/conftest.py` hard-exits with status 2 if the underlying framework would target a production-shaped database. This is not a warning-only check.
- `TTS_ERP_TEST_OFF=1` bypasses the test guard and risks live data. Agents must not set it.

## 2. Destructive operation guards

A destructive operation includes `DELETE`, `TRUNCATE`, `DROP`, an irreversible `UPDATE`, destructive schema migration, or a job that permanently replaces data.

### HTTP paths

Import and call:

```python
from tts_erp_v2.api.deps import require_destructive_guard

require_destructive_guard(request, op_name="descriptive-operation-name")
```

The guard rejects production-shaped databases unless `ALLOW_PROD_DESTRUCTIVE=1` is explicitly present in the human-operated environment.

The authorized business exception covers two single-record endpoints:

- `DELETE /v2/media/assets/{asset_id}` soft-deletes one unreferenced asset and attempts to remove its object. References from archived personas also block deletion.
- `DELETE /v2/media/digital-humans/{digital_human_id}` soft-deletes one persona and removes that persona's links. Its assets stay in the library.

Both endpoints require `readwrite` and the CSRF header for cookie-authenticated writes. Agents verify this behavior through the isolated runner.

### CLI scripts, migrations, and jobs

Import and call:

```python
from tts_erp_v2.api.deps import require_destructive_script_guard

require_destructive_script_guard(
    script_name="script-name",
    confirmation=confirmation,
    dangerous=dangerous,
)
```

- A dry run uses `dangerous=False` and may inspect a production-shaped database without mutating it.
- A real operation must require an explicit confirmation flag and the guard.
- Agent-authored destructive entry points without one of these guards are release-blocking findings.

Existing guarded paths include:

- `POST /v2/admin/purge-plugin-data`
- `DELETE /v2/intercept/configs/{id}`
- `POST /v2/intercept/configs/batch` with `action=delete`
- `DELETE /v2/spu_images/{id}`
- `scripts/oneoff_finance_reset.py`
- `scripts/oneoff_regen_finance_components.py`
- Alembic upgrade execution

`/v2/admin/purge-plugin-data` also requires:

1. `readwrite` role;
2. `?confirm=true` for execution (otherwise dry run);
3. production override via `ALLOW_PROD_PURGE=1`, or `?allow_prod=true` only when `TTS_ERP_ENVIRONMENT=dev`.

Agents must not enable these production override variables.

## 3. Migration policy

- Agents may create and validate migrations only through `scripts/test_isolated.sh`, against `tts_erp_test_template` and its ephemeral `tts_erp_test_*` clones.
- Agents never run production `alembic upgrade head` manually.
- CI 的 `scripts/check_destructive_migrations.py` 会拒绝未在 `scripts/destructive_migrations_allowlist.txt` 登记 revision 与授权来源的破坏性 `upgrade()`（`DROP COLUMN` / `DROP TABLE` / `TRUNCATE` / `DELETE FROM` / `op.drop_column()` / `op.drop_table()`）；只检查 `upgrade()`，`downgrade()` 不算。
- Pending production migrations are applied automatically by the deploy pipeline: on a forward deploy (target commit is a descendant of the deployed commit) with changes under `alembic/versions`, `prod_deploy.sh` runs `alembic upgrade head` on the production host before restarting the service, and aborts without restart on failure. Rollback deploys (old SHA) do not migrate, and downgrades are never executed.
- Production schema renames and data-moving migrations are manually coordinated with service restart.
- Do not restore or execute migration suites under `docs/archive/migrate-v1-to-v2-2026-08-29/`.
- Do not rebuild v1 `public.*` business tables.
- `public.fn_touch_updated_at()` supports updated-at triggers across the v2 database and must not be removed.

## 4. Credential policy

Credential management has one implementation:

```text
tts_erp_v2/proxy/token_service.py
```

Use its `encrypt`, `decrypt`, `load_credentials`, `upsert_credentials`, and `refresh_if_needed` behavior rather than reimplementing any part of the lifecycle.

Forbidden:

- querying the removed v1 `oauth_tokens` table;
- accessing the legacy oauth-receiver database;
- decrypting `integration.credentials` with Fernet directly;
- exposing `app_secret` in client-visible configuration or `.env` guidance;
- logging access tokens, refresh tokens, API keys, cookies, or decrypted credentials.

## 5. Authentication and API boundaries

- Authentication is always enforced; retired auth/page-gate environment variables cannot disable it.
- Where supported, use `Authorization: Bearer <key>` or `X-API-Key: <key>`. Session-only handlers such as finance and 1688 refund reconciliation require a signed-in user with the matching permission. Check handler dependencies as well as the route matrix.
- Role ordering is `readonly < readwrite < admin`.
- The role matrix lives in `docs/api/external-api.md` and `tts_erp_v2/access/_policy.py::required_role()`.
- New endpoints must have an explicit role or an intentional documented exemption.

Do not add or reconnect endpoints that mutate the real TikTok Shop, including:

- `POST /returns`
- `POST /cancellations`
- `POST /orders/<id>/confirm`
- `POST /orders/<id>/cancel`
- `POST /orders/<id>/update_status`
- `POST /orders/<id>/shipping_info`
- `POST /orders/<id>/verify_shipping`

## 6. Middleware and process boundaries

Do not change middleware registration order in `tts_erp_v2/app.py`.

Registration order:

```text
RateLimit → Auth → DocsAuth → CORS → AccessLog
```

Effective request order:

```text
AccessLog → CORS → DocsAuth → Auth → RateLimit
```

Auth must run before rate limiting can bucket requests by API key.

Changes to `tts_erp_v2/jobs/`, `tts_erp_v2/sync_worker/`, or analytics consumed by the worker
require publishing the affected worker release. See the [production deployment runbook](../ops/tts-erp.md#发布与回退).

## 7. Production-adjacent review checklist

Before completing a production-adjacent change, verify:

- The test command used `scripts/test_isolated.sh` and its test-shaped ephemeral clone; no alternate runner or shared database was used.
- No production override variable was set.
- Every destructive path calls the correct shared guard before issuing SQL.
- Dry run and real execution are distinguishable.
- Real execution requires explicit confirmation.
- Credentials flow through `token_service.py`.
- Endpoint auth role and exemption behavior match `docs/api/external-api.md`.
- No production migration, purge, restart, or store-writing request was executed by the agent.
