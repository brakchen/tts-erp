import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import Page from './index';
import Selection from './Selection';
import type { FrontendBootstrap } from '../../shared/contracts';
import { datePresets, reportingDate } from './query';

vi.mock('./ProfitabilityTable', () => ({ sortLabel: (value: string) => value, ProfitabilityTable: ({ rows, selected, onSelect }: { rows: { spu_id: string }[]; selected: readonly string[]; onSelect: (id: string, selected: boolean) => void }) => <section aria-label="TEST 盈利行">{rows.map((row) => <span key={row.spu_id}>{row.spu_id}<input type="checkbox" aria-label={`导出选择 ${row.spu_id}`} checked={selected.includes(row.spu_id)} onChange={(event) => onSelect(row.spu_id, event.target.checked)} /></span>)}</section> }));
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
  result.items.forEach(item => { Object.assign(item, {shopPk: params.get('shop_pk') ?? '8', isFocused: kind === 'focused', hasActivity: true}); });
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

it('shows one persistent danger toast for sources stale over 48 hours', async () => {
  componentScope.renderSummary = false;
  const fetcher = vi.mocked(fetch); const original = fetcher.getMockImplementation()!;
  const sources = [
    { key: 'orders', label: '订单', synced_at: '2026-11-27T00:00:00Z', severity: 'crit', detail: '最近一次成功同步', job_name: 'TEST_orders', scope: 'shop', stale_48h: true },
    { key: 'logistics', label: '物流', synced_at: '2026-11-28T00:00:00Z', severity: 'crit', detail: '最近一次成功同步', job_name: 'TEST_logistics', scope: 'shop', stale_48h: true },
    { key: 'ads', label: '广告', synced_at: '2026-11-30T00:00:00Z', severity: 'ok', detail: '最近一次成功同步', job_name: null, scope: 'shop', stale_48h: false },
  ];
  fetcher.mockImplementation((input, init) => String(input).includes('/v2/sync/freshness')
    ? Promise.resolve(response({ sources }))
    : original(input, init));
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  expect(await screen.findByText('数据同步严重滞后')).toBeVisible();
  expect(screen.getAllByText('数据同步严重滞后')).toHaveLength(1);
  expect(screen.getByText('订单、物流 已超过 48 小时未同步，页面数据可能不是最新。请立即检查同步任务。')).toBeVisible();
});

it('shows a loading toast while the overview computes and closes it once data arrives', async () => {
  componentScope.renderSummary = false;
  const fetcher = vi.mocked(fetch); const original = fetcher.getMockImplementation()!; let finish!: () => void;
  fetcher.mockImplementation((input, init) => {
    if (String(input).includes('stage=forecast')) {
      calls.push({ url: String(input), init });
      return new Promise<Response>((resolve) => { finish = () => { void original(input, init).then(resolve); }; });
    }
    return original(input, init);
  });
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await waitFor(() => expect(finish).toBeDefined());
  expect(screen.queryByLabelText('经营数据加载中')).toBeNull();
  expect(screen.queryByText(/正在重新计算经营数据/)).toBeNull();
  await waitFor(() => expect(screen.getByText('正在加载经营数据')).toBeVisible());
  expect(screen.getByText('正在汇总商品经营数据，请稍候…')).toBeVisible();
  await act(async () => { finish(); });
  await screen.findByText('TEST_RESULT');
  await waitFor(() => expect(screen.queryByText('正在加载经营数据')).toBeNull());
});

it.each(['spu-roi', 'focused-spus'])('shows calculation notes on the %s page', async (pageId) => {
  await act(async () => { render(<><Page bootstrap={{ ...bootstrap, pageId }} /><Toast.Provider /></>); });
  await screen.findByText('TEST_RESULT');
  expect(screen.getByText('计算依据与数据说明')).toBeVisible();
});

