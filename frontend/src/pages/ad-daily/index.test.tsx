import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import summaryContract from '../../../../tests/fixtures/ad_daily_summary.json';
import AdDaily from './index';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes({ viewportWidth: 2200 });
const row = { id: 7, seller_id: '900719925474099312345', shop_pk: null, shop_name: null, advertiser_id: 'TEST_ADV', campaign_id: 'TEST_CAMPAIGN', product_id: 'TEST_PRODUCT', product_title: null, endpoint: '/TEST/a?x=1&y=2', day: '2026-09-03', mixed_real_cost: '9999999999999999.9999', onsite_roi2_shopping_sku: 0, onsite_roi2_shopping_value: '0.0000', onsite_mixed_real_roi2_shopping: null, metrics_extra: { clicks: 0 }, created_at: '2026-09-03T00:00:00+00:00', updated_at: '2026-09-03T00:00:00+00:00' };
const payload = { items: [row], total: 1, limit: 50, offset: 0, summary: { row_count: 1, spend: row.mixed_real_cost, attributed_orders: 0, attributed_gmv: '0.0000', weighted_roi: null, currency: 'USD' } };
const options = { sellers: [{ seller_id: row.seller_id, shop_name: null, row_count: 1 }], advertisers: [{ seller_id: row.seller_id, advertiser_id: row.advertiser_id, row_count: 1 }], endpoints: [{ endpoint: row.endpoint, row_count: 1 }], min_day: row.day, max_day: row.day };
const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } });

