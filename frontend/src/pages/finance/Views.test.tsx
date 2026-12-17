import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { chartColors } from '../../shared/chart-theme';
import { dateTime, day } from './api';
import type { Trend } from './contracts';
import {
  buildTrendOption,
  TREND_GRID,
  TREND_GRID_ZOOM,
  TREND_SERIES,
  trendName,
  ZOOM_DAYS,
} from './trend-option';
import { DailyTrend, Grid } from './Views';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();

type ChartProps = {
  option: unknown;
  onEvents?: Record<string, (params: unknown) => void>;
};

const probe = vi.hoisted(() => ({ props: undefined as ChartProps | undefined }));

vi.mock('echarts-for-react/lib/core', () => ({
  default: (props: ChartProps) => {
    probe.props = props;
    return null;
  },
}));
vi.mock('echarts/core', () => ({ use: vi.fn(), format: { encodeHTML: (value: string) => value } }));
vi.mock('echarts/charts', () => ({ BarChart: {} }));
vi.mock('echarts/components', () => ({
  DataZoomComponent: {},
  GridComponent: {},
  LegendComponent: {},
  TooltipComponent: {},
}));
vi.mock('echarts/renderers', () => ({ CanvasRenderer: {} }));

type TrendOptionShape = {
  grid: { left: number; right: number; top: number; bottom: number; containLabel: boolean };
  xAxis: { data: string[]; axisLabel: { hideOverlap?: boolean } };
  yAxis: { max?: number };
  legend: { data: string[]; selectedMode: boolean };
  tooltip: { formatter: (params: { name: string; seriesName: string; marker: string }[]) => string };
  series: {
    name: string;
    type: string;
    barMinHeight: number;
    data: (number | null | { value: number; itemStyle: { color: string } })[];
  }[];
  dataZoom: { type?: string; xAxisIndex?: number; disabled?: boolean; show?: boolean }[];
};

afterEach(() => {
  probe.props = undefined;
});

const records = (count: number) =>
  Array.from({ length: count }, (_, i) => ({
    day: '2026-12-' + String(10 + i).padStart(2, '0'),
    totals: { paidCount: i ? 1 : 0, paidAmount: i ? '12' : null, billCount: 1, billedAmount: '9' },
  })) as Trend[];

it('shows payout seconds in Vietnam time and keeps daily dates separate', () => {
  const paidAt = '2026-12-15T17:03:09Z';
  expect(dateTime(paidAt)).toBe('2026-12-16 00:03:09');
  expect(day(paidAt)).toBe('2026-12-16');
  expect(dateTime(null)).toBe('—');
});

it('switches payout sort fields and restores default ordering', () => {
  const update = vi.fn();
  const table = (query: Record<string, string>) => (
    <Grid titles="打款号|差额" rows={ [['TEST_1', '0']] } rowKeys={['TEST_1']} sorting={{ query, update }} />
  );
  const { rerender } = render(table({}));
  for (const [sort, direction] of [['absDelta', 'desc'], ['absDelta', 'asc'], ['', '']]) {
    fireEvent.click(screen.getByRole('button', { name: /^绝对差额/ }));
    expect(update).toHaveBeenLastCalledWith({ sort, direction });
    rerender(table({ sort, direction }));
  }
  fireEvent.click(screen.getByRole('button', { name: /^差额/ }));
  expect(update).toHaveBeenLastCalledWith({ sort: 'delta', direction: 'desc' });
});

it('draws grouped bars for every recorded day and opens the right list from a bar', () => {
  const go = vi.fn();
  const rows = records(10);
  rows[2].totals.paidAmount = null;
  render(<DailyTrend records={rows} all go={go} />);
  const option = probe.props?.option as unknown as TrendOptionShape;
  expect(option.xAxis.data).toEqual(rows.map((row) => row.day));
  expect(option.legend).toMatchObject({ data: TREND_SERIES.map(trendName), selectedMode: true });
  expect(option.series).toHaveLength(2);
  expect(option.series[0]).toMatchObject({
    name: '账单结算额（出账日）',
    type: 'bar',
    barMinHeight: 4,
    data: Array(10).fill(9),
  });
  expect(option.series[1].name).toBe('平台已打款（付款日）');
  expect(option.series[1].data[0]).toBeNull();
  expect(option.series[1].data[1]).toBe(12);
  expect(option.series[1].data[2]).toEqual({ value: 0, itemStyle: { color: chartColors().muted } });

  probe.props?.onEvents?.click({ seriesName: '平台已打款（付款日）', name: '2026-12-19' });
  expect(go).toHaveBeenLastCalledWith(
    'payouts',
    { status: 'PAID', currency_basis: 'PAYMENT' },
    { start: '2026-12-19', end: '2026-12-19' },
  );
  probe.props?.onEvents?.click({ seriesName: '账单结算额（出账日）', name: '2026-12-10' });
  expect(go).toHaveBeenLastCalledWith('statements', {}, { start: '2026-12-10', end: '2026-12-10' });

  const table = screen.getByRole('grid', { name: '每日趋势数据' });
  expect(within(table).getByText('2026-12-12')).toBeInTheDocument();
  fireEvent.click(within(table).getByRole('button', { name: /2026-12-12.*金额暂不可用/ }));
  expect(go).toHaveBeenLastCalledWith(
    'payouts',
    expect.anything(),
    { start: '2026-12-12', end: '2026-12-12' },
  );
  expect(screen.getByRole('img', { name: /每日趋势/ })).toHaveAttribute('aria-details', table.id);
});