it.each(['spu-roi', 'focused-spus'])('shows commission without fee details on the %s page', async (pageId) => {
  const fetcher = vi.mocked(fetch); const original = fetcher.getMockImplementation()!;
  fetcher.mockImplementation((input, init) => {
    if (String(input).includes('/analytics/spu-roi?')) {
      const result = payload(); result.meta = { fee: { source: 'shop_estimate', rate: '0.06', per_shop: [{ shop_name: 'TEST 店铺', source: 'shop_estimate', estimate: { kept_order_count: 10, kept_share: '0.82', calculated_on: '2026-11-09' } }] } }; return Promise.resolve(response(asReport(result, new URL(String(input), location.origin).searchParams)));
    }
    return original(input, init);
  });
  await act(async () => { render(<><Page bootstrap={{ ...bootstrap, pageId }} /><Toast.Provider /></>); });
  await screen.findByText('TEST_RESULT');
  expect(document.getElementById('fee-card')).not.toBeNull();
  expect(screen.getByLabelText('本次佣金率')).toBeVisible();
  expect(screen.queryByRole('button', { name: '费率依据' })).not.toBeInTheDocument();
});

it.each(['spu-roi', 'focused-spus'])('%s 切换店铺清空导出勾选，避免混入其他店铺产品', async (pageId) => {
  componentScope.renderSummary = false;
  shopRows = [shop, { ...shop, id: 8, shop_id: 'TEST_SHOP_EIGHT', account_name: 'TEST 店铺八' }];
  const user = userEvent.setup({ delay: null });
  render(<><Page bootstrap={{ ...bootstrap, pageId }} /><Toast.Provider /></>);
  await user.click(await screen.findByRole('checkbox', { name: '导出选择 TEST_RESULT' }));
  expect(screen.getByRole('button', { name: '导出已选的 1 个产品 ID' })).toBeEnabled();
  await user.click(screen.getByRole('button', { name: (name) => name.includes('当前店铺') }));
  await user.click(screen.getByRole('option', { name: 'TEST 店铺八 · TEST_SHOP_EIGHT' }));
  await waitFor(() => expect(screen.getByRole('button', { name: '导出产品 ID（请先勾选商品）' })).toBeDisabled());
  expect(screen.queryByRole('button', { name: '清空已选' })).not.toBeInTheDocument();
});

it('跨页累积导出勾选、取消和清空，并将所选原文交给文件生成器', async () => {
  componentScope.renderSummary = false; overviewTotal = 101;
  const fetcher = vi.mocked(fetch); const original = fetcher.getMockImplementation()!;
  fetcher.mockImplementation(async (input, init) => {
    if (String(input).includes('/analytics/spu-roi?')) {
      const offset = new URL(String(input), location.origin).searchParams.get('offset') ?? '0';
      return response(asReport(payload(`TEST_PAGE_${offset}`), new URL(String(input), location.origin).searchParams));
    }
    return original(input, init);
  });
  const user = userEvent.setup({ delay: null }); render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(await screen.findByRole('checkbox', { name: '导出选择 TEST_PAGE_0' }));
  await user.click(screen.getByRole('button', { name: '下一页' }));
  await user.click(await screen.findByRole('checkbox', { name: '导出选择 TEST_PAGE_100' }));
  await user.click(screen.getByRole('button', { name: '导出已选的 2 个产品 ID' }));
  await waitFor(() => expect(exportActions.build).toHaveBeenCalledWith(['TEST_PAGE_0', 'TEST_PAGE_100']));
  expect(exportActions.download).toHaveBeenCalledTimes(1);
  await user.click(screen.getByRole('button', { name: '上一页' }));
  const first = await screen.findByRole('checkbox', { name: '导出选择 TEST_PAGE_0' });
  expect(first).toBeChecked(); await user.click(first);
  expect(screen.getByRole('button', { name: '导出已选的 1 个产品 ID' })).toBeEnabled();
  await user.click(screen.getByRole('button', { name: '清空已选' }));
  expect(screen.getByRole('button', { name: '导出产品 ID（请先勾选商品）' })).toBeDisabled();
});

it('导出失败保留选择供重试，处理中禁用导出', async () => {
  componentScope.renderSummary = false;
  let reject!: (error: Error) => void;
  exportActions.build.mockImplementationOnce(() => new Promise((_resolve, fail) => { reject = fail; }));
  const user = userEvent.setup({ delay: null }); render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(await screen.findByRole('checkbox', { name: '导出选择 TEST_RESULT' }));
  const button = screen.getByRole('button', { name: '导出已选的 1 个产品 ID' });
  await user.click(button); expect(button).toBeDisabled();
  await act(async () => reject(new Error('TEST_EXPORT_FAILURE')));
  expect(await screen.findByText('导出失败')).toBeVisible();
  expect(button).toBeEnabled(); expect(exportActions.download).not.toHaveBeenCalled();
  await user.click(button);
  await waitFor(() => expect(exportActions.download).toHaveBeenCalledTimes(1));
});

