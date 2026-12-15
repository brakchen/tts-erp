import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import Page from './index';
import Selection from './Selection';
import type { FrontendBootstrap } from '../../shared/contracts';
import { datePresets, reportingDate } from './query';

vi.mock('./ProfitabilityTable', () => ({ sortLabel: (value: string) => value, ProfitabilityTable: ({ rows, selected, onSelect, onStar }: { onStar?:(id:string,active:boolean)=>void; rows: { spu_id: string }[]; selected: readonly string[]; onSelect: (id: string, selected: boolean) => void }) => <div aria-label="TEST 盈利行">{rows.map((row) => <span key={row.spu_id}>{row.spu_id}{onStar && <button onClick={()=>onStar(row.spu_id,false)}>关注 {row.spu_id}</button>}<input type="checkbox" aria-label={`导出选择 ${row.spu_id}`} checked={selected.includes(row.spu_id)} onChange={(event) => onSelect(row.spu_id, event.target.checked)} /></span>)}</div> }));
const exportActions = vi.hoisted(() => ({ build: vi.fn(), download: vi.fn() }));
vi.mock('./exportIds', async (original) => ({ ...await original<typeof import('./exportIds')>(), buildSpuIdWorkbook: exportActions.build, downloadFile: exportActions.download }));
// Keep Summary real by default for layout, dates and the focused-save integration.
// Request/selection cases opt out explicitly; Summary.test.tsx owns metric detail.
const componentScope = vi.hoisted(() => ({ renderSummary: true }));
vi.mock('./Summary', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./Summary')>();
  return { ...actual, Summary: (props: Parameters<typeof actual.Summary>[0]) => componentScope.renderSummary ? <actual.Summary {...props} /> : null };
});
const bootstrap: FrontendBootstrap = { pageId: 'spu-roi', preferenceSubject:'TEST_USER', pageCapabilities: {spuStore:true, spuFocus:true, interceptConfigs:false, interceptRequests:false, interceptStats:false, runtimeConfigs:false}, rootPath: '', releaseId: 'TEST_release', navigation: [], roleCapabilities: { readwrite: true, admin: false } };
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
function response(data: unknown, status = 200) { return new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } }); }
async function clickWithFakeTimers(user: ReturnType<typeof userEvent.setup>, target: HTMLElement) {
  await act(async () => {
    let completed = false;
    const click = user.click(target).then(() => { completed = true; });
    // userEvent advances its delays; RTL's asyncWrapper also schedules a 0ms
    // drain which it auto-advances only under Jest, not Vitest's fake timers.
    await vi.advanceTimersByTimeAsync(0);
    if (!completed) await vi.advanceTimersByTimeAsync(1);
    await click;
  });
}
beforeEach(() => {
  componentScope.renderSummary = true;
  exportActions.build.mockReset().mockResolvedValue(new Blob(['TEST_XLSX'])); exportActions.download.mockReset();
  calls = []; stored = [{ spuId: 'TEST_OLD', title: 'TEST 原商品' }]; patchFailure = undefined; overviewError = undefined; overviewTotal = 1; shopRows = [shop]; limitedFocusedShop = undefined; localStorage.clear(); history.replaceState(null, '', '/v2/pages/spu-roi?shop_pk=7');
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input); calls.push({ url, init });
    if (url.includes('channel-accounts')) return response(shopRows);
    if (url.includes('channel-product-options')) return response([{ spu_id: 'TEST_NEW', title: 'TEST 新商品', status: 'ACTIVATE' }]);
    if (url.includes('/reporting/focused-spus/')) {
      const shopPk = new URL(url, location.origin).pathname.split('/').at(-1)!;
      if (init?.method === 'PATCH') {
        if (patchFailure) return response({ detail: 'TEST_failure' }, patchFailure);
        const body = JSON.parse(String(init.body)); stored = stored.filter((item) => !body.removeSpuIds.includes(item.spuId)); for (const id of body.addSpuIds) stored.push({ spuId: id, title: id });
        if (overviewTotal > 1) overviewTotal = stored.length;
        return response({ shopPk: 7, total: stored.length, addedSpuIds: body.addSpuIds, removedSpuIds: body.removeSpuIds, changes: [...body.addSpuIds,...body.removeSpuIds].map(spuId => ({spuId, active:body.addSpuIds.includes(spuId), updatedAt:'2026-12-14T10:01:00.123456Z'})) });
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
      } else if (params.get('profit_basis') === 'model_projection') {
        result.meta.profit_basis = 'model_projection';
        Object.assign(result.totals, { profit_status: 'profit', net_revenue: '21.00', projected_net_profit: '-8.25',
          projected_net_revenue: params.get('projection_lookback_days') === '90' ? '26.00' : '24.00',
          forecast_quality: { total_count: 5, covered_count: 3, estimated_count: 1, missing_count: 1, coverage_rate: '0.60' } });
      }
      const quality = {total_count:1,covered_count:1,estimated_count:0,missing_count:0,coverage_rate:'1'};
      Object.assign(result.totals, {forecast_quality:quality});
      result.items.forEach(row=>Object.assign(row,{forecast_quality:quality}));
      const kind = params.get('scope') ?? 'shop';
      result.meta.reportScope = {version:2, kind, shopPk:params.get('shop_pk'),
        focusedCount:kind === 'all' ? null : stored.length, baseCount:kind === 'focused' ? stored.length : overviewTotal,
        emptyFocus:kind === 'focused' && !stored.length, idleCount:kind === 'focused' ? 0 : null};
      result.meta.window = {start:params.get('w_start'),end:params.get('w_end')};
      for (const row of result.items) Object.assign(row, {isFocused:kind === 'all' ? null : kind === 'focused',hasActivity:true});
      if (kind === 'focused' && !stored.length) return response({...result, items:[],total:0,totals:{}});
      if (kind === 'focused') Object.assign(result.totals,{current_net_profit:'18.25'});
      if (Number(params.get('offset')) >= result.total) result.items = [];
      return response(result);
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
  const onFocused = vi.fn();
  render(<><Selection root="" shopPk="7" focused={false} canWrite blocked={false} fence={{ current: 1000 }} applied={[]} onApply={vi.fn()} onFocused={onFocused} /><Toast.Provider /></>);
  expect(screen.getByRole('button', { name: '查询' })).toBeDisabled();
  expect(onFocused).not.toHaveBeenCalled();
  now = 1001; await act(async () => { await vi.advanceTimersByTimeAsync(1001); });
  expect(screen.getByRole('button', { name: '查询' })).toBeEnabled();
  expect(onFocused).not.toHaveBeenCalled();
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
  const user = userEvent.setup();
  render(<><Page bootstrap={{ ...bootstrap, pageId }} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  const group = within(screen.getByRole('group', { name: '快捷日期范围' }));
  const today = group.getByRole('button', { name: '今天' });
  if (expectedDay === '2026-11-01') vi.setSystemTime(new Date('2026-10-31T17:00:00Z'));
  await user.click(today);
  const latest = () => new URL(calls.filter(call => call.url.includes('/analytics/spu-roi?')).at(-1)!.url, location.origin).searchParams;
  await waitFor(() => expect(latest().get('w_start')).toBe(expectedDay));
  expect(latest().get('w_end')).toBe(expectedDay);
  expect(latest().has('through_yesterday')).toBe(false);
  expect(latest().get('scope')).toBe(scope);
  expect(latest().get('shop_pk')).toBe(scope === 'all' ? null : '7');
  expect(latest().get('profit_basis')).toBe('model');
  expect(screen.getByLabelText('销售/退款起始日期（空 = 不限）')).toHaveValue(expectedDay);
  expect(screen.getByLabelText('销售/退款截止日期（空 = 不限）')).toHaveValue(expectedDay);
  expect(today).toHaveAttribute('aria-pressed', 'true');
});
it.each(['spu-roi', 'focused-spus'] as const)('%s presets fill the date inputs and query the matching range', async (pageId) => {
  componentScope.renderSummary = false;
  const user = userEvent.setup();
  await act(async () => { render(<><Page bootstrap={{ ...bootstrap, pageId }} /><Toast.Provider /></>); });
  await screen.findByText('TEST_RESULT');
  expect(screen.queryByText(/起止日期均为空时/)).toBeNull();
  const presets = datePresets(reportingDate(new Date()));
  // 「近 7 天」与「本月」重合时会被去重，退到「近 30 天」（两者不会同时去重）。
  const ranged = presets.find((option) => option.id === '7') ?? presets.find((option) => option.id === '30')!;
  const start = screen.getByLabelText('销售/退款起始日期（空 = 不限）');
  const end = screen.getByLabelText('销售/退款截止日期（空 = 不限）');
  const reads = () => calls.filter((call) => call.url.includes('/analytics/spu-roi?'));
  const lastParams = () => new URL(reads().at(-1)!.url, location.origin).searchParams;
  await user.click(screen.getByRole('button', { name: ranged.label }));
  await waitFor(() => expect(lastParams().get('w_start')).toBe(ranged.start));
  expect(lastParams().get('w_end')).toBe(ranged.end);
  expect(lastParams().has('through_yesterday')).toBe(false);
  expect(start).toHaveValue(ranged.start);
  expect(end).toHaveValue(ranged.end);
  await user.click(screen.getByRole('button', { name: '全部历史' }));
  await waitFor(() => expect(lastParams().has('w_start')).toBe(false));
  expect(lastParams().has('w_end')).toBe(false);
  expect(lastParams().get('through_yesterday')).toBeNull();
  expect(lastParams().get('scope')).toBe(pageId === 'focused-spus' ? 'focused' : null);
  expect(lastParams().get('profit_basis')).toBe('model');
  expect(start).toHaveValue('');
  expect(end).toHaveValue('');
});
it('keeps focused date edits explicit until both inputs are cleared', async () => {
  render(<><Page bootstrap={{ ...bootstrap, pageId: 'focused-spus' }} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  const start = screen.getByLabelText('销售/退款起始日期（空 = 不限）');
  const end = screen.getByLabelText('销售/退款截止日期（空 = 不限）');
  await userEvent.setup().click(screen.getByRole('button', {name:'全部历史'}));
  await screen.findByText('全部历史 · CNY');
  const historyLabel = '全部历史 · CNY';
  expect(screen.getByText(historyLabel)).toBeVisible();
  expect(start).toHaveValue('');
  expect(end).toHaveValue('');
  const edit = async (input: HTMLElement, value: string, from: string | null, to: string | null) => {
    fireEvent.change(input, { target: { value } });
    fireEvent.blur(input);
    const label = from || to ? `${from || '不限'} ~ ${to || '不限'} · CNY` : historyLabel;
    expect(await screen.findByText(label)).toBeVisible();
    await waitFor(() => {
      const read = calls.filter(call => call.url.includes('/analytics/spu-roi?')).at(-1)!;
      const params = new URL(read.url, location.origin).searchParams;
      expect(params.get('scope')).toBe('focused');
      expect(params.get('profit_basis')).toBe('model');
      expect(params.get('through_yesterday')).toBeNull();
      expect(params.get('w_start')).toBe(from);
      expect(params.get('w_end')).toBe(to);
    });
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
  expect(details).toContainElement(screen.getByLabelText('明细关键词'));
  expect(overview.compareDocumentPosition(screen.getByLabelText('明细关键词')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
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
  expect(screen.getByText(/预测净利润 · V15/)).toBeVisible();
});
it('displays scoped V15 and current profit independently', async () => {
  render(<><Page bootstrap={{...bootstrap, pageId:'focused-spus'}}/><Toast.Provider/></>);
  await screen.findByText('TEST_RESULT');
  expect(document.getElementById('sum-net-profit')).toHaveTextContent('18.25');
  expect(document.getElementById('sum-projected-net-profit')).toHaveTextContent('12.00');
  expect(document.getElementById('sum-net-revenue')).toHaveTextContent('21.00');
  expect(screen.getByText('预测净利润 · V15')).toBeVisible();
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
  const user = userEvent.setup();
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
  const next = within(screen.getByRole('navigation', { name: 'SPU ROI 分页' })).getByRole('button', { name: '下一页' });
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
  const saved = JSON.parse(localStorage.getItem(`tts-erp:spu-roi:v2::TEST_USER`)!);
  expect(saved).not.toHaveProperty('listedOnly');
  expect(saved).not.toHaveProperty('delistedOnly');
});
it('adding one focused search result never implicitly removes existing subscriptions', async () => {
  // Keep the real Summary in this mutation → refreshed-overview integration.
  const fetcher = vi.mocked(fetch); const original = fetcher.getMockImplementation()!;
  fetcher.mockImplementation(async (input, init) => {
    if (String(input).includes('/analytics/spu-roi?')) {
      const result = await (await original(input,init)).json(); result.totals.current_net_profit = stored.length === 1 ? '12.0000' : '24.0000';
      return Promise.resolve(response(result));
    }
    return original(input, init);
  });
  render(<><Page bootstrap={{ ...bootstrap, pageId: 'focused-spus' }} /><Toast.Provider /></>);
  fireEvent.click(await screen.findByRole('button',{name:'管理关注'}));
  await screen.findByRole('button', { name: '移除 SPU TEST_OLD' });
  await waitFor(() => expect(document.getElementById('sum-net-profit')).toHaveTextContent('12.00'));
  expect(calls.filter((call) => call.url.includes('/analytics/spu-roi?'))).toHaveLength(1);
  fireEvent.change(screen.getByLabelText('按 SPU ID / 标题搜索'), { target: { value: 'TEST 新' } });
  const option = await screen.findByRole('checkbox', { name: /TEST_NEW/ }); fireEvent.click(option);
  await waitFor(() => expect(calls.filter((call) => call.init?.method === 'PATCH')).toHaveLength(1));
  const patch = calls.find((call) => call.init?.method === 'PATCH')!;
  expect(JSON.parse(String(patch.init?.body))).toEqual({ addSpuIds: ['TEST_NEW'], removeSpuIds: [] });
  expect(patch.init?.headers && new Headers(patch.init.headers).get('X-Requested-With')).toBe('tts-erp');
  await screen.findByRole('button', { name: '移除 SPU TEST_NEW' });
  await waitFor(() => expect(document.getElementById('sum-net-profit')).toHaveTextContent('24.00'));
  expect(calls.filter((call) => call.url.includes('/analytics/spu-roi?'))).toHaveLength(2);
  expect(screen.getByRole('button', { name: '移除 SPU TEST_OLD' })).toBeInTheDocument();
  expect(calls.filter((call) => call.init?.method === 'PATCH')).toHaveLength(1);
});
it('shows every focused SPU inside the search field and removes only the clicked tag after saving', async () => {
  componentScope.renderSummary = false;
  stored = Array.from({ length: 29 }, (_, i) => ({ spuId: `TEST_TAG_${i}`, title: `TEST 商品 ${i}` }));
  const fetcher = vi.mocked(fetch); const original = fetcher.getMockImplementation()!; let finish!: () => void;
  fetcher.mockImplementation((input, init) => init?.method === 'PATCH' ? new Promise<Response>((resolve) => { finish = () => { void original(input, init).then(resolve); }; }) : original(input, init));
  render(<><Page bootstrap={{ ...bootstrap, pageId: 'focused-spus' }} /><Toast.Provider /></>);
  fireEvent.click(await screen.findByRole('button',{name:'管理关注'}));
  await screen.findByRole('button', { name: '移除 SPU TEST_TAG_28' });
  const field = screen.getByLabelText('SPU 搜索与已选标签');
  expect(within(field).getAllByRole('button', { name: /^移除 SPU / })).toHaveLength(29);
  expect(field).toContainElement(screen.getByLabelText('按 SPU ID / 标题搜索'));
  expect(field.querySelector('details')).toBeNull();
  fireEvent.click(within(field).getByRole('button', { name: '移除 SPU TEST_TAG_12' }));
  await waitFor(() => expect(finish).toBeTypeOf('function'));
  expect(within(field).getAllByRole('button', { name: /^移除 SPU / })).toHaveLength(29);
  expect(within(field).getByRole('button', { name: '移除 SPU TEST_TAG_12' })).toBeDisabled();
  await act(async () => { finish(); });
  await waitFor(() => expect(within(field).queryByRole('button', { name: '移除 SPU TEST_TAG_12' })).toBeNull());
  expect(within(field).getAllByRole('button', { name: /^移除 SPU / })).toHaveLength(28);
  const writes = calls.filter((call) => call.init?.method === 'PATCH');
  expect(writes).toHaveLength(1);
  expect(JSON.parse(String(writes[0].init?.body))).toEqual({ addSpuIds: [], removeSpuIds: ['TEST_TAG_12'] });
  expect(stored.map((item) => item.spuId)).toEqual(Array.from({ length: 29 }, (_, i) => `TEST_TAG_${i}`).filter((id) => id !== 'TEST_TAG_12'));
});
it('shows focused tags in the search field without allowing readonly removal', async () => {
  componentScope.renderSummary = false;
  render(<><Page bootstrap={{ ...bootstrap, pageId: 'focused-spus', roleCapabilities: { readwrite: false, admin: false } }} /><Toast.Provider /></>);
  fireEvent.click(await screen.findByRole('button',{name:'管理关注'}));
  const remove = await screen.findByRole('button', { name: '移除 SPU TEST_OLD' });
  expect(screen.getByRole('group', { name: 'SPU 搜索与已选标签' })).toContainElement(remove);
  expect(remove).toBeDisabled();
  fireEvent.click(remove);
  expect(calls.filter((call) => call.init?.method === 'PATCH')).toHaveLength(0);
});
it('a failed focused mutation preserves selection and requires reading facts before another write', async () => {
  componentScope.renderSummary = false;
  patchFailure = 500; render(<><Page bootstrap={{ ...bootstrap, pageId: 'focused-spus' }} /><Toast.Provider /></>);
  fireEvent.click(await screen.findByRole('button',{name:'管理关注'}));
  const remove = await screen.findByRole('button', { name: '移除 SPU TEST_OLD' }); fireEvent.click(remove);
  const retryRead = await screen.findByRole('button', { name: '重新读取关注事实' });
  expect(screen.getByRole('button', { name: '移除 SPU TEST_OLD' })).toBeDisabled();
  expect(calls.filter((call) => call.init?.method === 'PATCH')).toHaveLength(1);
  fireEvent.click(retryRead);
  await waitFor(() => expect(screen.getByRole('button', { name: '移除 SPU TEST_OLD' })).toBeEnabled());
  expect(calls.filter((call) => call.init?.method === 'PATCH')).toHaveLength(1);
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
  componentScope.renderSummary = false;
  patchFailure = 403; render(<><Page bootstrap={{ ...bootstrap, pageId: 'focused-spus' }} /><Toast.Provider /></>);
  fireEvent.click(await screen.findByRole('button',{name:'管理关注'}));
  fireEvent.click(await screen.findByRole('button', { name: '移除 SPU TEST_OLD' }));
  fireEvent.click(await screen.findByRole('button', { name: '重新读取关注事实' }));
  await screen.findByText('服务端拒绝修改此店铺的关注清单；重新读取事实不会解除写权限限制。');
  expect(screen.getByRole('button', { name: '移除 SPU TEST_OLD' })).toBeDisabled();
  expect(calls.filter((call) => call.init?.method === 'PATCH')).toHaveLength(1);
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
  expect(screen.getByLabelText('按 SPU ID / 标题搜索')).toHaveValue('');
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
  const pagination = () => within(screen.getByLabelText('SPU ROI 分页'));
  await screen.findByText('TEST_RESULT');
  await act(async () => { fireEvent.click(pagination().getByRole('button', { name: '下一页' })); });
  await pagination().findByText('第 2 页 · 共 2 页');
  fireEvent.click(await screen.findByRole('button',{name:'管理关注'}));
  await screen.findByRole('button',{name:'移除 SPU TEST_PAGE_0'});
  const selected = within(screen.getByLabelText('SPU 搜索与已选标签'));
  expect(selected.getAllByRole('button', { name: /^移除 SPU / })).toHaveLength(101);
  const firstTag = within(selected.getByRole('row', { name: 'TEST_PAGE_0' }));
  await act(async () => { fireEvent.click(firstTag.getByRole('button', { name: '移除 SPU TEST_PAGE_0' })); });
  await waitFor(()=>expect(stored).toHaveLength(100));
  fireEvent.click(screen.getByRole('button',{name:'关闭'}));
  await pagination().findByText('第 1 页 · 共 1 页');
  await screen.findByText('TEST_RESULT');
  const last = calls.filter((call) => call.url.includes('/analytics/spu-roi?')).at(-1)!;
  expect(new URL(last.url, location.origin).searchParams.get('offset')).toBe('0');
  expect(stored).toHaveLength(100);
}, 15_000);
it('a mixed bulk lookup keeps an uncertain focused save visible instead of overwriting it with missing IDs', async () => {
  componentScope.renderSummary = false;
  patchFailure = 503; render(<><Page bootstrap={{ ...bootstrap, pageId: 'focused-spus' }} /><Toast.Provider /></>);
  fireEvent.click(await screen.findByRole('button',{name:'管理关注'}));
  await screen.findByRole('button', { name: '移除 SPU TEST_OLD' });
  const input = screen.getByRole('textbox', { name: '按 SPU ID / 标题搜索' });
  expect(fireEvent.paste(input, { clipboardData: { getData: () => 'Travel Bag' } })).toBe(true);
  fireEvent.paste(input, { clipboardData: { getData: () => 'TEST_NEW TEST_MISSING' } });
  await screen.findByRole('button', { name: '重新读取关注事实' });
  expect(await screen.findByText(/原选择保留。请先重新读取关注事实/)).toBeVisible();
  expect(input).toHaveValue('TEST_NEW, TEST_MISSING');
  expect(calls.filter((call) => call.init?.method === 'PATCH')).toHaveLength(1);
});
it('changing shop retains the selection Retry-After fence and requires explicit readback after expiry', async () => {
  componentScope.renderSummary = false;
  vi.useFakeTimers(); let now = 0; vi.spyOn(performance, 'now').mockImplementation(() => now);
  limitedFocusedShop = '7'; shopRows = [shop, { ...shop, id: 8, shop_id: 'TEST_SHOP_EIGHT', account_name: 'TEST 店铺八' }];
  render(<><Page bootstrap={{ ...bootstrap, pageId: 'focused-spus' }} /><Toast.Provider /></>);
  await act(async () => { await vi.advanceTimersByTimeAsync(1); });
  await act(async()=>{fireEvent.click(screen.getByRole('button',{name:'管理关注'}));});
  expect(screen.getByRole('button', { name: '重新读取关注事实' })).toBeDisabled();
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await act(async()=>{fireEvent.click(screen.getByRole('button',{name:'关闭'})); await vi.advanceTimersByTimeAsync(500);});
  await clickWithFakeTimers(user, screen.getByRole('button', { name: (name) => name.includes('当前店铺') }));
  await clickWithFakeTimers(user, screen.getByRole('option', { name: 'TEST 店铺八 · TEST_SHOP_EIGHT' }));
  await act(async () => { await vi.advanceTimersByTimeAsync(1); });
  await act(async()=>{fireEvent.click(screen.getByRole('button',{name:'管理关注'}));});
  const readsForEight = () => calls.filter((call) => call.url.includes('/reporting/focused-spus/8?'));
  expect(readsForEight()).toHaveLength(0);
  now = 119_000; await act(async () => { await vi.advanceTimersByTimeAsync(119_000); });
  expect(screen.getByRole('button', { name: '重新读取关注事实' })).toBeDisabled();
  now = 120_001; await act(async () => { await vi.advanceTimersByTimeAsync(1001); });
  expect(readsForEight()).toHaveLength(0);
  fireEvent.click(screen.getByRole('button', { name: '重新读取关注事实' }));
  await act(async () => { await vi.advanceTimersByTimeAsync(1); });
  expect(readsForEight()).toHaveLength(1);
  expect(calls.filter((call) => call.init?.method === 'PATCH')).toHaveLength(0);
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
  fetcher.mockImplementation(async (input, init) => {
    if (String(input).includes('/analytics/spu-roi?') && refreshed) {
      return original(input, init).then(async res => {
        const body = await res.json(); body.items[0].spu_id = 'TEST_REFRESHED'; return response(body);
      });
    }
    return original(input, init);
  });
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByText('TEST_RESULT');
  const reads = () => calls.filter((call) => call.url.includes('/analytics/spu-roi?'));
  expect(reads()).toHaveLength(1);
  const initialUrl = reads()[0].url;
  refreshed = true;
  await userEvent.setup().click(screen.getByRole('button', { name: '查询' }));
  await screen.findByText('TEST_REFRESHED');
  expect(screen.queryByText('TEST_RESULT')).not.toBeInTheDocument();
  expect(reads()).toHaveLength(2);
  expect(reads()[1].url).toBe(initialUrl);
});

it('switches between one shop and all shops without leaking precise IDs or per-shop requests', async () => {
  componentScope.renderSummary = false;
  history.replaceState(null, '', '/v2/pages/spu-roi?shop_pk=7&spu_ids=TEST_OLD&w_start=2026-09-01&w_end=2026-09-30');
  const user = userEvent.setup();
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
  expect(screen.getByRole('textbox', { name: '明细关键词' })).toBeEnabled();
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
  const user = userEvent.setup();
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
  await user.click(screen.getByRole('button', { name: '全部历史' }));
  await waitFor(() => expect(screen.getByLabelText('销售/退款截止日期（空 = 不限）')).toHaveValue(''));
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
  fetcher.mockImplementation(async (input, init) => {
    if (String(input).includes('/analytics/spu-roi?')) {
      calls.push({ url: String(input), init });
      return new Promise<Response>((resolve) => { finish = () => { void original(input, init).then(resolve); }; });
    }
    return original(input, init);
  });
  render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
  // 店铺列表加载阶段也会短暂出现同名 toast，等概览请求挂起后的稳定实例。
  await waitFor(() => expect(screen.getByText('正在加载经营数据')).toBeVisible());
  expect(screen.getByText('正在按当前筛选条件计算 SPU ROI，请稍候…')).toBeVisible();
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
  fetcher.mockImplementation(async (input, init) => {
    if (String(input).includes('/analytics/spu-roi?')) {
      const result = await (await original(input, init)).json(); result.meta = { ...result.meta, fee: { source: 'shop_estimate', rate: '0.06', per_shop: [{ shop_name: 'TEST 店铺', source: 'shop_estimate', estimate: { kept_order_count: 10, kept_share: '0.82', calculated_on: '2026-11-09' } }] } }; return Promise.resolve(response(result));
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
  const user = userEvent.setup();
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
      const body = await (await original(input, init)).json();
      body.items[0].spu_id = `TEST_PAGE_${offset}`;
      return response(body);
    }
    return original(input, init);
  });
  const user = userEvent.setup(); render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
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
  const user = userEvent.setup(); render(<><Page bootstrap={bootstrap} /><Toast.Provider /></>);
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
  const user = userEvent.setup();
  await user.hover(document.body);
  await user.hover(screen.getByRole('button', { name: /查看统计日期口径/ }));
  expect(await screen.findByRole('tooltip')).toHaveTextContent('越南时间（UTC+7）');
  expect(screen.getByRole('tooltip')).toHaveTextContent('起止日期均为空时，统计全部历史（含今天）');
  expect(calls.some((call) => call.url.includes('/analytics/spu-roi?'))).toBe(true);
  expect(screen.queryByText('当前店铺地区无法确定报表时区')).toBeNull();
});

it('switches both reports with one scoped read and keeps dates', async () => {
  render(<><Page bootstrap={bootstrap}/><Toast.Provider/></>);
  await screen.findByText('TEST_RESULT');
  expect(document.getElementById('sum-net-profit')).toHaveTextContent('-5.00');
  fireEvent.click(screen.getByRole('button',{name:/重点关注/}));
  await waitFor(() => expect(document.getElementById('sum-net-profit')).toHaveTextContent('18.25'));
  const reads = calls.filter(c=>c.url.includes('/analytics/spu-roi?')).map(c=>new URL(c.url, location.origin).searchParams);
  expect(reads).toHaveLength(2);
  expect(reads[1].get('scope')).toBe('focused');
  expect(reads[1].get('w_start')).toBe(reads[0].get('w_start'));
  expect(calls.some(c => c.url.includes('/reporting/focused-spus/'))).toBe(false);
});

it('ignores a late focus read after returning to the store', async () => {
  const fetcher = vi.mocked(fetch);
  const original = fetcher.getMockImplementation()!;
  let release: (() => void) | undefined;
  fetcher.mockImplementation(async (input, init) => {
    const response = await original(input, init);
    if (String(input).includes('scope=focused')) await new Promise<void>(resolve => { release = resolve; });
    return response;
  });
  render(<><Page bootstrap={bootstrap}/><Toast.Provider/></>);
  await screen.findByText('TEST_RESULT');
  fireEvent.click(screen.getByRole('button',{name:/重点关注/}));
  await waitFor(() => expect(release).toBeDefined());
  expect(document.getElementById('sum-net-profit')).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:'全店经营'}));
  await screen.findByText('TEST_RESULT');
  await act(async () => { release?.(); });
  expect(document.getElementById('sum-net-profit')).toHaveTextContent('-5.00');
});

it('does not issue a report without capabilities', () => {
  render(<Page bootstrap={{...bootstrap, pageCapabilities:undefined}}/>);
  expect(screen.getByRole('alert')).toHaveTextContent('刷新');
  expect(calls).toHaveLength(0);
});

it('stars a product then conditionally undoes that exact change', async () => {
  render(<><Page bootstrap={bootstrap}/><Toast.Provider/></>);
  fireEvent.click(await screen.findByRole('button',{name:'关注 TEST_RESULT'}));
  fireEvent.click(await screen.findByRole('button',{name:'撤销'}));
  await waitFor(()=>expect(calls.filter(c=>c.init?.method==='PATCH')).toHaveLength(2));
  const patches = calls.filter(c=>c.init?.method==='PATCH').map(c=>JSON.parse(String(c.init?.body)));
  expect(patches[1]).toEqual({removeSpuIds:['TEST_RESULT'],addSpuIds:[],undoIfUpdatedAt:'2026-12-14T10:01:00.123456Z'});
});
it('only writes the selection on explicit batch action', async () => {
  render(<><Page bootstrap={bootstrap}/><Toast.Provider/></>);
  fireEvent.click(await screen.findByRole('checkbox',{name:'导出选择 TEST_RESULT'}));
  expect(calls.filter(c=>c.init?.method==='PATCH')).toHaveLength(0);
  fireEvent.click(screen.getByRole('button',{name:'关注已选 1 个'}));
  await waitFor(()=>expect(calls.filter(c=>c.init?.method==='PATCH')).toHaveLength(1));
});
