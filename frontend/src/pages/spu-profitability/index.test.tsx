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
it.each(['', '&w_start=2026-09-01&w_end=2026-09-30'])('loads the standard overview once with date query %s', async (dates) => {
  componentScope.renderSummary = false;
  history.replaceState(null, '', `/v2/pages/spu-roi?shop_pk=7${dates}`);
  await act(async () => { render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>); });
  await screen.findByText('TEST_RESULT');
  const reads = calls.filter((call) => call.url.includes('/analytics/spu-roi?'));
  expect(reads).toHaveLength(1);
  expect(reads[0].init?.signal?.aborted).toBe(false);
  const params = new URL(reads[0].url, location.origin).searchParams;
  const today = reportingDate(new Date());
  expect(params.get('w_start')).toBe(dates ? '2026-09-01' : today);
  expect(params.get('w_end')).toBe(dates ? '2026-09-30' : today);
});
it('standard selection recovers from cooldown without notifying the focused overview', async () => {
  vi.useFakeTimers(); let now = 0; vi.spyOn(performance, 'now').mockImplementation(() => now);

  render(<><Selection root="" shopPk="7" blocked={false} fence={{ current: 1000 }} applied={[]} onApply={vi.fn()}  /><Toast.Provider /></>);
  expect(screen.getByRole('button', { name: '查询' })).toBeDisabled();
  expect(calls.some(call => call.init?.method === 'PATCH')).toBe(false);
  now = 1001; await act(async () => { await vi.advanceTimersByTimeAsync(1001); });
  expect(screen.getByRole('button', { name: '查询' })).toBeEnabled();
  expect(calls.some(call => call.init?.method === 'PATCH')).toBe(false);
});
it('loads the full overview for the standard page with the prediction controls', async () => {
  await act(async () => { render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>); });
  await screen.findByText('TEST_RESULT');
  expect(screen.getByRole('region', { name: '经营概览' })).toBeInTheDocument();
  expect(screen.getByRole('group', { name: '快捷日期范围' })).toBeInTheDocument();
  // 2026-12-13 统计投影下线（逻辑保留待恢复）：预测样本天数控件已随投影下线隐藏，原断言：
  // expect(document.getElementById('filter-projection-lookback-days')).not.toBeNull();
  expect(document.getElementById('filter-projection-lookback-days')).toBeNull();
  const read = calls.find((call) => call.url.includes('/analytics/spu-roi?'))!;
  const params = new URL(read.url, location.origin).searchParams;
  expect(params.get('view')).toBe('overview');
  expect(params.get('projection_lookback_days')).toBe('30');
  expect(params.get('profit_basis')).toBe('model');
  expect(screen.getByText('预测净利润 · V15')).toBeVisible();
  expect(screen.getAllByText('-5.00')).toHaveLength(1);
  expect(screen.getAllByText('12.00')).toHaveLength(1);
  expect(document.getElementById('sum-net-profit')).toHaveTextContent('-5.00');
  const profit = screen.getByLabelText('利润');
  const current = within(profit).getByRole('group', { name: '当前' });
  expect(current).toHaveTextContent(/净利润-5\.00.*净收入21\.00/);
  // 2026-12-14 恢复 V15 预计净利润展示（统计投影仍下线，仅 modelProfit 渲染）：
  expect(document.getElementById('sum-projected-net-profit')).toHaveTextContent('12.00');
  const projected = within(profit).getByRole('group', { name: '预计最终' });
  expect(within(projected).getByText('12.00')).toBeVisible();
  expect(within(projected).getByText('36.00')).toBeVisible();
  expect(within(projected).getByText('预测净利润 · V15')).toBeVisible();
  expect(screen.queryByRole('region', { name: '历史风险参考' })).toBeNull();
  expect(calls.some((call) => call.url.includes('/reporting/focused-spus/'))).toBe(false);
  expect(screen.getByRole('region', { name: '商品经营明细' })).toContainElement(screen.getByLabelText('TEST 盈利行'));
  expect(screen.getByRole('region', { name: '店铺、日期与 SPU 筛选' })).not.toHaveClass('erp-panel');
  expect(screen.getByRole('region', { name: '商品经营明细' })).not.toHaveClass('erp-panel');
});
it.each([
  ['spu-roi', 'shop_pk=7', null, '2026-10-31'],
  ['spu-roi', 'scope=all', 'all', '2026-11-01'],
  ['focused-spus', 'shop_pk=7', 'focused', '2026-11-01'],
] as const)('%s %s sends the Vietnam day at the time 今天 is clicked', async (pageId, search, scope, expectedDay) => {
  componentScope.renderSummary = false;
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(new Date('2026-10-31T16:59:59Z'));
  history.replaceState(null, '', `/v2/pages/${pageId}?${search}`);
  const user = userEvent.setup({ delay: null });
  render(<><Page bootstrap={{ ...bootstrap, pageId }} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  const group = within(screen.getByRole('group', { name: '快捷日期范围' }));
  const today = group.getByRole('button', { name: '今天' });
  const reads = () => calls.filter(call => call.url.includes('/analytics/spu-roi?'));
  const latest = () => new URL(reads().at(-1)!.url, location.origin).searchParams;
  const count = reads().length;
  if (expectedDay === '2026-11-01') vi.setSystemTime(new Date('2026-10-31T17:00:00Z'));
  await user.click(today);
  await waitFor(() => expect(reads()).toHaveLength(count + 1));
  expect(latest().get('w_start')).toBe(expectedDay);
  expect(latest().get('w_end')).toBe(expectedDay);
  expect(latest().has('through_yesterday')).toBe(false);
  expect(latest().get('scope')).toBe(scope);
  expect(latest().get('shop_pk')).toBe(scope === 'all' ? null : '7');
  expect(latest().get('profit_basis')).toBe('model');
  expect(screen.getByLabelText('销售/退款起始日期（空 = 不限）')).toHaveValue(expectedDay);
  expect(screen.getByLabelText('销售/退款截止日期（空 = 不限）')).toHaveValue(expectedDay);
  expect(today).toHaveAttribute('aria-pressed', 'true');
  expect(screen.queryByText('日期未应用')).toBeNull();
});
it.each(['spu-roi', 'focused-spus'] as const)('%s presets fill the date inputs and query immediately', async (pageId) => {
  componentScope.renderSummary = false;
  const user = userEvent.setup({ delay: null });
  await act(async () => { render(<><Page bootstrap={{ ...bootstrap, pageId }} /><Toast.Provider /></>); });
  await screen.findByText('TEST_RESULT');
  const presets = datePresets(reportingDate(new Date()));
  const ranged = presets.find((option) => option.id === '7') ?? presets.find((option) => option.id === '30')!;
  const start = screen.getByLabelText('销售/退款起始日期（空 = 不限）');
  const end = screen.getByLabelText('销售/退款截止日期（空 = 不限）');
  const reads = () => calls.filter((call) => call.url.includes('/analytics/spu-roi?'));
  const lastParams = () => new URL(reads().at(-1)!.url, location.origin).searchParams;
  let count = reads().length;
  await user.click(screen.getByRole('button', { name: ranged.label }));
  await waitFor(() => expect(reads()).toHaveLength(count + 1));
  expect(start).toHaveValue(ranged.start);
  expect(end).toHaveValue(ranged.end);
  expect(lastParams().get('w_start')).toBe(ranged.start);
  expect(lastParams().get('w_end')).toBe(ranged.end);
  expect(lastParams().get('offset')).toBe('0');
  expect(lastParams().has('through_yesterday')).toBe(false);
  expect(screen.queryByText('日期未应用')).toBeNull();
  count = reads().length;
  await user.click(screen.getByRole('button', { name: '全部历史' }));
  await waitFor(() => expect(reads()).toHaveLength(count + 1));
  expect(start).toHaveValue('');
  expect(end).toHaveValue('');
  expect(lastParams().has('w_start')).toBe(false);
  expect(lastParams().has('w_end')).toBe(false);
  expect(lastParams().get('offset')).toBe('0');
  expect(lastParams().get('through_yesterday')).toBeNull();
  expect(lastParams().get('scope')).toBe(pageId === 'focused-spus' ? 'focused' : null);
  expect(lastParams().get('profit_basis')).toBe('model');
});
it('queries a legal preset after manually inverted dates without applying the invalid draft', async () => {
  componentScope.renderSummary = false;
  history.replaceState(null, '', '/v2/pages/spu-roi?shop_pk=7&w_start=2026-09-01&w_end=2026-09-30');
  const user = userEvent.setup({ delay: null });
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  const start = screen.getByLabelText('销售/退款起始日期（空 = 不限）');
  const end = screen.getByLabelText('销售/退款截止日期（空 = 不限）');
  fireEvent.change(start, { target: { value: '2026-10-01' } });
  expect(await screen.findByText('起始日期不能晚于截止日期')).toBeVisible();
  const reads = () => calls.filter((call) => call.url.includes('/analytics/spu-roi?'));
  const count = reads().length;
  const presets = datePresets(reportingDate(new Date()));
  const ranged = presets.find((option) => option.id === '7') ?? presets.find((option) => option.id === '30')!;
  await user.click(screen.getByRole('button', { name: ranged.label }));
  await waitFor(() => expect(reads()).toHaveLength(count + 1));
  const params = new URL(reads().at(-1)!.url, location.origin).searchParams;
  expect(params.get('w_start')).toBe(ranged.start);
  expect(params.get('w_end')).toBe(ranged.end);
  expect(start).toHaveValue(ranged.start);
  expect(end).toHaveValue(ranged.end);
  expect(screen.queryByText('日期未应用')).toBeNull();
});
it('re-clicking a preset explicitly re-reads from the first page', async () => {
  componentScope.renderSummary = false;
  overviewTotal = 101;
  history.replaceState(null, '', '/v2/pages/spu-roi?shop_pk=7&w_start=2026-09-01&w_end=2026-09-30');
  const user = userEvent.setup({ delay: null });
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  const reads = () => calls.filter((call) => call.url.includes('/analytics/spu-roi?'));
  const latest = () => new URL(reads().at(-1)!.url, location.origin).searchParams;
  const next = within(screen.getByRole('navigation', { name: 'SPU 管理 分页' })).getByRole('button', { name: '下一页' });
  await waitFor(() => expect(next).toBeEnabled());
  await user.click(next);
  await waitFor(() => expect(latest().get('offset')).toBe('100'));
  const presets = datePresets(reportingDate(new Date()));
  const ranged = presets.find((option) => option.id === '7') ?? presets.find((option) => option.id === '30')!;
  const button = screen.getByRole('button', { name: ranged.label });
  const count = reads().length;
  await user.click(button);
  await waitFor(() => expect(reads()).toHaveLength(count + 1));
  expect(latest().get('offset')).toBe('0');
  expect(latest().get('w_start')).toBe(ranged.start);
  expect(latest().get('w_end')).toBe(ranged.end);
  const firstBatch = latest().get('batch');
  await user.click(button);
  await waitFor(() => expect(reads()).toHaveLength(count + 2));
  expect(latest().get('offset')).toBe('0');
  expect(latest().get('w_start')).toBe(ranged.start);
  expect(latest().get('w_end')).toBe(ranged.end);
  expect(latest().get('batch')).not.toBe(firstBatch);
});
it('applying a preset preserves the committed keyword filter', async () => {
  componentScope.renderSummary = false;
  history.replaceState(null, '', '/v2/pages/spu-roi?shop_pk=7&q=TEST_KEEP&w_start=2026-09-01&w_end=2026-09-30');
  const user = userEvent.setup({ delay: null });
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  const reads = () => calls.filter((call) => call.url.includes('/analytics/spu-roi?'));
  const count = reads().length;
  const presets = datePresets(reportingDate(new Date()));
  const ranged = presets.find((option) => option.id === '7') ?? presets.find((option) => option.id === '30')!;
  await user.click(screen.getByRole('button', { name: ranged.label }));
  await waitFor(() => expect(reads()).toHaveLength(count + 1));
  const params = new URL(reads().at(-1)!.url, location.origin).searchParams;
  expect(params.get('q')).toBe('TEST_KEEP');
  expect(params.get('w_start')).toBe(ranged.start);
  expect(params.get('w_end')).toBe(ranged.end);
  expect(new URL(location.href).searchParams.get('q')).toBe('TEST_KEEP');
});
it('applying a preset keeps committed SPU filters and leaves an unsubmitted SPU draft untouched', async () => {
  componentScope.renderSummary = false;
  history.replaceState(null, '', '/v2/pages/spu-roi?shop_pk=7&spu_ids=TEST_OLD&w_start=2026-09-01&w_end=2026-09-30');
  const user = userEvent.setup({ delay: null });
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  fireEvent.change(screen.getByRole('textbox', { name: '按 SPU ID / 标题搜索' }), { target: { value: 'TEST_NEW' } });
  fireEvent.click(await screen.findByRole('checkbox', { name: /TEST_NEW/ }));
  expect(await screen.findByText('有未应用的 SPU 选择，点击查询生效')).toBeVisible();
  const reads = () => calls.filter((call) => call.url.includes('/analytics/spu-roi?'));
  const count = reads().length;
  const presets = datePresets(reportingDate(new Date()));
  const ranged = presets.find((option) => option.id === '7') ?? presets.find((option) => option.id === '30')!;
  await user.click(screen.getByRole('button', { name: ranged.label }));
  await waitFor(() => expect(reads()).toHaveLength(count + 1));
  const params = new URL(reads().at(-1)!.url, location.origin).searchParams;
  expect(params.get('spu_ids')).toBe('TEST_OLD');
  expect(params.get('w_start')).toBe(ranged.start);
  expect(params.get('w_end')).toBe(ranged.end);
  expect(screen.getByText('有未应用的 SPU 选择，点击查询生效')).toBeVisible();
  expect(screen.getByRole('checkbox', { name: /TEST_NEW/ })).toBeChecked();
});
it('keeps focused date edits in the draft until 查询', async () => {
  history.replaceState(null,'','/v2/pages/spu-roi?shop_pk=7&w_start=&w_end=');
  const user = userEvent.setup({ delay: null });
  render(<><Page bootstrap={{ ...bootstrap, pageId: 'focused-spus' }} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  const start = screen.getByLabelText('销售/退款起始日期（空 = 不限）');
  const end = screen.getByLabelText('销售/退款截止日期（空 = 不限）');
  expect(screen.getByText('全部历史 · CNY')).toBeVisible();
  const reads = () => calls.filter(call => call.url.includes('/analytics/spu-roi?'));
  const edit = async (input: HTMLElement, value: string, from: string | null, to: string | null) => {
    const count = reads().length;
    fireEvent.change(input, { target: { value } });
    fireEvent.blur(input);
    expect(reads()).toHaveLength(count);
    await user.click(screen.getByRole('button', { name: '查询' }));
    await waitFor(() => expect(reads()).toHaveLength(count + 1));
    const label = from || to ? `${from || '不限'} ~ ${to || '不限'} · CNY` : '全部历史 · CNY';
    expect(await screen.findByText(label)).toBeVisible();
    const params = new URL(reads().at(-1)!.url, location.origin).searchParams;
    expect(params.get('scope')).toBe('focused');
    expect(params.get('profit_basis')).toBe('model');
    expect(params.get('through_yesterday')).toBeNull();
    expect(params.get('w_start')).toBe(from);
    expect(params.get('w_end')).toBe(to);
  };
  await edit(start, '2026-12-11', '2026-12-11', null);
  await edit(end, '2026-12-13', '2026-12-11', '2026-12-13');
  await edit(start, '', null, '2026-12-13');
  await edit(end, '', null, null);
});
it('keeps focused dates with results and the sample control inside profit', async () => {
  const pageId = 'focused-spus';
  await act(async () => { render(<><Page bootstrap={{ ...bootstrap, pageId }} /><Toast.Provider /></>); });
  await screen.findByText('TEST_RESULT');
  const overview = screen.getByRole('region', { name: '经营概览' });
  const filters = screen.getByRole('region', { name: '店铺、日期与 SPU 筛选' });
  const details = screen.getByRole('region', { name: '商品经营明细' });
  expect(filters).not.toHaveClass('erp-panel');
  expect(details).not.toHaveClass('erp-panel');
  expect(overview.contains(filters)).toBe(false);
  expect(within(filters).getByRole('group', { name: '快捷日期范围' })).toBeInTheDocument();
  expect(filters.compareDocumentPosition(details) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(filters).not.toContainElement(screen.getByLabelText('按 SPU ID / 标题搜索'));
  expect(overview.compareDocumentPosition(screen.getByLabelText('按 SPU ID / 标题搜索')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  // 2026-12-13 统计投影下线（逻辑保留待恢复）：历史预测依据 region 与样本控件归属断言随投影下线移除，原断言：
  // const sample = within(overview).getByRole('region', { name: '历史预测依据' });
  // const profit = within(overview).getByLabelText('利润');
  // expect(profit).toContainElement(document.getElementById('filter-projection-lookback-days'));
  // expect(sample.contains(document.getElementById('filter-projection-lookback-days'))).toBe(false);
  // expect(profit).toContainElement(sample);
  expect(within(overview).queryByRole('region', { name: '历史预测依据' })).toBeNull();
  expect(within(overview).getByLabelText('销售')).toBeInTheDocument();
  expect(within(overview).getByLabelText('成本')).toBeInTheDocument();
  expect(within(overview).getByLabelText('利润')).toBeInTheDocument();
  expect(document.getElementById('sum-net-profit')).not.toBeNull();
  // 2026-12-14 恢复 focused 页 V15 预计净利润展示（统计投影：历史预测依据 region 保持隐藏）：
  expect(document.getElementById('sum-projected-net-profit')).not.toBeNull();
  expect(screen.getByText('预测净利润 · V15')).toBeVisible();
});
it('switches both profit amounts and risks while retaining date and shop', async () => {
  render(<Page bootstrap={bootstrap} />);
  await screen.findByText('TEST_RESULT');
  expect(document.getElementById('sum-net-profit')).toHaveTextContent('-5.00');
  fireEvent.click(screen.getByRole('button',{name:/重点关注/}));
  await screen.findByText('TEST_RESULT');
  expect(document.getElementById('sum-net-profit')).toHaveTextContent('392.06');
  expect(document.getElementById('sum-projected-net-profit')).toHaveTextContent('242.07');
  expect(document.getElementById('sum-refund-rate')).toHaveTextContent('5.26%');
  expect(document.getElementById('sum-return-rate')).toHaveTextContent('2.63%');
  const reads = calls.filter(c=>c.url.includes('/analytics/spu-roi?')).map(c=>new URL(c.url,location.origin).searchParams);
  expect(reads).toHaveLength(2);
  for (const key of ['shop_pk','w_start','w_end']) expect(reads[0].get(key)).toBe(reads[1].get(key));
});

it('both page profiles render through the same React owner and keep the server scope', async () => {
  // This case owns request scope; Summary.test.tsx owns metric rendering.
  // Layout cases above continue rendering the real Summary.
  componentScope.renderSummary = false;
  await act(async () => { render(<><Page bootstrap={{ ...bootstrap, pageId: 'focused-spus' }} /><Toast.Provider /></>); });
  await screen.findByText('TEST_RESULT');
  const reads = calls.filter((call) => call.url.includes('/analytics/spu-roi?'));
  expect(reads.length).toBeGreaterThan(0); const query = new URL(reads.at(-1)!.url, location.origin).searchParams;
  expect(query.get('profit_basis')).toBe('model');
  expect(query.get('through_yesterday')).toBeNull();
  expect(query.get('w_end')).toBe(reportingDate(new Date()));
  expect(query.get('scope')).toBe('focused'); expect(query.has('spu_ids')).toBe(false); expect(query.get('w_start')).toBe(reportingDate(new Date()));
  expect(calls.filter((call) => call.url.includes('channel-accounts'))).toHaveLength(1);
});
it.each(['spu-roi', 'focused-spus'] as const)('%s switches listing and delivery filters through dropdowns and resets pagination', async (pageId) => {
  componentScope.renderSummary = false;
  overviewTotal = 201;
  const user = userEvent.setup({ delay: null });
  await act(async () => { render(<><Page bootstrap={{ ...bootstrap, pageId }} /><Toast.Provider /></>); });
  await screen.findByText('TEST_RESULT');
  const latestParams = () => new URL(calls.filter((call) => call.url.includes('/analytics/spu-roi?')).at(-1)!.url, location.origin).searchParams;
  const choose = async (label: string, option: string) => {
    await user.click(screen.getByRole('button', { name: (name) => name.includes(label) }));
    await user.click(await screen.findByText(option, { selector: '[role=option]' }));
  };
  expect(latestParams().get('listed_only')).toBe('false');
  expect(latestParams().get('delisted_only')).toBe('false');
  expect(latestParams().get('ad_delivery')).toBe('all');
  expect(screen.queryByRole('checkbox', { name: '仅展示已上架' })).toBeNull();
  expect(screen.queryByRole('checkbox', { name: '只看下架' })).toBeNull();
  await choose('上架状态', '上架');
  await waitFor(() => expect(latestParams().get('listed_only')).toBe('true'));
  const next = within(screen.getByRole('navigation', { name: 'SPU 管理 分页' })).getByRole('button', { name: '下一页' });
  await waitFor(() => expect(next).toBeEnabled());
  await user.click(next);
  await waitFor(() => expect(latestParams().get('offset')).toBe('100'));
  await choose('上架状态', '下架');
  await waitFor(() => expect(latestParams().get('delisted_only')).toBe('true'));
  expect(latestParams().get('offset')).toBe('0');
  expect(latestParams().get('listed_only')).toBe('false');
  await choose('上架状态', '全部');
  await waitFor(() => expect(latestParams().get('delisted_only')).toBe('false'));
  expect(latestParams().get('listed_only')).toBe('false');
  await choose('投广状态', '投广中');
  await waitFor(() => expect(latestParams().get('ad_delivery')).toBe('active'));
  await choose('投广状态', '未投广');
  await waitFor(() => expect(latestParams().get('ad_delivery')).toBe('inactive'));
  await choose('投广状态', '全部');
  await waitFor(() => expect(latestParams().get('ad_delivery')).toBe('all'));
  expect(latestParams().get('offset')).toBe('0');
  expect(latestParams().has('include_all')).toBe(false);
  expect(latestParams().has('fee_rate')).toBe(false);
  expect(screen.queryByRole('button', { name: /更多/ })).not.toBeInTheDocument();
  expect(screen.queryByLabelText('临时覆写平台佣金费率（百分比）')).not.toBeInTheDocument();
  expect(screen.queryByText('含无活动 SPU')).not.toBeInTheDocument();
  const saved = JSON.parse(localStorage.getItem('tts-erp:spu-roi:v2::tester')!);
  expect(saved).not.toHaveProperty('listedOnly');
  expect(saved).not.toHaveProperty('delistedOnly');
});