it('商品明细提供批量导出产品 ID 入口，未勾选时禁用且无清空入口', async () => {
  await act(async () => { render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>); });
  await screen.findByText('TEST_RESULT');
  expect(screen.getByRole('button', { name: '导出产品 ID（请先勾选商品）' })).toBeDisabled();
  expect(screen.queryByRole('button', { name: '清空已选' })).toBeNull();
});

it('queries a shop with an unknown region using the fixed Vietnam calendar', async () => {
  shopRows = [{ ...shop, region: 'US' }];
  await act(async () => { render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>); });
  await screen.findByText('TEST_RESULT');
  const user = userEvent.setup({ delay: null });
  await user.hover(document.body);
  await user.hover(screen.getByRole('button', { name: /查看统计日期口径/ }));
  expect(await screen.findByRole('tooltip')).toHaveTextContent('越南时间（UTC+7）');
  expect(screen.getByRole('tooltip')).toHaveTextContent('起止日期均为空时，统计全部历史（含今天）');
  expect(calls.some((call) => call.url.includes('/analytics/spu-roi?'))).toBe(true);
  expect(screen.queryByText('当前店铺地区无法确定报表时区')).toBeNull();
});

it('waits for the final report before showing an empty result', async () => {
  const fetcher = vi.mocked(fetch);
  const original = fetcher.getMockImplementation()!;
  let finish!: () => void;
  fetcher.mockImplementation((input, init) => {
    const params = new URL(String(input), location.origin).searchParams;
    const stage = params.get('stage');
    if (!stage) return original(input, init);
    const result = { ...payload(), items: [], total: 0, meta: { forecast_pending: stage === 'current', batch: params.get('batch') } };
    const report = response(asReport(result, params));
    if (stage === 'current') return Promise.resolve(report);
    return new Promise<Response>(resolve => { finish = () => resolve(report); });
  });
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText(/正在计算预计利润/);
  expect(screen.queryByText(/没有符合筛选条件的商品/)).toBeNull();
  await act(async () => finish());
  expect(await screen.findByText(/没有符合筛选条件的商品/)).toBeVisible();
  expect(screen.getByRole('button', { name: '清空筛选' })).toBeEnabled();
});

it('renders the current report while the same batch is waiting for model profit', async () => {
  const fetcher = vi.mocked(fetch);
  const original = fetcher.getMockImplementation()!;
  let complete!: () => void;
  const batches = new Map<string, string>();
  fetcher.mockImplementation((input, init) => {
    const params = new URL(String(input), location.origin).searchParams;
    const stage = params.get('stage');
    if (stage) batches.set(stage, params.get('batch')!);
    if (stage === 'current') {
      const result = payload('TEST_PREVIEW');
      result.meta = { profit_basis: 'model', forecast_pending: true, batch: params.get('batch') };
      return Promise.resolve(response(asReport(result, params)));
    }
    if (stage === 'forecast') return new Promise<Response>(resolve => {
      complete = () => { void original(input, init).then(resolve); };
    });
    return original(input, init);
  });
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText('TEST_PREVIEW');
  const notice = await screen.findByText(/正在计算预计利润/);
  expect(notice.closest('[data-slot="toast"]')).toContainElement(screen.getByText('正在加载经营数据'));
  expect(batches.get('current')).toBeTruthy();
  expect(batches.get('current')).toBe(batches.get('forecast'));
  await act(async () => { complete(); });
  await screen.findByText('TEST_RESULT');
  expect(screen.queryByText('TEST_PREVIEW')).toBeNull();
  await waitFor(() => expect(screen.queryByText(/正在计算预计利润/)).toBeNull());
});

