import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { Toast, toastQueue } from '@heroui/react';
import ShopComparison from './ShopComparison';
import type { ComparisonRow, Values } from './comparison';

vi.mock('./ComparisonCharts', () => ({ default: ({ row, metric }: { row: ComparisonRow; metric: string }) =>
  <div data-comparison-charts><output>{row.name + '/' + metric}</output></div> }));
afterEach(() => { toastQueue.clear(); vi.unstubAllGlobals(); });
it('shows comparison placeholders on entry and period changes, and ends them on failure and empty retry', async () => {
  let finish!: (response: Response) => void;
  vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(resolve => { finish = resolve; })));
  render(<><ShopComparison rootPath="/tts" /><Toast.Provider /></>);
  const skeleton = () => document.querySelector('[data-comparison-skeleton]');
  expect(skeleton()).toBeVisible();
  expect(skeleton()?.parentElement).toHaveAttribute('aria-busy', 'true');
  expect(screen.getByRole('heading', { name: '店铺经营对比' })).toBeVisible();
  expect(screen.getByRole('button', { name: '最近一个月' })).toBeEnabled();
  await act(async () => { finish(new Response(JSON.stringify({ rows: [] }))); });
  expect(screen.getByText('当前没有可展示的店铺')).toBeVisible();
  expect(skeleton()).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '最近一个月' }));
  expect(skeleton()).toBeVisible();
  expect(screen.queryByText('当前没有可展示的店铺')).toBeNull();
  await act(async () => { finish(new Response('{}', { status: 500 })); });
  expect(await screen.findByText('店铺对比读取失败')).toBeVisible();
  expect(skeleton()).toBeVisible();
  expect(skeleton()?.parentElement).toHaveAttribute('aria-busy', 'false');
  expect(skeleton()?.querySelector('.skeleton--shimmer')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '重新读取' }));
  expect(skeleton()).toBeVisible();
  await act(async () => { finish(new Response(JSON.stringify({ rows: [] }))); });
  expect(screen.getByText('当前没有可展示的店铺')).toBeVisible();
  expect(skeleton()).toBeNull();
});

it('retains a static skeleton and a useful network error until the user retries', async () => {
  const fetchMock = vi.fn()
    .mockRejectedValueOnce(new TypeError('Failed to fetch'))
    .mockResolvedValue(new Response(JSON.stringify({ rows: [] })));
  vi.stubGlobal('fetch', fetchMock);
  render(<><ShopComparison rootPath="/tts" /><Toast.Provider /></>);
  expect(await screen.findByText('网络已断开，请检查网络后重试')).toBeVisible();
  const skeleton = document.querySelector('[data-comparison-skeleton]');
  expect(skeleton).toBeVisible();
  expect(skeleton?.querySelector('.skeleton--shimmer')).toBeNull();
  expect(fetchMock).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: '重新读取' }));
  expect(await screen.findByText('当前没有可展示的店铺')).toBeVisible();
  expect(document.querySelector('[data-comparison-skeleton]')).toBeNull();
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

it('ends a stalled all-time read after the shared deadline and ignores a late response', async () => {
  vi.useFakeTimers();
  let finish!: (response: Response) => void;
  const fetchMock = vi.fn(() => new Promise<Response>(resolve => { finish = resolve; }));
  vi.stubGlobal('fetch', fetchMock);
  const { unmount } = render(<><ShopComparison rootPath="/tts" /><Toast.Provider /></>);
  try {
    fireEvent.click(screen.getByRole('button', { name: '全部时间' }));
    await act(async () => { await vi.advanceTimersByTimeAsync(30_001); });
    expect(screen.getByText('等待超时，请稍后重试')).toBeVisible();
    expect(document.querySelector('[data-comparison-skeleton]')?.parentElement).toHaveAttribute('aria-busy', 'false');
    expect(document.querySelector('[data-comparison-skeleton] .skeleton--shimmer')).toBeNull();
    await act(async () => { finish(new Response(JSON.stringify({ rows: [] }))); });
    expect(screen.queryByText('当前没有可展示的店铺')).toBeNull();
    expect(document.querySelector('[data-comparison-skeleton]')).toBeVisible();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  } finally {
    unmount();
    vi.useRealTimers();
  }
});

