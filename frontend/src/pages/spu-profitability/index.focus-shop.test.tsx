import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import Page from './index';
import Selection from './Selection';
import type { FrontendBootstrap } from '../../shared/contracts';
import { datePresets, reportingDate } from './query';

vi.mock('./ProfitabilityTable', () => ({ sortLabel: (value: string) => value, ProfitabilityTable: ({ rows, selected, onSelect }: { rows: { spu_id: string }[]; selected: readonly string[]; onSelect: (id: string, selected: boolean) => void }) => <div aria-label="TEST 盈利行">{rows.map((row) => <span key={row.spu_id}>{row.spu_id}<input type="checkbox" aria-label={`导出选择 ${row.spu_id}`} checked={selected.includes(row.spu_id)} onChange={(event) => onSelect(row.spu_id, event.target.checked)} /></span>)}</div> }));
const exportActions = vi.hoisted(() => ({ build: vi.fn(), download: vi.fn() }));
vi.mock('./exportIds', async (original) => ({ ...await original<typeof import('./exportIds')>(), buildSpuIdWorkbook: exportActions.build, downloadFile: exportActions.download }));
// Keep Summary real by default for layout, dates and the focused-save integration.
// Request/selection cases opt out explicitly; Summary.test.tsx owns metric detail.
const componentScope = vi.hoisted(() => ({ renderSummary: true }));
vi.mock('./Summary', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./Summary')>();
  return { ...actual, Summary: (props: Parameters<typeof actual.Summary>[0]) => componentScope.renderSummary ? <actual.Summary {...props} /> : null };
});
const bootstrap: FrontendBootstrap = { preferenceSubject: 'tester', pageCapabilities: {
  spuStore: true, spuFocus: true, interceptConfigs: false, runtimeConfigs: false, interceptStats: false, interceptRequests: false,
}, pageId: 'spu-roi', rootPath: '', releaseId: 'TEST_release', navigation: [], roleCapabilities: { readwrite: true, admin: false } };
const shop = { id: 7, shop_id: '90071992547409931', account_name: 'TEST 店铺', region: 'VN' };
const product = { spu_pk: 101, spu_id: 'TEST_OLD', title: 'TEST 原商品', status: 'ACTIVATE', main_image_url: null };
const payload = (id = 'TEST_RESULT') => ({ items: [{ ...product, spu_id: id }], total: overviewTotal, totals: { net_profit: '12.0000', spend: '3.0000' }, meta: {} as Record<string, unknown> });
let calls: { url: string; init?: RequestInit }[];
let stored: { spuId: string; title: string }[];
let patchFailure: number | undefined;
let overviewError: { code: string } | undefined;
let overviewTotal: number;
let shopRows: typeof shop[];
let limitedFocusedShop: string | undefined;
function asReport(result: ReturnType<typeof payload>, params: URLSearchParams) {
  const kind = params.get('focus') === 'only' ? 'focused' : params.get('scope') ?? 'shop';
  Object.assign(result.meta, { profit_basis: 'model', window: {start: params.get('w_start'), end: params.get('w_end')},
    reportScope: { kind, version: 2, shopPk: params.get('shop_pk'), baseCount: result.total,
      idleCount: kind === 'focused' ? 0 : null, emptyFocus: false,
      focusedCount: kind === 'focused' ? result.total : stored.length } });
  result.items.forEach(item => Object.assign(item, {shopPk: params.get('shop_pk') ?? '8', isFocused: kind === 'focused', hasActivity: true}));
  return result;
}
function response(data: unknown, status = 200) { return new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } }); }