const props: PageProps = { bootstrap: { rootPath: '/tts', pageId: 'ad-daily', navigation: [], releaseId: 'TEST' } };
async function chooseOption(label: string, option: string) {
  await userEvent.click(screen.getByRole('button', { name: (name) => name.includes(label) }));
  await userEvent.click(await screen.findByRole('option', { name: option }));
}
async function mount() { return render(<><AdDaily {...props} /><Toast.Provider /></>); }
function api(data: unknown = payload) {
  const fetcher = vi.fn(async (url: string) => json(url.endsWith('/options') ? options : data));
  vi.stubGlobal('fetch', fetcher); return fetcher;
}
afterEach(() => { toastQueue.clear(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers(); history.replaceState(null, '', '/'); });
it('renders the provider-verified summary contract', async () => {
  api({ ...payload, summary: summaryContract });
  await mount();
  const summary = await screen.findByRole('region', { name: '全部筛选结果汇总' });
  expect(summary).toHaveTextContent(summaryContract.spend);
  expect(summary).toHaveTextContent(summaryContract.attributed_gmv);
  expect(summary).toHaveTextContent(summaryContract.weighted_roi + '×');
});
it('shows campaign status and observation time independently of the selected historical date', async () => {
  api({ ...payload, items: [{ ...row, campaignStatus: {
    code: 'paused', label: '已暂停', detail: null, isStale: false,
    observedAt: '2026-11-29T06:10:00Z', receivedAt: '2026-11-29T06:11:00Z',
    rawPrimaryStatus: 'disable', rawStatus: 'campaign_disable', rawOptStatus: '1',
  } }] });
  await mount();
  expect(await screen.findByText('已暂停')).toBeVisible();
  const table = screen.getByRole('grid', { name: '广告日明细' });
  expect(within(table).getByText(row.day)).toBeVisible();
  expect(within(table).getByText('2026/11/29 13:10:00')).toHaveAttribute('datetime', '2026-11-29T06:10:00Z');
  expect(within(table).getByRole('columnheader', { name: '状态最后同步' })).toBeVisible();
  expect(screen.getByText(/与所选消耗日期无关/)).toBeVisible();
});
it('keeps the ad day and date bounds literal while displaying write times across Vietnam midnight', async () => {
  const created_at = '2026-09-03T16:59:59Z';
  const updated_at = '2026-09-04T01:00:00+08:00';
  history.replaceState(null, '', `/?day_from=${row.day}&day_to=${row.day}`);
  const fetcher = api({ ...payload, items: [{ ...row, created_at, updated_at }] });
  await mount();
  await screen.findByText('TEST_CAMPAIGN');
  const range = screen.getByLabelText('数据日期范围');
  expect(range).toHaveTextContent('越南时间（UTC+7）');
  expect(range).toHaveTextContent(`${row.day} — ${row.day}`);
  const params = new URL(fetcher.mock.calls.find(([url]) => !url.endsWith('/options'))![0], 'https://test.invalid').searchParams;
  expect(params.get('day_from')).toBe(row.day);
  expect(params.get('day_to')).toBe(row.day);
  const table = screen.getByRole('grid', { name: '广告日明细' });
  expect(within(table).getByText(row.day)).toBeVisible();
  expect(within(table).getByText('2026/09/04 00:00:00')).toHaveAttribute('datetime', updated_at);
  await userEvent.click(screen.getByRole('button', { name: '更多详情 TEST_CAMPAIGN' }));
  const details = screen.getByRole('region', { name: '记录详情 TEST_CAMPAIGN' });
  expect(within(details).getByText('2026/09/03 23:59:59')).toHaveAttribute('datetime', created_at);
  expect(within(details).getByText('2026/09/04 00:00:00')).toHaveAttribute('datetime', updated_at);
});
it('preserves every source decimal digit in React spend and server full-filter summary', async () => {
  api({ ...payload, summary: { ...payload.summary, row_count: 999, weighted_roi: '7.1234' } }); await mount();
  // 虚拟化表格的行在布局测量后才挂载，汇总先出现：等两处都渲染出来再断言数量。
  await waitFor(() => expect(screen.getAllByText('9,999,999,999,999,999.9999')).toHaveLength(2));
  const summary = screen.getByRole('region', { name: '全部筛选结果汇总' });
  expect(summary).toHaveTextContent('999'); expect(summary).toHaveTextContent('7.1234×'); expect(summary).toHaveTextContent('USD');
  expect(screen.getByRole('grid', { name: '广告日明细' })).toHaveTextContent('0.0000');
});
it('preserves URL filters, long external seller ID and both remote sort parameters under root path', async () => {
  history.replaceState(null, '', '/?seller_id=900719925474099312345&advertiser_id=TEST_ADV&endpoint=%2FTEST%2Fa%3Fx%3D1%26y%3D2&day_from=2026-09-01&day_to=2026-09-03&q=TEST_%25&sort=spend&order=asc&limit=25&offset=25');
  const fetcher = api({ ...payload, total: 100 }); await mount(); await screen.findByText('TEST_CAMPAIGN');
  const url = new URL(fetcher.mock.calls.find(([url]) => !url.endsWith('/options'))![0], 'https://test.invalid');
  expect(url.pathname).toBe('/tts/v2/reporting/ad-daily');
  for (const [key, value] of new URLSearchParams(location.search)) expect(url.searchParams.get(key)).toBe(value);
  expect(screen.getByRole('button', { name: (name) => name.includes('店铺（外部 Seller ID）') })).toHaveTextContent(row.seller_id);
});
it('exposes aria-sort only on the current sort column and moves it after a remote sort', async () => {
  const fetcher = api(); await mount(); await screen.findByText('TEST_CAMPAIGN');
  const table = screen.getByRole('grid', { name: '广告日明细' });
  const day = within(table).getByRole('columnheader', { name: /日期/ });
  const spend = within(table).getByRole('columnheader', { name: /消耗 USD/ });
  expect(day).toHaveAttribute('aria-sort', 'descending');
  expect(['none', null]).toContain(spend.getAttribute('aria-sort'));
  expect(within(table).queryAllByRole('columnheader').filter((header) => ['ascending', 'descending'].includes(header.getAttribute('aria-sort') ?? ''))).toHaveLength(1);

  await userEvent.click(screen.getByRole('columnheader', { name: '消耗 USD' }));
  await vi.waitFor(() => expect(fetcher.mock.calls.at(-1)![0]).toContain('sort=spend'));
  await vi.waitFor(() => expect(spend).toHaveAttribute('aria-sort', 'descending'));
  expect(['none', null]).toContain(within(table).getByRole('columnheader', { name: /日期/ }).getAttribute('aria-sort'));
  expect(spend).toHaveAttribute('aria-sort', 'descending');
  expect(within(table).queryAllByRole('columnheader').filter((header) => ['ascending', 'descending'].includes(header.getAttribute('aria-sort') ?? ''))).toHaveLength(1);
});
it.each(['日期', '店铺', '计划', '商品', '消耗 USD', '归因订单', '归因 GMV USD', '源 ROI', '最近更新'])('requests remote sort for %s without sorting or recomputing locally', async (label) => {
  const fetcher = api(); await mount(); await screen.findByText('TEST_CAMPAIGN');
  const key = ['day','shop','campaign','product','spend','orders','gmv','roi','updated_at'][['日期','店铺','计划','商品','消耗 USD','归因订单','归因 GMV USD','源 ROI','最近更新'].indexOf(label)];
  await userEvent.click(screen.getByRole('columnheader', { name: label }));
  await vi.waitFor(() => expect(fetcher.mock.calls.at(-1)![0]).toContain(`sort=${key}`));
  expect(new URL(fetcher.mock.calls.at(-1)![0], 'https://test.invalid').searchParams.get('offset')).toBe('0');
});
it('applies draft filters explicitly, resets offset and dependent advertiser, supports reset', async () => {
  const fetcher = api(); const user = userEvent.setup({ delay: null }); await mount(); await screen.findByText('TEST_CAMPAIGN');
  await chooseOption('店铺（外部 Seller ID）', `${row.seller_id} (1)`);
  await chooseOption('广告账户', `${row.advertiser_id} (1)`);
  await user.type(screen.getByLabelText('计划 / 商品 ID 搜索'), 'TEST_%');
  expect(fetcher).toHaveBeenCalledTimes(2);
  await user.click(screen.getByRole('button', { name: '应用筛选' }));
  await vi.waitFor(() => expect(location.search).toContain('seller_id=900719925474099312345'));
  expect(new URLSearchParams(location.search).get('q')).toBe('TEST_%');
  await user.click(screen.getByRole('button', { name: '重置筛选' }));
  await vi.waitFor(() => expect(new URLSearchParams(location.search).has('seller_id')).toBe(false));
});
it('re-reads unchanged ad filters on every apply without refetching options', async () => {
  const fetcher = api(); const user = userEvent.setup({ delay: null }); await mount(); await screen.findByText('TEST_CAMPAIGN');
  const reads = () => fetcher.mock.calls.filter(([url]) => !url.endsWith('/options'));
  expect(reads()).toHaveLength(1);
  await user.click(screen.getByRole('button', { name: '应用筛选' }));
  await vi.waitFor(() => expect(reads()).toHaveLength(2));
  await screen.findByText('TEST_CAMPAIGN');
  await user.click(screen.getByRole('button', { name: '应用筛选' }));
  await vi.waitFor(() => expect(reads()).toHaveLength(3));
  expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/options'))).toHaveLength(1);
});
it('rejects reversed dates without a request and preserves the draft', async () => {
  const fetcher = api(); await mount(); await screen.findByText('TEST_CAMPAIGN');
  fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2026-09-04' } });
  fireEvent.change(screen.getByLabelText('结束日期'), { target: { value: '2026-09-01' } });
  fireEvent.click(screen.getByRole('button', { name: '应用筛选' }));
  expect(await screen.findByText('开始日期不能晚于结束日期')).toBeVisible(); expect(fetcher).toHaveBeenCalledTimes(2);
});
it('pages remotely and preserves selected limit', async () => {
  const fetcher = api({ ...payload, total: 120 }); await mount(); await screen.findByText('TEST_CAMPAIGN');
  await userEvent.click(screen.getByRole('button', { name: '下一页' }));
  await vi.waitFor(() => expect(fetcher.mock.calls.at(-1)![0]).toContain('offset=50'));
  await screen.findByText('TEST_CAMPAIGN'); await userEvent.click(screen.getByRole('button', { name: '上一页' }));
  await vi.waitFor(() => expect(fetcher.mock.calls.at(-1)![0]).toContain('offset=0'));
});
it('shows readable detail metadata and safe extra metrics, copies original ID', async () => {
  const writeText = vi.fn().mockResolvedValue(undefined); Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
  api(); await mount(); await screen.findByText('TEST_CAMPAIGN');
  await userEvent.click(screen.getByRole('button', { name: '复制计划 ID TEST_CAMPAIGN' })); expect(writeText).toHaveBeenCalledWith('TEST_CAMPAIGN');
  await userEvent.click(screen.getByRole('button', { name: '更多详情 TEST_CAMPAIGN' }));
  const detail = screen.getByRole('region', { name: '记录详情 TEST_CAMPAIGN' }); expect(detail).toHaveTextContent(row.endpoint); expect(detail).toHaveTextContent('clicks'); expect(detail).toHaveTextContent('0');
});
it('distinguishes null from zero, empty results and malformed successes', async () => {
  api({ ...payload, items: [{ ...row, mixed_real_cost: null }] }); const view = await mount(); await screen.findByText('TEST_CAMPAIGN');
  expect(within(screen.getByRole('grid')).getAllByText('—').length).toBeGreaterThan(0); view.unmount();
  api({ ...payload, items: [], total: 0 }); const empty = await mount(); expect(await screen.findByText('暂无广告日数据')).toBeVisible(); empty.unmount();
  api({}); await mount(); expect(await screen.findByText(/数据格式不符合约定/)).toBeVisible();
});
it.each([401,403,429,500])('shows safe HTTP %s failure, manual retry only, never raw response detail', async (status) => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] });
  const fetcher = vi.fn(async () => new Response(JSON.stringify({ detail: 'TEST_SECRET' }), { status, headers: { 'Retry-After': '1' } })); vi.stubGlobal('fetch', fetcher);
  await mount(); await act(async () => { await Promise.resolve(); });
  expect(screen.getAllByRole('alert')).not.toHaveLength(0); expect(document.body).not.toHaveTextContent('TEST_SECRET');
  const count = fetcher.mock.calls.length;
  await act(async () => { await vi.advanceTimersByTimeAsync(999); });
  expect(screen.getByRole('button', { name: '刷新数据' })).toBeDisabled(); expect(fetcher).toHaveBeenCalledTimes(count);
  await act(async () => { await vi.advanceTimersByTimeAsync(2); });
  expect(screen.getByRole('button', { name: '刷新数据' })).toBeEnabled();
  expect(fetcher).toHaveBeenCalledTimes(count);
  fireEvent.click(screen.getByRole('button', { name: '刷新数据' }));
  await act(async () => { await Promise.resolve(); });
  expect(fetcher).toHaveBeenCalledTimes(count + 2);
});
it('honors the full Retry-After across refresh, sorts, and history changes without auto fetch', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] });
  const fetcher = vi.fn(async (url: string) => url.endsWith('/options') ? json(options) : new Response('{}', { status: 429, headers: { 'Retry-After': '86401' } }));
  vi.stubGlobal('fetch', fetcher); await mount();
  await act(async () => { await Promise.resolve(); });
  expect(screen.getByRole('button', { name: '刷新数据' })).toBeDisabled();
  const count = fetcher.mock.calls.length;
  await act(async () => { await vi.advanceTimersByTimeAsync(86_400_000); });
  expect(screen.getByRole('button', { name: '刷新数据' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '刷新数据' }));
  history.replaceState(null, '', '/?q=TEST_history'); fireEvent.popState(window);
  expect(fetcher).toHaveBeenCalledTimes(count);
  await act(async () => { await vi.advanceTimersByTimeAsync(1001); });
  expect(screen.getByRole('button', { name: '刷新数据' })).toBeEnabled(); expect(fetcher).toHaveBeenCalledTimes(count);
  fireEvent.click(screen.getByRole('button', { name: '刷新数据' }));
  await act(async () => { await Promise.resolve(); });
  expect(fetcher.mock.calls.filter(([url]) => !url.endsWith('/options')).at(-1)![0]).toContain('q=TEST_history');
});
it('ignores a stale response after history change and aborts the old GET', async () => {
  let release!: (response: Response) => void;
  const signals: AbortSignal[] = []; let calls = 0;
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/options')) return json(options);
    signals.push(init.signal as AbortSignal);
    if (++calls === 1) return new Promise<Response>((resolve) => { release = resolve; });
    return json({ ...payload, items: [{ ...row, campaign_id: 'TEST_FRESH' }] });
  });
  vi.stubGlobal('fetch', fetcher); await mount();
  history.replaceState(null, '', '/?q=TEST_FRESH'); fireEvent.popState(window);
  expect(await screen.findByText('TEST_FRESH')).toBeVisible(); expect(signals[0].aborted).toBe(true);
  await act(async () => { release(json(payload)); });
  expect(screen.queryByText('TEST_CAMPAIGN')).toBeNull(); expect(screen.getByLabelText('计划 / 商品 ID 搜索')).toHaveValue('TEST_FRESH');
});
it('recovers an obsolete offset using server total, never client totals', async () => {
  history.replaceState(null, '', '/?offset=200&limit=50'); const fetcher = api({ ...payload, total: 61 });
  await mount(); await screen.findByText('TEST_CAMPAIGN');
  expect(fetcher.mock.calls.filter(([url]) => !url.endsWith('/options')).map(([url]) => new URL(url, 'https://test.invalid').searchParams.get('offset'))).toEqual(['200', '50']);
  const pager = screen.getByRole('navigation', { name: '广告明细分页' });
  expect(within(pager).getByText('61 行')).toBeVisible();
  expect(within(pager).getByText('第 2 页 · 共 2 页')).toBeVisible();
});
it('omits product titles while keeping product IDs visible', async () => {
  const productTitle = 'TEST_不应展示的商品标题';
  api({ ...payload, items: [{ ...row, product_title: productTitle }] });
  await mount();
  const table = await screen.findByRole('grid', { name: '广告日明细' });
  expect(await within(table).findByText('TEST_PRODUCT')).toBeVisible();
  expect(within(table).queryByText(productTitle)).toBeNull();
});
it('keeps a failed copy selectable and reports explicit failure', async () => {
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: vi.fn().mockRejectedValue(new Error('TEST no clipboard')) } });
  api(); await mount(); await screen.findByText('TEST_CAMPAIGN');
  await userEvent.click(screen.getByRole('button', { name: '复制商品 ID TEST_PRODUCT' }));
  expect(await screen.findByText('复制失败')).toBeVisible(); expect(screen.getByText('请手动选择 ID')).toBeVisible(); expect(screen.getByText('TEST_PRODUCT')).toBeVisible();
});
it('keeps options errors separate from usable rows and retries options explicitly', async () => {
  let optionsCalls = 0;
  const fetcher = vi.fn(async (url: string) => url.endsWith('/options') && ++optionsCalls === 1 ? new Response('{}', { status: 403 }) : json(url.endsWith('/options') ? options : payload));
  vi.stubGlobal('fetch', fetcher); await mount(); expect(await screen.findByText('TEST_CAMPAIGN')).toBeVisible();
  expect(await screen.findByText(/筛选项：/)).toBeVisible();
  await userEvent.click(screen.getByRole('button', { name: '刷新数据' }));
  await vi.waitFor(() => expect(screen.queryByRole('alert')).toBeNull()); expect(optionsCalls).toBe(2);
});
it('does not leave refresh permanently loading if history cancels an outstanding read during an options cooldown', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] });
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url.endsWith('/options') ? new Response('{}', { status: 429, headers: { 'Retry-After': '3' } }) : new Promise<Response>(() => {})));
  const view = await mount(); await act(async () => { await Promise.resolve(); });
  history.replaceState(null, '', '/?q=TEST_PENDING'); fireEvent.popState(window);
  await act(async () => { await vi.advanceTimersByTimeAsync(3001); });
  expect(screen.getByRole('button', { name: '刷新数据' })).toBeEnabled(); view.unmount();
});
it('hides stale rows when history changes filter scope during the options cooldown', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] });
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url.endsWith('/options') ? new Response('{}', { status: 429, headers: { 'Retry-After': '3' } }) : json(payload)));
  await mount(); await act(async () => { await Promise.resolve(); });
  expect(screen.getByText('TEST_CAMPAIGN')).toBeVisible();
  history.replaceState(null, '', '/?q=TEST_OTHER'); fireEvent.popState(window);
  expect(screen.queryByText('TEST_CAMPAIGN')).toBeNull();
});
it('sends chosen endpoint, dates, and page size only on explicit apply', async () => {
  const fetcher = api(); const user = userEvent.setup({ delay: null }); await mount(); await screen.findByText('TEST_CAMPAIGN');
  await chooseOption('数据接口', `${row.endpoint} (1)`);
  await chooseOption('每页行数', '100 条 / 页');
  fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2026-09-01' } });
  fireEvent.change(screen.getByLabelText('结束日期'), { target: { value: '2026-09-03' } });
  expect(fetcher).toHaveBeenCalledTimes(2);
  await user.click(screen.getByRole('button', { name: '应用筛选' }));
  await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(3));
  const params = new URL(fetcher.mock.calls.at(-1)![0], 'https://test.invalid').searchParams;
  expect(params.get('endpoint')).toBe(row.endpoint); expect(params.get('limit')).toBe('100'); expect(params.get('day_from')).toBe('2026-09-01'); expect(params.get('day_to')).toBe('2026-09-03');
});
it('toggles sort direction remotely and supports keyboard detail activation', async () => {
  const fetcher = api(); const user = userEvent.setup({ delay: null }); await mount(); await screen.findByText('TEST_CAMPAIGN');
  await user.click(screen.getByRole('columnheader', { name: '消耗 USD' }));
  await vi.waitFor(() => expect(fetcher.mock.calls.at(-1)![0]).toContain('order=desc'));
  await screen.findByText('TEST_CAMPAIGN'); await user.click(screen.getByRole('columnheader', { name: '消耗 USD' }));
  await vi.waitFor(() => expect(fetcher.mock.calls.at(-1)![0]).toContain('order=asc'));
  const trigger = await screen.findByRole('button', { name: '更多详情 TEST_CAMPAIGN' }); trigger.focus(); await user.keyboard('{Enter}');
  expect(trigger).toHaveAttribute('aria-expanded', 'true'); expect(screen.getByRole('region', { name: '记录详情 TEST_CAMPAIGN' })).toBeVisible();
  expect(screen.getByRole('heading', { name: '记录详情 TEST_CAMPAIGN' })).toHaveFocus();
  await user.keyboard('{Escape}'); expect(screen.queryByRole('region', { name: '记录详情 TEST_CAMPAIGN' })).toBeNull(); expect(trigger).toHaveFocus();
});
it.each([
  ['9007199254740993', '9223372036854775807'],
  ['7', '9223372036854775807'],
])('renders backend BIGINT row %s with exact internal shop PK from raw JSON', async (id, shopPk) => {
  // These are raw integer tokens, never JSON.stringify of an already-rounded Number.
  const raw = `{
    "items": [{"id":${id},"seller_id":"900719925474099312345","shop_pk":${shopPk},"shop_name":null,
      "advertiser_id":"TEST_ADV","campaign_id":"TEST_BIGINT","product_id":"TEST_PRODUCT","product_title":null,
      "endpoint":"/TEST/ad","day":"2026-09-03","mixed_real_cost":"9999999999999999.9999",
      "onsite_roi2_shopping_sku":0,"onsite_roi2_shopping_value":"0.0000","onsite_mixed_real_roi2_shopping":null,
      "metrics_extra":{"clicks":0},"created_at":null,"updated_at":null}],
    "total":1,"limit":50,"offset":0,
    "summary":{"row_count":1,"spend":"9999999999999999.9999","attributed_orders":0,"attributed_gmv":"0.0000","weighted_roi":null,"currency":"USD"}
  }`;
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url.endsWith('/options') ? json(options) : new Response(raw, { headers: { 'Content-Type': 'application/json' } })));
  await mount(); expect(await screen.findByText('TEST_BIGINT')).toBeVisible();
  expect(screen.queryByRole('alert')).toBeNull();
  expect(screen.getAllByText('9,999,999,999,999,999.9999')).toHaveLength(2);
  await userEvent.click(screen.getByRole('button', { name: '更多详情 TEST_BIGINT' }));
  const detail = screen.getByRole('region', { name: '记录详情 TEST_BIGINT' });
  expect(within(detail).getByText(id, { exact: true })).toBeVisible();
  expect(detail).toHaveAttribute('id', `ad-detail-${id}`);
});

