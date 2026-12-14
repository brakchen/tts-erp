import userEvent from '@testing-library/user-event';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { Toast, toastQueue } from '@heroui/react';
import ShopComparison from './ShopComparison';
import type { Period, Values } from './comparison';

afterEach(() => { toastQueue.clear(); vi.unstubAllGlobals(); });

function renderComparison(props: { period?: Period; range?: { start: string; end: string } | null; shopPk?: number | null; refresh?: number } = {}) {
  const view = render(<>
    <ShopComparison rootPath="/tts" period={props.period ?? 'week'} range={props.range ?? null} shopPk={props.shopPk ?? null} refresh={props.refresh ?? 0} />
    <Toast.Provider />
  </>);
  return {
    ...view,
    rerenderComparison: (next: typeof props) => view.rerender(<>
      <ShopComparison rootPath="/tts" period={next.period ?? 'week'} range={next.range ?? null} shopPk={next.shopPk ?? null} refresh={next.refresh ?? 0} />
      <Toast.Provider />
    </>),
  };
}

it('shows comparison placeholders on entry and period changes, and ends them on failure and empty retry', async () => {
  let finish!: (response: Response) => void;
  vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(resolve => { finish = resolve; })));
  const { rerenderComparison } = renderComparison();
  const skeleton = () => document.querySelector('[data-comparison-skeleton]');
  expect(skeleton()).toBeVisible();
  expect(skeleton()?.parentElement).toHaveAttribute('aria-busy', 'true');
  expect(screen.getByRole('heading', { name: '店铺经营对比' })).toBeVisible();
  await act(async () => { finish(new Response(JSON.stringify({ rows: [] }))); });
  expect(screen.getByText('当前没有可展示的店铺')).toBeVisible();
  expect(skeleton()).toBeNull();
  rerenderComparison({ period: 'month' });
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
  renderComparison();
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
  const fetchMock = vi.fn((_url: string) => new Promise<Response>(resolve => { finish = resolve; }));
  vi.stubGlobal('fetch', fetchMock);
  const { unmount } = renderComparison({ period: 'all' });
  try {
    expect(fetchMock.mock.calls[0]?.[0]).toContain('period=all');
    await act(async () => { await vi.advanceTimersByTimeAsync(30_001); });
    expect(screen.getByText('等待超时，请稍后重试')).toBeVisible();
    expect(document.querySelector('[data-comparison-skeleton]')?.parentElement).toHaveAttribute('aria-busy', 'false');
    expect(document.querySelector('[data-comparison-skeleton] .skeleton--shimmer')).toBeNull();
    await act(async () => { finish(new Response(JSON.stringify({ rows: [] }))); });
    expect(screen.queryByText('当前没有可展示的店铺')).toBeNull();
    expect(document.querySelector('[data-comparison-skeleton]')).toBeVisible();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  } finally {
    unmount();
    vi.useRealTimers();
  }
});

const current: Values = { gmv: '100', orders: '5', adRoi: '3', breakeven: null, ads: '10',
  procurement: '40', cost: '50', profit: '-5', forecast: null };
const base = { current, defaultPriceLines: 1, missingSales: 0, unlinkedLines: 0, missingLossQuantities: 0, days: [] };
const matrix = { rangeLabel: 'TEST 范围', defaultPurchaseUnitCost: '40', rows: [
  { ...base, name: '全部店铺', shopPk: null },
  { ...base, name: '3店-TEST', shopPk: 7, missingSales: 1,
    current: { ...current, gmv: null, breakeven: null, profit: null, forecast: null } },
  { ...base, name: '5店-TEST', shopPk: 9, current: { ...current, forecast: '127.25' } },
] };