beforeEach(() => {
  componentScope.renderSummary = true;
  exportActions.build.mockReset().mockResolvedValue(new Blob(['TEST_XLSX'])); exportActions.download.mockReset();
  calls = []; stored = [{ spuId: 'TEST_OLD', title: 'TEST 原商品' }]; patchFailure = undefined; overviewError = undefined; overviewTotal = 1; shopRows = [shop]; limitedFocusedShop = undefined; localStorage.clear(); history.replaceState(null, '', '/v2/pages/spu-roi?shop_pk=7');
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    // The preview has its own lifecycle. Existing request assertions count authoritative reads.
    if (url.includes('stage=current')) return response({});
    calls.push({ url, init });
    if (url.includes('channel-accounts')) return response(shopRows);
    if (url.includes('channel-product-options')) return response([{ spu_id: 'TEST_NEW', title: 'TEST 新商品', status: 'ACTIVATE' }]);
    if (url.includes('/reporting/focused-spus/')) {
      const shopPk = new URL(url, location.origin).pathname.split('/').at(-1)!;
      if (init?.method === 'PATCH') {
        if (patchFailure) return response({ detail: 'TEST_failure' }, patchFailure);
        const body = JSON.parse(String(init.body)); stored = stored.filter((item) => !body.removeSpuIds.includes(item.spuId)); for (const id of body.addSpuIds) stored.push({ spuId: id, title: id });
        if (overviewTotal > 1) overviewTotal = stored.length;
        return response({ changes: [...body.addSpuIds,...body.removeSpuIds].map(spuId => ({spuId,active:body.addSpuIds.includes(spuId),updatedAt:'2026-12-15T08:00:00.123456Z'})), shopPk: Number(shopPk), total: stored.length, addedSpuIds: body.addSpuIds, removedSpuIds: body.removeSpuIds });
      }
      if (shopPk === limitedFocusedShop) return new Response('{"detail":"TEST_read_cooldown"}', { status: 429, headers: { 'Retry-After': '120', 'Content-Type': 'application/json' } });
      return response({ shopPk: Number(shopPk), items: stored, total: stored.length, matchedTotal: stored.length, limit: 500, offset: 0 });
    }
    if (url.includes('/analytics/spu-roi?')) {
      if (overviewError) return response(overviewError, 503);
      const result = payload();
      const params = new URL(url, location.origin).searchParams;
      if (params.get('profit_basis') === 'model') {
        result.meta.profit_basis = 'model';
        Object.assign(result.totals, { current_net_profit: '-5.00', net_revenue: '21.00', projected_net_profit: '12.00',
          projected_net_revenue: '36.00', projected_cogs_total: '19.00', forecast_ad_spend: '5.00' });
        if (params.get('scope') === 'focused') Object.assign(result.totals, {
          current_net_profit:'392.06', net_profit:'242.07', projected_net_profit:'242.07',
          refund_rate:'0.0526', returnRefundRate:'0.0263', returnRefundOrderCount:1,
        });
      }

      if (Number(params.get('offset')) >= result.total) result.items = [];
      return response(asReport(result, params));
    }
    return response({});
  }));
});
afterEach(() => { toastQueue.clear(); cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });
async function openDrawer(write = true) {
  componentScope.renderSummary = false;
  render(<><Page bootstrap={{ ...bootstrap, roleCapabilities:{readwrite:write,admin:false} }} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  fireEvent.click(screen.getByText('管理关注'));
  await screen.findByText('TEST 原商品');
}
it('adding one search result never implicitly removes subscriptions', async () => {
  await openDrawer();
  fireEvent.change(screen.getByLabelText('查找本店商品'), {target:{value:'新商品'}});
  fireEvent.click(await screen.findByRole('button',{name:'关注 TEST 新商品'}));
  await waitFor(() => expect(stored.map(x=>x.spuId)).toEqual(['TEST_OLD','TEST_NEW']));
  expect(JSON.parse(String(calls.find(c=>c.init?.method==='PATCH')?.init?.body))).toEqual({addSpuIds:['TEST_NEW'], removeSpuIds:[]});
});
it('shows every focused item and removes only the clicked item', async () => {
  stored.push({spuId:'TEST_2',title:'TEST 二'});
  await openDrawer();
  fireEvent.click(screen.getByRole('button',{name:'取消关注 TEST 原商品'}));
  await waitFor(() => expect(stored.map(x=>x.spuId)).toEqual(['TEST_2']));
  expect(await screen.findByText('TEST 二')).toBeVisible();
});
it('allows readonly browsing without editing', async () => {
  await openDrawer(false);
  expect(screen.queryByText('取消关注')).toBeNull();
  expect(screen.queryByText('校验并添加')).toBeNull();
  expect(screen.getByLabelText('查找本店商品')).toBeEnabled();
});
it('a failed mutation reads facts once and does not replay the write', async () => {
  patchFailure = 503;
  await openDrawer();
  fireEvent.click(screen.getByText('取消关注'));
  await screen.findByText(/保存结果待核对/);
  await screen.findByText('TEST 原商品');
  expect(calls.filter(c=>c.init?.method==='PATCH')).toHaveLength(1);
  expect(calls.filter(c=>c.url.includes('/focused-spus/') && c.init?.method === 'GET')).toHaveLength(2);
});

it('standard default uses the Vietnam today while explicit invalid drill dates reach validation unchanged', async () => {
  history.replaceState(null, '', '/v2/pages/spu-roi?shop_pk=7&w_start=bad-date&w_end=2026-09-30&spu_ids=90071992547409931');
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>); await screen.findByText('TEST_RESULT');
  const last = calls.filter((call) => call.url.includes('/analytics/spu-roi?')).at(-1)!;
  const params = new URL(last.url, location.origin).searchParams;
  expect(params.get('w_start')).toBe('bad-date'); expect(params.get('w_end')).toBe('2026-09-30'); expect(params.get('spu_ids')).toBe('90071992547409931');
});
it('inverted date edits retain both inputs without querying a widened range', async () => {
  history.replaceState(null, '', '/v2/pages/spu-roi?shop_pk=7&w_start=2026-09-01&w_end=2026-09-30');
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>); await screen.findByText('TEST_RESULT');
  fireEvent.change(screen.getByLabelText('销售/退款起始日期（空 = 不限）'), { target: { value: '2026-10-01' } });
  expect(screen.getByLabelText('销售/退款起始日期（空 = 不限）')).toHaveValue('2026-10-01');
  expect(screen.getByLabelText('销售/退款截止日期（空 = 不限）')).toHaveValue('2026-09-30');
  expect(await screen.findByText('起始日期不能晚于截止日期')).toBeVisible();
});
it('explains only the typed missing-FX error and leaves no old successful result visible', async () => {
  overviewError = { code: 'FX_RATE_UNAVAILABLE' };
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  // 失败提示统一走 toast，重试入口在 toast 的 action 上。
  expect(await screen.findByText('经营数据加载失败')).toBeVisible();
  expect(screen.getByText('汇率数据缺失，无法计算结果')).toBeVisible();
  const before = calls.filter((call) => call.url.includes('/analytics/spu-roi?')).length;
  fireEvent.click(screen.getByRole('button', { name: '重试' }));
  await waitFor(() => expect(calls.filter((call) => call.url.includes('/analytics/spu-roi?')).length).toBeGreaterThan(before));
  expect(screen.queryByText('TEST_RESULT')).not.toBeInTheDocument();
});
it('a server write denial remains a denial after reading the focused facts', async () => {
  patchFailure = 403;
  await openDrawer();
  fireEvent.click(screen.getByText('取消关注'));
  await screen.findByText(/服务端拒绝修改/);
  expect(await screen.findByRole('button',{name:'取消关注 TEST 原商品'})).toBeDisabled();
});

