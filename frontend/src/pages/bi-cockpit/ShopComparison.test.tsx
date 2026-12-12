import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { Toast, toastQueue } from '@heroui/react';
import ShopComparison from './ShopComparison';
import type { Values } from './comparison';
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

it('renders a read-only table without selection, deltas or extra requests', async () => {
  const current: Values = { gmv: '100', orders: '5', adRoi: '3', breakeven: null, ads: '10',
    procurement: '40', cost: '50', profit: '-5', forecast: null };
  const base = { current, defaultPriceLines: 1, missingSales: 0, unlinkedLines: 0, missingLossQuantities: 0, days: [] };
  const fetchMock = vi.fn(async (_url: string) => new Response(JSON.stringify({ rangeLabel: 'TEST 范围', defaultPurchaseUnitCost: '40', rows: [
    { ...base, name: '全部店铺', shopPk: null },
    { ...base, name: '3店-TEST', shopPk: 7, missingSales: 1,
      current: { ...current, gmv: null, breakeven: null, profit: null, forecast: null } },
  ] })));
  vi.stubGlobal('fetch', fetchMock);
  render(<ShopComparison rootPath="/tts" />);
  await screen.findByRole('rowheader', { name: '全部店铺' });
  const table = screen.getByRole('table');
  // 纯展示：表头和单元格都不是按钮，也不渲染较上期差额。
  expect(within(table).queryAllByRole('button')).toHaveLength(0);
  expect(table.querySelectorAll('small')).toHaveLength(0);
  expect(within(table).getAllByRole('columnheader')).toHaveLength(10);
  expect(screen.queryByText(/TEST 范围|金额单位/)).not.toBeInTheDocument();
  // 负值标红，缺值显示 —。
  const allRow = within(table).getByRole('row', { name: /全部店铺/ });
  expect(within(allRow).getByText('-5')).toHaveClass('text-danger');
  const shopRow = within(table).getByRole('row', { name: /3店-TEST/ });
  expect(within(shopRow).getAllByText('—')).toHaveLength(4);
  // 估算与缺失提示按店铺逐行列出，不再依赖选中店铺。
  expect(screen.getByText('全部店铺 · 本期 1 条明细按 40 元/件估算采购成本。')).toBeVisible();
  expect(screen.getByText('3店-TEST · 本期 1 条明细按 40 元/件估算采购成本。')).toBeVisible();
  expect(screen.getByText('3店-TEST：本期有 1 条明细缺少销售单价或件数，受影响的指标显示为 —。')).toBeVisible();
  // 表格下方不渲染任何对比图表；点单元格不再发请求。
  expect(document.querySelector('[data-comparison-charts]')).toBeNull();
  fireEvent.click(within(shopRow).getByText('5'));
  fireEvent.click(screen.getByRole('heading', { name: '店铺经营对比' }));
  expect(fetchMock).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: '全部时间' }));
  await waitFor(() => expect(fetchMock.mock.calls.at(-1)?.[0]).toContain('period=all'));
});

it('applies a custom range only on 查询 and hands the window back to the presets', async () => {
  const fetchMock = vi.fn(async (_url: string) => new Response(JSON.stringify({ rows: [] })));
  vi.stubGlobal('fetch', fetchMock);
  render(<><ShopComparison rootPath="/tts" /><Toast.Provider /></>);
  await screen.findByText('当前没有可展示的店铺');
  expect(fetchMock.mock.calls[0]?.[0]).toContain('period=week');

  // 改日期只是草稿，不发请求。
  fireEvent.change(screen.getByLabelText('自选开始日期'), { target: { value: '2026-09-01' } });
  fireEvent.change(screen.getByLabelText('自选结束日期'), { target: { value: '2026-09-02' } });
  expect(fetchMock).toHaveBeenCalledTimes(1);

  fireEvent.click(screen.getByRole('button', { name: '查询自选时间' }));
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
  const customUrl = fetchMock.mock.calls.at(-1)?.[0] ?? '';
  expect(customUrl).toContain('start_date=2026-09-01');
  expect(customUrl).toContain('end_date=2026-09-02');
  expect(customUrl).not.toContain('period=');
  expect(screen.getByRole('button', { name: '最近 7 日' })).toHaveAttribute('aria-pressed', 'false');

  // 起止倒置：提示、保留输入、不发请求。
  fireEvent.change(screen.getByLabelText('自选开始日期'), { target: { value: '2026-09-10' } });
  fireEvent.click(screen.getByRole('button', { name: '查询自选时间' }));
  expect(await screen.findByText('开始日期不能晚于结束日期')).toBeVisible();
  expect(fetchMock).toHaveBeenCalledTimes(2);
  expect(screen.getByLabelText('自选开始日期')).toHaveValue('2026-09-10');

  // 只填一端同样不提交。
  fireEvent.change(screen.getByLabelText('自选结束日期'), { target: { value: '' } });
  fireEvent.click(screen.getByRole('button', { name: '查询自选时间' }));
  expect(await screen.findByText('请选择开始日期和结束日期')).toBeVisible();
  expect(fetchMock).toHaveBeenCalledTimes(2);

  // 点预设即回到周期查询，并清空自选输入。
  fireEvent.click(screen.getByRole('button', { name: '全部时间' }));
  await waitFor(() => expect(fetchMock.mock.calls.at(-1)?.[0]).toContain('period=all'));
  expect(screen.getByLabelText('自选开始日期')).toHaveValue('');
  expect(screen.getByLabelText('自选结束日期')).toHaveValue('');
});