it('renders a read-only table without selection, deltas or extra requests', async () => {
  const fetchMock = vi.fn(async (_url: string) => new Response(JSON.stringify(matrix)));
  vi.stubGlobal('fetch', fetchMock);
  renderComparison();
  await screen.findByRole('rowheader', { name: '全部店铺' });
  const table = screen.getByRole('table');
  // 纯展示：表头和单元格都不是按钮，也不渲染较上期差额。
  expect(within(table).queryAllByRole('button')).toHaveLength(1);
  expect(table.querySelectorAll('small')).toHaveLength(0);
  expect(within(table).getAllByRole('columnheader')).toHaveLength(10);
  expect(screen.queryByText(/TEST 范围|金额单位/)).not.toBeInTheDocument();
  // 负值标红，缺值显示 —。
  const allRow = within(table).getByRole('row', { name: /全部店铺/ });
  expect(within(allRow).getByText('-5')).toHaveClass('text-danger');
  const forecast = within(table).getByRole('columnheader', { name: '预测净利' });
  expect(screen.queryByText(/订单创建日/)).toBeNull();
  const user = userEvent.setup();
  await user.hover(document.body);
  await user.hover(within(forecast).getByRole('button'));
  expect(await screen.findByRole('tooltip')).toHaveTextContent(/订单创建日.*已结算实际利润.*广告费/);
  expect(within(allRow).getAllByRole('cell').at(-1)).toHaveTextContent('—');
  const modelShop = within(table).getByRole('row', { name: /5店-TEST/ });
  expect(within(modelShop).getAllByRole('cell').at(-1)).toHaveTextContent('127.25');
  const shopRow = within(table).getByRole('row', { name: /3店-TEST/ });
  expect(within(shopRow).getAllByText('—')).toHaveLength(4);
  // 缺失提示按店铺逐行列出；估算采购成本的提示行已移除。
  expect(screen.queryByText(/估算采购成本/)).toBeNull();
  expect(screen.getByText('3店-TEST：本期有 1 条明细缺少销售单价或件数，受影响的指标显示为 —。')).toBeVisible();
  // 表格下方不渲染任何对比图表；点单元格不再发请求。
  expect(document.querySelector('[data-comparison-charts]')).toBeNull();
  fireEvent.click(within(shopRow).getByText('5'));
  fireEvent.click(screen.getByRole('heading', { name: '店铺经营对比' }));
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(fetchMock.mock.calls[0]?.[0]).toContain('period=week');
});

it('shows server coverage including cancellations and keeps a partially valued profit visible', async () => {
  const rows = [
    { ...matrix.rows[2], forecast_quality: { total_count: 8, covered_count: 5, estimated_count: 2, missing_count: 1, coverage_rate: '0.6250' } },
    { ...matrix.rows[1], forecast_quality: { total_count: 1, covered_count: 0, estimated_count: 0, missing_count: 1, coverage_rate: '0' } },
  ];
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ rows }))));
  renderComparison();
  const table = await screen.findByRole('table');
  const partial = within(table).getByRole('row', { name: /5店-TEST/ });
  expect(within(partial).getByText('127.25')).toBeVisible();
  expect(within(partial).getByText('覆盖 62.50% · 补估 2 单')).toBeVisible();
  expect(within(partial).getByText('部分汇总 · 1 单未计入')).toBeVisible();
  await userEvent.click(within(partial).getByRole('button', { name: '127.25' }));
  expect(await screen.findByRole('dialog')).toHaveTextContent('5/8 单，含取消');
  await userEvent.click(screen.getByRole('button', { name: '关闭说明' }));
  expect(within(table).getByText('无法估值 · 1 单未计入')).toBeVisible();
});

it('requests the custom range instead of the preset when range is set', async () => {
  const fetchMock = vi.fn(async (_url: string) => new Response(JSON.stringify({ rows: [] })));
  vi.stubGlobal('fetch', fetchMock);
  renderComparison({ range: { start: '2026-09-01', end: '2026-09-02' } });
  await screen.findByText('当前没有可展示的店铺');
  const url = fetchMock.mock.calls[0]?.[0] ?? '';
  expect(url).toContain('start_date=2026-09-01');
  expect(url).toContain('end_date=2026-09-02');
  expect(url).not.toContain('period=');
});

it('keeps only the total row and the selected shop row when a shop filter is set', async () => {
  const fetchMock = vi.fn(async (_url: string) => new Response(JSON.stringify(matrix)));
  vi.stubGlobal('fetch', fetchMock);
  renderComparison({ shopPk: 7 });
  await screen.findByRole('rowheader', { name: '全部店铺' });
  expect(screen.getByRole('rowheader', { name: '3店-TEST' })).toBeVisible();
  expect(screen.queryByRole('rowheader', { name: '5店-TEST' })).toBeNull();
  // 提示也只覆盖可见店铺。
  expect(screen.getByText(/3店-TEST：本期有 1 条明细/)).toBeVisible();
  expect(screen.queryByText(/5店-TEST/)).toBeNull();
});