it('clear cancels a standard bulk lookup and ignores its late response', async () => {
  componentScope.renderSummary = false;
  const fetcher = vi.mocked(fetch); const original = fetcher.getMockImplementation()!; let finish!: (response: Response) => void;
  fetcher.mockImplementation((input, init) => String(input).includes('channel-product-options') ? new Promise<Response>((resolve) => { finish = resolve; }) : original(input, init));
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>); await screen.findByText('TEST_RESULT');
  const input = screen.getByRole('textbox', { name: '按 SPU ID / 标题搜索' });
  fireEvent.change(input, { target: { value: 'TEST_NEW' } });
  fireEvent.keyDown(input, { key: 'Enter' });
  await waitFor(() => expect(finish).toBeTypeOf('function'));
  expect(screen.getByRole('button', { name: '清空' })).toBeEnabled(); fireEvent.click(screen.getByRole('button', { name: '清空' }));
  await act(async () => { finish(response([{ spu_id: 'TEST_NEW', title: 'TEST 新商品', status: 'ACTIVATE' }])); });
  expect(screen.queryByRole('button', { name: '移除 SPU TEST_NEW' })).not.toBeInTheDocument();
  expect(input).toHaveValue('');
});
it('removing a focused item on the last page resets offset before refreshing the smaller scope', async () => {
  // Keep real TagGroup/101 tags and pagination; repeated metric-card rendering
  // belongs to Summary.test.tsx and is unrelated to this offset transition.
  componentScope.renderSummary = false;
  overviewTotal = 101; stored = Array.from({ length: 101 }, (_, index) => ({ spuId: `TEST_PAGE_${index}`, title: `TEST 商品 ${index}` }));
  // All fetches in this case resolve immediately. Flush their collection work
  // before starting user assertions rather than racing a 101-tag initial mount.
  await act(async () => { render(<><Page bootstrap={{ ...bootstrap, pageId: 'focused-spus' }} /><Toast.Provider /></>); });
  // Locate the labelled owner before querying controls among 101 rendered tags.
  const pagination = () => within(screen.getByLabelText('SPU 管理 分页'));
  await screen.findByText('TEST_RESULT');
  await act(async () => { fireEvent.click(pagination().getByRole('button', { name: '下一页' })); });
  await pagination().findByText("第 2 页 · 共 2 页");
  fireEvent.click(screen.getByText('管理关注'));
  fireEvent.click(await screen.findByRole('button', {name:'取消关注 TEST 商品 0'}));
  await waitFor(() => expect(stored).toHaveLength(100));
  fireEvent.click(screen.getByLabelText('关闭管理关注'));

  await pagination().findByText('第 1 页 · 共 1 页');
  await screen.findByText('TEST_RESULT');
  const last = calls.filter((call) => call.url.includes('/analytics/spu-roi?')).at(-1)!;
  expect(new URL(last.url, location.origin).searchParams.get('offset')).toBe('0');
  expect(stored).toHaveLength(100);
}, 15_000);
it('keeps a failed mixed bulk save separate from unmatched IDs', async () => {
  patchFailure = 503;
  await openDrawer();
  fireEvent.change(screen.getByLabelText('批量添加 SPU ID'), {target:{value:'TEST_NEW TEST_MISSING'}});
  fireEvent.click(screen.getByText('校验并添加'));
  expect(await screen.findByText(/保存结果待核对/)).toBeVisible();
  expect(screen.getByLabelText('批量添加 SPU ID')).toHaveValue('TEST_NEW TEST_MISSING');
  expect(calls.filter(c => c.init?.method === 'PATCH')).toHaveLength(1);
});
it('retains the selection Retry-After fence across shop changes', async () => {
  limitedFocusedShop = '7'; shopRows = [shop, {...shop,id:8,shop_id:'TEST_SHOP_EIGHT',account_name:'TEST 店铺八'}];
  componentScope.renderSummary = false;
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  fireEvent.click(screen.getByText('管理关注'));
  await screen.findByText(/重新读取关注事实/);
  fireEvent.click(screen.getByLabelText('关闭管理关注'));
  const user = userEvent.setup({ delay: null });
  await user.click(screen.getByRole('button', {name:/TEST 店铺.*当前店铺/}));
  await user.click(await screen.findByRole('option', {name:/TEST 店铺八/}));
  fireEvent.click(screen.getByText('管理关注'));
  expect(await screen.findByRole('button', {name:'重新读取关注事实'})).toBeDisabled();
  expect(calls.some(c => c.url.includes('/focused-spus/8'))).toBe(false);
});