it('selects comparisons and clears them on blank areas without refetching', async () => {
  const current: Values = { gmv: '100', orders: '5', adRoi: '3', breakeven: null, ads: '10',
    procurement: '40', cost: '50', profit: '-5', forecast: null };
  const base = { current, previous: { ...current, gmv: '75' }, defaultPriceLines: 0, previousDefaultPriceLines: 1,
    missingSales: 0, previousMissingSales: 0, unlinkedLines: 0, previousUnlinkedLines: 0, days: [], previousDays: [] };
  const fetchMock = vi.fn(async (_url: string) => new Response(JSON.stringify({ rangeLabel: 'TEST 范围', defaultPurchaseUnitCost: '40', rows: [
    { ...base, name: '全部店铺', shopPk: null }, { ...base, name: '3店-TEST', shopPk: 7 },
  ] })));
  vi.stubGlobal('fetch', fetchMock);
  render(<ShopComparison rootPath="/tts" />);
  await screen.findByRole('rowheader', { name: '全部店铺' });
  const table = screen.getByRole('table');
  expect(within(table).queryAllByRole('button', { pressed: true })).toHaveLength(0);
  expect(table.querySelectorAll('small')).toHaveLength(0);
  expect(screen.queryByText(/TEST 范围|金额单位/)).not.toBeInTheDocument();
  expect(screen.getByText(/上期 1 条明细按 40 元\/件估算采购成本/)).toBeVisible();
  expect(screen.getByRole('button', { name: '全部店铺 采购成本' })).toHaveTextContent('40');
  fireEvent.click(screen.getByRole('button', { name: '3店-TEST GMV' }));
  expect(screen.getByText('3店-TEST/gmv')).toBeVisible();
  expect(screen.getAllByText('+25')).toHaveLength(2);
  fireEvent.click(screen.getByRole('button', { name: '净利' }));
  expect(screen.getByText('3店-TEST/profit')).toBeVisible();
  expect(screen.getByRole('button', { name: '3店-TEST 净利' })).toHaveAttribute('aria-pressed', 'true');
  fireEvent.click(screen.getByRole('button', { name: '预测净利' }));
  expect(screen.getByText('3店-TEST/forecast')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '全部店铺 预测净利' }));
  expect(screen.getByText('全部店铺/forecast')).toBeVisible();
  fireEvent.click(screen.getByText('全部店铺/forecast'));
  expect(screen.getByText('全部店铺/forecast')).toBeVisible();
  expect(fetchMock).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('heading', { name: '店铺经营对比' }));
  expect(within(table).queryAllByRole('button', { pressed: true })).toHaveLength(0);
  expect(table.querySelectorAll('small')).toHaveLength(0);
  expect(screen.getByText('全部店铺/profit')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'GMV' }));
  expect(screen.getAllByText('+25')).toHaveLength(2);
  fireEvent.click(screen.getByRole('rowheader', { name: '3店-TEST' }));
  expect(within(table).queryAllByRole('button', { pressed: true })).toHaveLength(0);
  expect(table.querySelectorAll('small')).toHaveLength(0);
  fireEvent.click(screen.getByRole('button', { name: '3店-TEST GMV' }));
  fireEvent.click(document.body);
  expect(within(table).queryAllByRole('button', { pressed: true })).toHaveLength(0);
  expect(table.querySelectorAll('small')).toHaveLength(0);
  fireEvent.click(screen.getByRole('button', { name: '3店-TEST GMV' }));
  expect(fetchMock).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: '全部时间' }));
  await waitFor(() => expect(fetchMock.mock.calls.at(-1)?.[0]).toContain('period=all'));
  expect(screen.queryByText('+25')).toBeNull();
});

it('applies a custom range only on 查询 and hands the window back to the presets', async () => {
  const fetchMock = vi.fn(async (_url: string) => new Response(JSON.stringify({ rows: [] })));
  vi.stubGlobal('fetch', fetchMock);
  render(<><ShopComparison rootPath="/tts" /><Toast.Provider /></>);
  await screen.findByText('当前没有可展示的店铺');
  expect(fetchMock.mock.calls[0]?.[0]).toContain('period=week');

  // 改日期只是草稿，不发请求。
  fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2026-09-01' } });
  fireEvent.change(screen.getByLabelText('结束日期'), { target: { value: '2026-09-02' } });
  expect(fetchMock).toHaveBeenCalledTimes(1);

  fireEvent.click(screen.getByRole('button', { name: '查询' }));
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
  const customUrl = fetchMock.mock.calls.at(-1)?.[0] ?? '';
  expect(customUrl).toContain('start_date=2026-09-01');
  expect(customUrl).toContain('end_date=2026-09-02');
  expect(customUrl).not.toContain('period=');
  expect(screen.getByRole('button', { name: '最近 7 日' })).toHaveAttribute('aria-pressed', 'false');

  // 起止倒置：提示、保留输入、不发请求。
  fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2026-09-10' } });
  fireEvent.click(screen.getByRole('button', { name: '查询' }));
  expect(await screen.findByText('开始日期不能晚于结束日期')).toBeVisible();
  expect(fetchMock).toHaveBeenCalledTimes(2);
  expect(screen.getByLabelText('开始日期')).toHaveValue('2026-09-10');

  // 只填一端同样不提交。
  fireEvent.change(screen.getByLabelText('结束日期'), { target: { value: '' } });
  fireEvent.click(screen.getByRole('button', { name: '查询' }));
  expect(await screen.findByText('请选择开始日期和结束日期')).toBeVisible();
  expect(fetchMock).toHaveBeenCalledTimes(2);

  // 点预设即回到周期查询，并清空自选输入。
  fireEvent.click(screen.getByRole('button', { name: '全部时间' }));
  await waitFor(() => expect(fetchMock.mock.calls.at(-1)?.[0]).toContain('period=all'));
  expect(screen.getByLabelText('开始日期')).toHaveValue('');
  expect(screen.getByLabelText('结束日期')).toHaveValue('');
});
