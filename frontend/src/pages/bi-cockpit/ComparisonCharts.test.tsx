import { render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import ComparisonCharts from './ComparisonCharts';
import type { ComparisonRow, Values } from './comparison';

vi.mock('echarts-for-react/lib/core', () => ({
  default: ({ option }: { option: unknown }) => <output data-testid="chart-option">{JSON.stringify(option)}</output>,
}));

const values: Values = { gmv: '100', orders: '5', adRoi: '3', breakeven: null,
  ads: '10', procurement: '40', cost: '50', profit: '50', forecast: '25' };
const row: ComparisonRow = {
  shopPk: 3, name: 'TEST 店铺', current: values, previous: { ...values, forecast: '999' },
  defaultPriceLines: 0, previousDefaultPriceLines: 0, missingSales: 0, previousMissingSales: 0,
  unlinkedLines: 0, previousUnlinkedLines: 0, missingLossQuantities: 0, previousMissingLossQuantities: 0,
  days: [
    { date: '2026-12-09', values },
    { date: '2026-12-10', values: { ...values, profit: '0', forecast: null } },
  ],
  previousDays: [{ date: '2026-12-02', values: { ...values, profit: '999', forecast: '999' } }],
};
const trendOption = () => JSON.parse(screen.getAllByTestId('chart-option')[1].textContent!);

it.each([false, true])('compares current daily profit and forecast rather than previous-period forecast (all=%s)', all => {
  render(<ComparisonCharts rows={[row]} row={row} metric="forecast" all={all} />);
  expect(screen.getByRole('heading', { name: 'TEST 店铺 · 每日净利与预测净利对比' })).toBeVisible();
  const option = trendOption();
  expect(option.legend.data).toEqual(['净利', '预测净利']);
  expect(option.xAxis.data).toEqual(['12-09', '12-10']);
  expect(option.series).toMatchObject([
    { type: 'line', name: '净利', data: [50, 0], lineStyle: { type: 'solid' } },
    { type: 'line', name: '预测净利', data: [25, null], connectNulls: false, lineStyle: { type: 'dashed' } },
  ]);
});

it('keeps a single day forecast as two line series and handles empty daily data', () => {
  const { rerender } = render(<ComparisonCharts rows={[row]} row={{ ...row, days: row.days.slice(0, 1) }} metric="forecast" all={false} />);
  expect(trendOption().series.map((series: { type: string }) => series.type)).toEqual(['line', 'line']);
  rerender(<ComparisonCharts rows={[row]} row={{ ...row, days: [] }} metric="forecast" all={true} />);
  expect(trendOption().xAxis.data).toEqual([]);
  expect(trendOption().series.map((series: { data: unknown[] }) => series.data)).toEqual([[], []]);
});

it('preserves the existing current-versus-previous daily profit chart', () => {
  render(<ComparisonCharts rows={[row]} row={row} metric="profit" all={false} />);
  expect(trendOption().legend.data).toEqual(['本期', '上期']);
  expect(trendOption().series.map((series: { data: unknown[] }) => series.data)).toEqual([[50, 0], [999]]);
});