it.each(['spu-roi', 'focused-spus'])('shows alias in the %s shop picker', async (pageId) => {
  componentScope.renderSummary = false;
  shopRows = [{ ...shop, shop_alias: 'TEST_alias' } as typeof shop];
  await act(async () => { render(<><Page bootstrap={{ ...bootstrap, pageId }} /><Toast.Provider /></>); });
  const picker = screen.getByRole('button', { name: /TEST_alias.*当前店铺/ });
  expect(picker).toBeVisible();
  await act(async () => { fireEvent.click(picker); });
  expect(screen.getByRole('option', { name: `TEST_alias · ${shop.shop_id}` })).toBeVisible();
}, 10_000);

it.each(['', '&spu_ids=TEST_OLD'])('查询 reloads unchanged filters and displays fresh results for scope %s', async (scope) => {
  componentScope.renderSummary = false;
  history.replaceState(null, '', `/v2/pages/spu-roi?shop_pk=7&w_start=&w_end=${scope}`);
  const fetcher = vi.mocked(fetch); const original = fetcher.getMockImplementation()!;
  let refreshed = false;
  fetcher.mockImplementation((input, init) => {
    if (String(input).includes('/analytics/spu-roi?') && !String(input).includes('stage=current') && refreshed) {
      calls.push({ url: String(input), init });
      return Promise.resolve(response(asReport(payload('TEST_REFRESHED'), new URL(String(input), location.origin).searchParams)));
    }
    return original(input, init);
  });
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  const reads = () => calls.filter((call) => call.url.includes('/analytics/spu-roi?'));
  expect(reads()).toHaveLength(1);
  const initialUrl = reads()[0].url;
  refreshed = true;
  await userEvent.setup({ delay: null }).click(screen.getByRole('button', { name: '查询' }));
  await screen.findByText('TEST_REFRESHED');
  expect(screen.queryByText('TEST_RESULT')).not.toBeInTheDocument();
  expect(reads()).toHaveLength(2);
  const before = new URL(initialUrl, location.origin);
  const after = new URL(reads()[1].url, location.origin);
  expect(before.searchParams.get('batch')).not.toBe(after.searchParams.get('batch'));
  before.searchParams.delete('batch'); after.searchParams.delete('batch');
  expect(after.href).toBe(before.href);
});