it('keeps negative amounts on the value axis and shows authoritative amounts in the tooltip', () => {
  const rows = records(10);
  rows[1].totals.billedAmount = '-6';
  rows[2].totals.paidAmount = null;
  const option = buildTrendOption(rows, false) as unknown as TrendOptionShape;
  expect(option.series[0].data[1]).toBe(-6);
  const tooltip = (name: string) =>
    option.tooltip.formatter([{ name, seriesName: '账单结算额（出账日）', marker: '' }]);
  expect(tooltip('2026-12-11')).toContain('¥-6.00');
  expect(tooltip('2026-12-11')).toContain('¥12.00');
  expect(tooltip('2026-12-12')).toContain('金额暂不可用');
});

it('zooms only long ranges and hides the slider instead of leaving it over the plot', () => {
  const short = buildTrendOption(records(10), true) as unknown as TrendOptionShape;
  expect(short.dataZoom).toHaveLength(2);
  expect(short.dataZoom[0]).toMatchObject({ type: 'inside', disabled: true });
  expect(short.dataZoom[1]).toMatchObject({ type: 'slider', disabled: true, show: false });
  expect(short.grid).toEqual(TREND_GRID);
  const long = buildTrendOption(records(ZOOM_DAYS + 1), true) as unknown as TrendOptionShape;
  expect(long.dataZoom[0]).toMatchObject({ type: 'inside', disabled: false });
  expect(long.dataZoom[1]).toMatchObject({ type: 'slider', disabled: false, show: true });
  expect(long.grid).toEqual(TREND_GRID_ZOOM);
  expect(long.xAxis.axisLabel.hideOverlap).toBe(true);
});

it('leaves headroom above zero when a range has no positive amount', () => {
  const rows = records(6).map((row) => ({
    day: row.day,
    totals: { ...row.totals, billedAmount: '-40', paidAmount: null, paidCount: 0 },
  })) as Trend[];
  rows[2].totals.paidCount = 1;
  const option = buildTrendOption(rows, false) as unknown as TrendOptionShape;
  expect(option.yAxis.max).toBeGreaterThan(0);
  expect(option.series[0].data[0]).toBe(-40);
  const mixed = buildTrendOption(records(6), false) as unknown as TrendOptionShape;
  expect(mixed.yAxis.max).toBeUndefined();
});

it('shows an empty state instead of an empty chart when no day has records', () => {
  render(<DailyTrend records={[]} all go={vi.fn()} />);
  expect(screen.getByText('当前条件下无记录')).toBeVisible();
  expect(probe.props).toBeUndefined();
});

it('virtualizes finance grid rows and unmounts rows outside the viewport', () => {
  const rows = Array.from({ length: 60 }, (_, i) => [`TEST_${i}`, String(i)]);
  render(<Grid titles="打款号|差额" rows={rows} rowKeys={rows.map(([id]) => id)} />);
  const grid = screen.getByRole('grid', { name: '打款号明细' });
  expect(grid).toHaveAttribute('aria-rowcount', '61');
  const renderedRows = within(grid).getAllByRole('row');
  expect(renderedRows.length).toBeGreaterThan(1);
  expect(renderedRows.length).toBeLessThan(60);
  expect(within(grid).getByText('TEST_0')).toBeVisible();
  expect(within(grid).queryByText('TEST_59')).toBeNull();
});

it('virtualizes the equivalent trend table and unmounts rows outside the viewport', () => {
  const rows = records(60);
  render(<DailyTrend records={rows} all go={vi.fn()} />);
  const grid = screen.getByRole('grid', { name: '每日趋势数据' });
  expect(grid).toHaveAttribute('aria-rowcount', '61');
  const renderedRows = within(grid).getAllByRole('row');
  expect(renderedRows.length).toBeGreaterThan(1);
  expect(renderedRows.length).toBeLessThan(60);
  expect(within(grid).getByRole('rowheader', { name: '2026-12-10' })).toBeInTheDocument();
  expect(within(grid).queryByRole('rowheader', { name: rows[59].day })).toBeNull();
});