it('discards late shop and focused results even after switching back to the same URL', async () => {
  componentScope.renderSummary = false;
  const pending: ((id: string) => void)[] = [];
  const original = vi.mocked(fetch).getMockImplementation()!;
  vi.mocked(fetch).mockImplementation((input, init) => {
    if (!String(input).includes('/analytics/spu-roi?')) return original(input, init);
    const params = new URL(String(input), location.origin).searchParams;
    if (params.get('stage') === 'current') return original(input, init);
    return new Promise(resolve => pending.push(id => resolve(response(asReport(payload(id), params)))));
  });
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await waitFor(() => expect(pending).toHaveLength(1));
  fireEvent.click(screen.getByRole('button', {name: /重点关注/}));
  await waitFor(() => expect(pending).toHaveLength(2));
  fireEvent.click(screen.getByRole('button', {name:'全店经营'}));
  await waitFor(() => expect(pending).toHaveLength(3));
  await act(async () => { pending[2]('TEST_NEW'); pending[1]('TEST_FOCUS'); pending[0]('TEST_STALE'); });
  expect(await screen.findByText('TEST_NEW')).toBeVisible();
  expect(screen.queryByText('TEST_STALE')).toBeNull();
  expect(screen.queryByText('TEST_FOCUS')).toBeNull();
});

it('remembers a personal view without exposing it to another account', async () => {
  componentScope.renderSummary = false;
  const first = render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  fireEvent.click(screen.getByRole('button', {name: /重点关注/}));
  await screen.findByText('TEST_RESULT');
  first.unmount();
  history.replaceState(null, '', '/v2/pages/spu-roi?shop_pk=7');
  const second = render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  expect(screen.getByRole('button', {name: /重点关注/})).toHaveAttribute('aria-pressed', 'true');
  second.rerender(<><Page bootstrap={{...bootstrap, preferenceSubject: 'other'}} /><Toast.Provider /></>);
  expect(screen.getByRole('button', {name: '全店经营'})).toHaveAttribute('aria-pressed', 'true');
});

it('manages shared focus separately and undoes the exact committed version', async () => {
  const user = userEvent.setup({ delay: null });
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  await user.click(screen.getByRole('button', {name:'管理关注'}));
  await user.click(await screen.findByRole('button', {name:'取消关注 TEST 原商品'}));
  await user.click(await screen.findByRole('button', {name:'撤销'}));
  const writes = calls.filter(c => c.init?.method === 'PATCH');
  expect(writes).toHaveLength(2);
  expect(JSON.parse(String(writes[1].init?.body))).toEqual({addSpuIds:['TEST_OLD'], removeSpuIds:[], undoIfUpdatedAt:'2026-12-15T08:00:00.123456Z'});
});

it('chunks exact ids in groups of 25 and preserves unknown, duplicate and leading zero ids', async () => {
  await openDrawer();
  const ids = ['0001', '91007123456789012345', ...Array.from({length:24},(_,i)=>String(i+2))];
  fireEvent.change(screen.getByLabelText('批量添加 SPU ID'),{target:{value:ids.join('，')+' 0001'}});
  fireEvent.click(screen.getByText('校验并添加'));
  await screen.findByText(/未匹配 26 个/);
  expect(screen.getByLabelText('批量添加 SPU ID')).toHaveValue(ids.join(', '));
  const requests = calls.filter(c => c.url.includes('channel-product-options')).map(c => new URL(c.url,location.origin).searchParams.get('spu_ids'));
  expect(requests).toEqual([ids.slice(0,25).join(','),ids[25]]);
  expect(calls.some(c=>c.init?.method==='PATCH')).toBe(false);
});

it('keeps submitted title words in the URL and clears a removed numeric ID', async () => {
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  const input = screen.getByRole('textbox', { name: '按 SPU ID / 标题搜索' });
  fireEvent.change(input, { target: { value: 'Travel Backpack' } });
  fireEvent.keyDown(input, { key: 'Enter' });
  await waitFor(() => expect(new URL(location.href).searchParams.get('q')).toBe('Travel Backpack'));
  fireEvent.change(input, { target: { value: '12345' } });
  fireEvent.click(screen.getByRole('button', { name: '查询' }));
  expect(input).toHaveValue('');
  fireEvent.click(await screen.findByRole('button', { name: '移除 SPU 12345' }));
  fireEvent.click(screen.getByRole('button', { name: '查询' }));
  expect(new URL(location.href).searchParams.has('spu_ids')).toBe(false);
  expect(new URL(location.href).searchParams.has('q')).toBe(false);
});