it('switches between one shop and all shops without leaking precise IDs or per-shop requests', async () => {
  componentScope.renderSummary = false;
  history.replaceState(null, '', '/v2/pages/spu-roi?shop_pk=7&spu_ids=TEST_OLD&w_start=2026-09-01&w_end=2026-09-30');
  const user = userEvent.setup({ delay: null });
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  await user.click(screen.getByRole('button', { name: /TEST 店铺.*当前店铺/ }));
  await user.click(await screen.findByRole('option', { name: '全部店铺' }));
  const reads = () => calls.filter((call) => call.url.includes('/analytics/spu-roi?'));
  await waitFor(() => expect(new URL(reads().at(-1)!.url, location.origin).searchParams.get('scope')).toBe('all'));
  const params = new URL(reads().at(-1)!.url, location.origin).searchParams;
  expect(params.has('shop_pk')).toBe(false); expect(params.has('spu_ids')).toBe(false);
  expect(params.get('profit_basis')).toBe('model');
  expect(params.get('w_end')).toBe('2026-09-30');
  expect(params.get('w_start')).toBe('2026-09-01');
  expect(screen.queryByRole('dialog', { name: '请选择店铺' })).not.toBeInTheDocument();
  expect(screen.getByRole('textbox', { name: '按 SPU ID / 标题搜索' })).toBeEnabled();
  const count = reads().length;
  await user.click(screen.getByRole('button', { name: '查询' }));
  await waitFor(() => expect(reads()).toHaveLength(count + 1));
  await user.click(screen.getByRole('button', { name: /全部店铺.*当前店铺/ }));
  await user.click(await screen.findByRole('option', { name: /TEST 店铺/ }));
  await waitFor(() => expect(new URL(reads().at(-1)!.url, location.origin).searchParams.get('shop_pk')).toBe('7'));
  expect(new URL(reads().at(-1)!.url, location.origin).searchParams.has('scope')).toBe(false);
  expect(screen.getByRole('textbox', { name: '按 SPU ID / 标题搜索' })).toBeEnabled();
  expect(calls.some((call) => call.url.includes('shop_pk=all'))).toBe(false);
});