it('只挂载可视窗口内的广告日明细行并暴露总行数', async () => {
  const items = Array.from({ length: 60 }, (_, index) => ({ ...row, id: 1000 + index, campaign_id: `TEST_CAMPAIGN_${index}` }));
  api({ ...payload, items, total: items.length, limit: 200 });
  await mount();
  const grid = await screen.findByRole('grid', { name: '广告日明细' });
  expect(grid).toHaveAttribute('aria-rowcount', '61');
  expect(within(grid).getAllByRole('row').length).toBeLessThan(items.length);
  expect(within(grid).getByText('TEST_CAMPAIGN_0')).toBeVisible();
  expect(within(grid).queryByText('TEST_CAMPAIGN_59')).toBeNull();
});

// 虚拟化表格按 1fr 均分列宽；时间戳与状态徽标不换行，必须给这些列留出最小宽度，
// 否则内容会溢出到相邻单元格。
function columnWidth(table: HTMLElement, name: string) {
  const header = within(table).getByRole('columnheader', { name });
  const wrapper = header.closest('[role="presentation"]') as HTMLElement | null;
  return Number.parseFloat(wrapper?.style.width ?? '0');
}
it('给不换行的时间戳列与状态列留出最小宽度', async () => {
  api({ ...payload, items: [{ ...row, campaignStatus: {
    code: 'paused', label: '已暂停', detail: null, isStale: true,
    observedAt: '2026-11-29T06:10:00Z', receivedAt: '2026-11-29T06:11:00Z',
    rawPrimaryStatus: 'disable', rawStatus: 'campaign_disable', rawOptStatus: '1',
  } }] });
  await mount();
  const table = await screen.findByRole('grid', { name: '广告日明细' });
  await within(table).findByText('上次：已暂停');
  expect(columnWidth(table, '日期')).toBeGreaterThanOrEqual(120);
  expect(columnWidth(table, '店铺')).toBeGreaterThanOrEqual(236);
  expect(columnWidth(table, '计划')).toBeGreaterThanOrEqual(228);
  expect(columnWidth(table, '商品')).toBeGreaterThanOrEqual(252);
  expect(columnWidth(table, '最近更新')).toBeGreaterThanOrEqual(180);
  expect(columnWidth(table, '状态最后同步')).toBeGreaterThanOrEqual(180);
  expect(columnWidth(table, '当前计划状态')).toBeGreaterThanOrEqual(156);
  expect(columnWidth(table, '详情')).toBeGreaterThanOrEqual(88);
});
