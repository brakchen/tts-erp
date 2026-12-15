# ERP frontend

React/TypeScript/Vite/free HeroUI serving the existing FastAPI page URLs. The [current workspace pages](../docs/guides/current-pages.md) and the anonymous login now use the shared frontend renderer. Source integration
and a built package do not by themselves mean this version has been deployed to production.

## Install, build and test

Use Node **22.22.2 or newer in the 22.x line** (validated on 22.23.3). From the repository root:

```bash
npm ci --include=dev --prefix frontend
bash scripts/build_frontend.sh
PG_DOCKER='' bash scripts/test_isolated.sh frontend
PG_DOCKER='' bash scripts/test_isolated.sh api tests/api/test_frontend_pages.py
```

Do not run Vitest/npm test/pytest directly. The isolated wrapper creates a per-run DB clone even for
mock-only frontend checks. Build-dependent selections prepare the current worktree artifact;
`tests/frontend/test_components.py` invokes Vitest inside that isolated test run. The fast baseline
includes the adapter, frontend source/build contracts and backend page/API tests. The local mock
browser regression layer has been retired. Live `tests/e2e/` smoke remains explicit via
`PG_DOCKER='' bash scripts/test_isolated.sh e2e` in its prepared environment and still uses Playwright/Chromium.
Component and HTTP checks do not establish native layout, focus, cookie or CORS behavior. Missing
dependencies/builds are failures, not skipped coverage. Production-mode shells omit dev dependencies
by default, hence the explicit `--include=dev`; the component adapter explicitly uses `NODE_ENV=test`.

Component interactions must follow the widget's public keyboard model: enter a composite table with
Tab and move between cells with arrow keys before activating a child control. Calling a nested
button's `focus()` alone does not synchronize React Aria's collection focus. Keep independent editing
scenarios in separate cases so each retains meaningful failure/retry assertions within the case budget.
JSDOM does not load the application's HeroUI CSS, including disabled `pointer-events: none`; when
checking a disabled control followed by asynchronous enabling, finish its pending press timers while
it is still disabled, then assert enabling alone makes no write and a new explicit action is required.
Confirm suspected native interaction defects with the actual styles loaded before changing product code.

## Development

`npm run dev --prefix frontend` binds Vite to loopback. For a deliberately prepared **local** FastAPI,
set `TTS_ERP_FRONTEND_DEV_ORIGIN` to its loopback Vite origin (including port). Open the protected
FastAPI page, not an independent frontend login/origin. Root path, menu and permission authority remain
on FastAPI; the renderer injects the official React refresh preamble and Vite client. Verify hot
updates manually against those local services; the retired browser regression no longer exercises HMR.
Do not edit production `.env`, open wildcard CORS, or expose keys through `VITE_*`.

## Artifacts and ownership

The React business pages share the workspace shell, `PageIntro`, and `app/workspace.css` layout
classes. The shared palette is imported from `tts_erp_v2/static/css/tokens.css`, also consumed by
the unified `spu-roi` page. The old `focused-spus` URL redirects to its focused view. The desktop navigation is dark green; surfaces,
filter panels, tables, and responsive content spacing use the same light theme. Component
interaction and state styling remain owned by HeroUI. No API or financial calculation is moved
into the presentation layer.

HeroUI and semantic frontend tables use `shared/tables.css` through public slot `className` props
or equivalent semantic native-table markup. The flat secondary variant avoids nested card
surfaces; scroll regions remain keyboard-focusable, row controls retain their accessible names,
and all original sort, expand, write-permission and recovery handlers are preserved.

The anonymous login uses the shared `AppShell` fullscreen layout, retaining one header and main
landmark without the business-page header spacing or content-width limit. Its brand panel and
scoped styles live in `src/pages/login/`; below 768px the composition becomes one column and
decorative content is reduced. HeroUI owns input, button, validation and focus behavior, including
the native `InputGroup` password toggle. Login requests, canonical return paths, throttling and
explicit session recovery continue to use the existing authentication contract.

`build_frontend.sh` typechecks, builds `frontend/dist`, then packages all Vite outputs (including
`.vite/manifest.json` and `.vite/license.md`) into the ignored `tts_erp_v2/static/frontend/<releaseId>/`.
The content-addressed ID and `static/frontend/release.json` select one coherent package. Older release
assets are retained; packaging does not remove them. Copy the complete assets/metadata with the same
backend release; production does not run Node/Vite or install npm dependencies. Packaging is not a
production deployment command or a guarantee of zero-downtime switching.

Bootstrap IDs: `frontend-bootstrap` / `frontend-root`. `AppShell` is shared, navigation metadata comes
from the server, and page modules own content only. Preserve the single backend migration set; missing
assets fail explicitly rather than falling back to legacy HTML. Native HeroUI styling is imported once;
there is no Bootstrap/legacy JS in migrated documents. See the approved standard and P0/P1 checkpoint:

Navigation visuals (brand, groups, menu rows, active indicator and global header) are owned by
`tts_erp_v2/static/css/navigation.css`, imported once by React. Both profitability URLs load
`src/pages/spu-profitability/`, including profile defaults, exact/persistent SPU scopes, all
current and forecast metrics, and nested price statistics. The legacy evidence panel and its drill-down endpoints have been retired. React owns
filters, requests and detail content; the HeroUI Table shared by both SPU views uses the same slots as ad daily,
with sticky product and checkbox columns, page selection and server sorting. It does not
mount the retired whole-page kernel. See the [current query contract](../docs/design/spu-profitability-technical-design.md) for scope and model parameters. See the [SPU migration record](../docs/archive/2026-12-15/plans/spu-react-migration-2026-11-01.md).

Focused SPUs remain visible as removable tags inside the search field, as requested by the user.
The existing HeroUI 3.2.6 / MIT [TagGroup](https://heroui.com/en/docs/react/components/tag-group)
owns tag keyboard/removal interaction. A removal uses the existing explicit single-mutation
handler and changes the displayed membership only after its receipt; readonly, failed-write
readback and Retry-After guards remain in that handler. No separate collapsed selected list.

- [Frontend standard](../docs/guides/frontend-development.md)
- [Migration design](../docs/archive/2026-12-15/plans/frontend-progressive-migration.md)
- [P0/P1 implementation](../docs/archive/2026-12-15/plans/frontend-p01-implementation.md)
- [Dependencies and licenses](NOTICE.md)