it.each(['scope=all', 'scope=focused'])('preserves an uncommitted keyword draft when a date preset queries in %s', async (scope) => {
  componentScope.renderSummary = false;
  history.replaceState(null, '', `/v2/pages/spu-roi?shop_pk=7&${scope}`);
  const user = userEvent.setup({ delay: null });
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  const reads = () => calls.filter(call => call.url.includes('/analytics/spu-roi?'));
  fireEvent.change(screen.getByRole('textbox', { name: '按 SPU ID / 标题搜索' }), { target: { value: 'TEST_DRAFT' } });
  const count = reads().length;
  await user.click(screen.getByRole('button', { name: '昨天' }));
  await waitFor(() => expect(reads()).toHaveLength(count + 1));
  expect(screen.getByRole('textbox', { name: '按 SPU ID / 标题搜索' })).toHaveValue('TEST_DRAFT');
  expect(new URL(reads().at(-1)!.url, location.origin).searchParams.get('q')).toBeNull();
  await user.click(screen.getByRole('button', { name: '查询' }));
  await waitFor(() => expect(new URL(reads().at(-1)!.url, location.origin).searchParams.get('q')).toBe('TEST_DRAFT'));
  expect(screen.getByRole('textbox', { name: '按 SPU ID / 标题搜索' })).toHaveValue('TEST_DRAFT');
  await user.click(screen.getByRole('button', { name: '清空' }));
  await waitFor(() => expect(screen.getByRole('textbox', { name: '按 SPU ID / 标题搜索' })).toHaveValue(''));
});

it('keeps focus and dates when switching between one shop and all shops', async () => {
  componentScope.renderSummary = false;
  history.replaceState(null, '', '/v2/pages/spu-roi?shop_pk=7&scope=focused&w_start=2026-09-01&w_end=2026-09-30');
  const user = userEvent.setup({ delay: null });
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  const last = () => new URL(calls.filter(c => c.url.includes('/analytics/spu-roi?')).at(-1)!.url, location.origin).searchParams;
  await user.click(screen.getByRole('button', { name: /TEST 店铺.*当前店铺/ }));
  await user.click(await screen.findByRole('option', { name: '全部店铺' }));
  expect(await screen.findByRole('button', { name: /重点关注（1）/ })).toHaveAttribute('aria-pressed', 'true');
  expect(Object.fromEntries(last())).toMatchObject({ scope: 'all', focus: 'only', w_start: '2026-09-01', w_end: '2026-09-30' });
  expect(last().has('shop_pk') || last().has('stage')).toBe(false);
  expect(location.search).toContain('focus=only');
  await user.click(screen.getByRole('button', { name: '整体经营' }));
  await screen.findByText('TEST_RESULT');
  expect(last().get('focus')).toBe('include');
  expect(location.search).toContain('scope=all');
  expect(location.search).not.toContain('focus=');
  await user.click(screen.getByRole('button', { name: /重点关注/ }));
  await user.click(screen.getByRole('button', { name: /全部店铺.*当前店铺/ }));
  await user.click(await screen.findByRole('option', { name: /TEST 店铺/ }));
  expect(Object.fromEntries(last())).toMatchObject({ shop_pk: '7', scope: 'focused' });
  expect(last().has('focus')).toBe(false);
  expect(calls.some(c => c.url.includes('/focused-spus/'))).toBe(false);
});

it('manages a specific shop and undoes changes without leaving all shops', async () => {
  componentScope.renderSummary = false;
  shopRows = [shop, {...shop, id: 8, shop_id: 'TEST_EIGHT', account_name: 'TEST 店铺八'}];
  history.replaceState(null, '', '/v2/pages/spu-roi?scope=all&focus=only');
  const user = userEvent.setup({ delay: null });
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  await user.click(screen.getByRole('button', {name: '管理关注'}));
  await user.click(await screen.findByRole('button', {name: /管理店铺/}));
  await user.click(await screen.findByRole('option', {name: /TEST 店铺八/}));
  await user.click(await screen.findByRole('button', {name: '取消关注 TEST 原商品'}));
  await user.click(await screen.findByRole('button', {name: '撤销'}));
  expect(calls.filter(c => c.init?.method === 'PATCH').map(c => c.url)).toEqual([
    '/v2/reporting/focused-spus/8', '/v2/reporting/focused-spus/8',
  ]);
  expect(location.search).toBe('?scope=all&focus=only');
  expect(calls.some(c => c.url.includes('/focused-spus/all') || c.url.includes('shop_pk=all'))).toBe(false);
});

it('keeps a denied shop isolated from the other shop in the all-shops drawer', async () => {
  componentScope.renderSummary = false;
  shopRows = [shop, {...shop, id: 8, shop_id: 'TEST_EIGHT', account_name: 'TEST 店铺八'}];
  history.replaceState(null, '', '/v2/pages/spu-roi?scope=all');
  const user = userEvent.setup({ delay: null });
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  await user.click(screen.getByRole('button', {name: '管理关注'}));
  const select = async (name: RegExp) => {
    await user.click(await screen.findByRole('button', {name: /管理店铺/}));
    await user.click(await screen.findByRole('option', {name}));
    return screen.findByRole('button', {name: '取消关注 TEST 原商品'});
  };
  patchFailure = 403;
  await user.click(await select(/TEST 店铺八/));
  await screen.findByText(/服务端拒绝修改/);
  expect(await select(/90071992547409931/)).toBeEnabled();
  expect(await select(/TEST 店铺八/)).toBeDisabled();
});

it('renders the server-provided end of model history for all shops', async () => {
  history.replaceState(null, '', '/v2/pages/spu-roi?scope=all&w_start=&w_end=');
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  const read = calls.find(call => call.url.includes('/analytics/spu-roi?'))!;
  expect(new URL(read.url, location.origin).searchParams.get('through_yesterday')).toBeNull();
  expect(screen.getByText('全部历史 · CNY')).toBeVisible();
  expect(document.getElementById('sum-net-profit')).toHaveTextContent('-5.00');
  // 2026-12-14 恢复 V15 预计净利润展示（统计投影仍下线，仅 modelProfit 渲染）：
  expect(document.getElementById('sum-projected-net-profit')).toHaveTextContent('12.00');
});

it('defaults all shops to Vietnam today and preserves full history across reload and shop switches', async () => {
  componentScope.renderSummary = false;
  history.replaceState(null, '', '/v2/pages/spu-roi');
  const user = userEvent.setup({ delay: null });
  const view = render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  const chooser = await screen.findByRole('dialog', { name: '请选择店铺' });
  await user.click(within(chooser).getByRole('button', { name: '全部店铺' }));
  await screen.findByText('TEST_RESULT');
  expect(location.search).toContain('scope=all');
  const reads = calls.filter(call => call.url.includes('/analytics/spu-roi?'));
  expect(reads).toHaveLength(1);
  const params = new URL(reads[0].url, location.origin).searchParams;
  const today = reportingDate(new Date());
  expect(params.get('w_start')).toBe(today);
  expect(params.get('w_end')).toBe(today);
  expect(params.get('profit_basis')).toBe('model');
  expect(screen.getByLabelText('销售/退款起始日期（空 = 不限）')).toHaveValue(today);
  expect(screen.getByLabelText('销售/退款截止日期（空 = 不限）')).toHaveValue(today);
  const beforeAllHistory = calls.filter(call => call.url.includes('/analytics/spu-roi?')).length;
  await user.click(screen.getByRole('button', { name: '全部历史' }));
  await waitFor(() => {
    const readsNow = calls.filter(call => call.url.includes('/analytics/spu-roi?'));
    expect(readsNow).toHaveLength(beforeAllHistory + 1);
    expect(new URL(readsNow.at(-1)!.url, location.origin).searchParams.has('w_start')).toBe(false);
  });
  expect(screen.getByLabelText('销售/退款起始日期（空 = 不限）')).toHaveValue('');
  expect(screen.getByLabelText('销售/退款截止日期（空 = 不限）')).toHaveValue('');
  view.unmount(); calls = [];
  history.replaceState(null, '', '/v2/pages/spu-roi');
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  expect(screen.queryByRole('dialog', { name: '请选择店铺' })).not.toBeInTheDocument();
  expect(calls.filter((call) => call.url.includes('/analytics/spu-roi?')).every((call) => new URL(call.url, location.origin).searchParams.get('scope') === 'all')).toBe(true);
  expect(screen.getByLabelText('销售/退款截止日期（空 = 不限）')).toHaveValue('');
  const latest = () => new URL(calls.filter(call => call.url.includes('/analytics/spu-roi?')).at(-1)!.url, location.origin).searchParams;
  expect(latest().get('through_yesterday')).toBeNull();
  expect(latest().has('w_start')).toBe(false);
  expect(latest().has('w_end')).toBe(false);
  await user.click(screen.getByRole('button', { name: /全部店铺.*当前店铺/ }));
  await user.click(await screen.findByRole('option', { name: /TEST 店铺/ }));
  await waitFor(() => expect(latest().get('shop_pk')).toBe('7'));
  expect(latest().get('through_yesterday')).toBeNull();
  expect(latest().has('w_start')).toBe(false);
  expect(latest().has('w_end')).toBe(false);
  await user.click(screen.getByRole('button', { name: /TEST 店铺.*当前店铺/ }));
  await user.click(await screen.findByRole('option', { name: '全部店铺' }));
  await waitFor(() => expect(latest().get('scope')).toBe('all'));
  expect(latest().get('through_yesterday')).toBeNull();
  expect(latest().has('w_start')).toBe(false);
  expect(latest().has('w_end')).toBe(false);
});

it('flags unapplied standard SPU selections until 查询 applies them', async () => {
  componentScope.renderSummary = false;
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  expect(screen.queryByText('有未应用的 SPU 选择，点击查询生效')).toBeNull();
  const input = screen.getByRole('textbox', { name: '按 SPU ID / 标题搜索' });
  fireEvent.change(input, { target: { value: 'TEST_NEW' } });
  fireEvent.click(await screen.findByRole('checkbox', { name: /TEST_NEW/ }));
  expect(await screen.findByText('有未应用的 SPU 选择，点击查询生效')).toBeVisible();
  expect(document.getElementById('btn-spu-apply')).toHaveClass('erp-spu-apply-pending');
  fireEvent.click(screen.getByRole('button', { name: '查询' }));
  await waitFor(() => expect(screen.queryByText('有未应用的 SPU 选择，点击查询生效')).toBeNull());
  await waitFor(() => expect(calls.filter((call) => call.url.includes('/analytics/spu-roi?'))).toHaveLength(2));
  const latest = calls.filter((call) => call.url.includes('/analytics/spu-roi?')).at(-1)!;
  expect(new URL(latest.url, location.origin).searchParams.get('spu_ids')).toBe('TEST_NEW');
});
