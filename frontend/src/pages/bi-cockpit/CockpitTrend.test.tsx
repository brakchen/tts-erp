import { render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import CockpitTrend from './CockpitTrend';
import { buildTrendOption } from './trend-option';
import { CHART_GRID } from './chart-zoom';
import { chartSeriesColors } from '../../shared/chart-theme';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();

const probe = vi.hoisted(() => ({ option: undefined as Record<string, unknown> | undefined }));
vi.mock('echarts-for-react/lib/core', () => ({
  default: (props: { option: Record<string, unknown> }) => {
    probe.option = props.option;
    return null;
  },
}));
vi.mock('echarts/core', () => ({ use: vi.fn(), format: { encodeHTML: (value: string) => value } }));
vi.mock('echarts/charts', () => ({ LineChart: {} }));
vi.mock('echarts/components', () => ({ DataZoomComponent: {}, GridComponent: {}, LegendComponent: {}, TooltipComponent: {} }));
vi.mock('echarts/renderers', () => ({ CanvasRenderer: {} }));

const rows = [
  { date: '2026-11-01', gmv: '100.0000', order_count: 1, ad_spend: '8.0000', net_profit: '30.0000', forecast_profit: '-17.2500', roi_real: '3.7500', roi_breakeven: '4.2000', ad_system_actual_roi: '2.1000', ad_system_breakeven_roi: null },
  { date: '2026-11-02', gmv: '200.0000', order_count: 2, ad_spend: '9.0000', net_profit: '-5.0000', forecast_profit: null, roi_real: null, roi_breakeven: null, ad_system_actual_roi: null, ad_system_breakeven_roi: null },
];

type TrendOptionShape = {
  color: string[];
  grid: { left: number; right: number; top: number; bottom: number; containLabel: boolean };
  xAxis: { data: string[]; axisLabel: { hideOverlap?: boolean } };
  legend: { data: string[]; selectedMode: boolean };
  tooltip: { formatter: (params: { seriesName: string; marker: string; value: number | null; name: string; dataIndex?: number }[]) => string };
  series: { name: string; type: string; yAxisIndex: number; data: (number | null)[]; lineStyle?: { color?: string }; itemStyle?: { color?: string } }[];
  dataZoom: { type?: string; xAxisIndex?: number; yAxisIndex?: number; orient?: string; filterMode?: string }[];
};

afterEach(() => { probe.option = undefined; });

describe('cockpit trend chart', () => {
  it('keeps the existing series and adds independently toggleable forecast profit on the CNY axis', () => {
    render(<CockpitTrend rows={rows} />);
    const option = probe.option as TrendOptionShape;
    expect(option.xAxis.data).toEqual(['11-01', '11-02']);
    expect(option.legend).toMatchObject({ data: ['GMV', '净利', '预测净利', '广告花费', '订单数'], selectedMode: true });
    expect(option.series).toHaveLength(5);
    expect(screen.getByRole('img', { name: /净利、预测净利/ })).toBeVisible();
    expect(option.series[0]).toMatchObject({ name: 'GMV', type: 'line', yAxisIndex: 0, data: [100, 200] });
    expect(option.series[1]).toMatchObject({ name: '净利', type: 'line', yAxisIndex: 0, data: [30, -5] });
    expect(option.series[2]).toMatchObject({
      name: '预测净利', type: 'line', yAxisIndex: 0, data: [-17.25, null], lineStyle: { type: 'dashed' },
    });
    expect(option.series[3]).toMatchObject({ name: '广告花费', type: 'line', yAxisIndex: 0, data: [8, 9] });
    expect(option.series[4]).toMatchObject({ name: '订单数', type: 'line', yAxisIndex: 1, data: [1, 2] });
    expect(new Set(option.color.slice(0, 5)).size).toBe(5);
    const alternative = screen.getByRole('grid', { name: '每日经营趋势数据' });
    expect(within(alternative).getByText('2026-11-01')).toBeInTheDocument();
    expect(within(alternative).getByText('¥100.00')).toBeInTheDocument();
    expect(within(alternative).getByText('¥-17.25')).toBeInTheDocument();
    expect(screen.getByRole('img', { name: /净利、预测净利/ })).toHaveAttribute('aria-details', alternative.id);
  });

  it('shows isolated forecast points and keeps missing days distinct from a real zero', () => {
    const option = buildTrendOption([...rows, { ...rows[1], date: '2026-11-03', forecast_profit: '0' }]) as unknown as TrendOptionShape;
    expect(option.series[2]).toMatchObject({
      data: [-17.25, null, 0], connectNulls: false, showSymbol: true, showAllSymbol: true, symbol: 'diamond',
    });
    const day = buildTrendOption([rows[0]]) as unknown as TrendOptionShape;
    expect(day.series[2]).toMatchObject({ data: [-17.25], showSymbol: true });
    const tooltip = (value: number | null) => option.tooltip.formatter([
      { name: '11-01', seriesName: '预测净利', value, marker: '' },
    ]);
    expect(tooltip(-17.25)).toContain('预测净利: ¥-17.25');
    expect(tooltip(null)).toContain('预测净利: —');
    expect(tooltip(0)).toContain('预测净利: ¥0.00');
  });

  it('uses the hovered point for coverage, marks partial zeroes and leaves unavailable days empty', () => {
    const partial = { total_count: 4, covered_count: 1, estimated_count: 2, missing_count: 1, coverage_rate: '0.2500' };
    const absent = { total_count: 3, covered_count: 0, estimated_count: 0, missing_count: 3, coverage_rate: '0' };
    const option = buildTrendOption([
      { ...rows[0], forecast_profit: '0', forecast_quality: partial },
      { ...rows[1], forecast_quality: absent },
    ]) as unknown as TrendOptionShape;
    expect(option.series[2]).toMatchObject({ data: [{ value: 0, symbol: 'emptyDiamond' }, null], connectNulls: false });
    const tooltip = (dataIndex: number, seriesName = '预测净利') => option.tooltip.formatter([
      { dataIndex, name: '11-01', seriesName, value: dataIndex ? null : 0, marker: '' },
    ]);
    expect(tooltip(0)).toMatch(/¥0.00.*覆盖 25.00%.*补估 2 单.*部分汇总.*1 单未计入/);
    expect(tooltip(1)).toMatch(/—.*无法估值.*3 单未计入/);
    expect(tooltip(0, '净利')).not.toContain('覆盖');
  });

  it('zooms the date axis and the money axis while the order-count axis keeps its automatic scale', () => {
    const option = buildTrendOption(rows) as unknown as TrendOptionShape;
    expect(option.dataZoom).toHaveLength(4);
    expect(option.dataZoom[0]).toMatchObject({ type: 'inside', xAxisIndex: 0 });
    expect(option.dataZoom[1]).toMatchObject({ type: 'slider', xAxisIndex: 0 });
    expect(option.dataZoom[2]).toMatchObject({ type: 'inside', yAxisIndex: 0, filterMode: 'none' });
    expect(option.dataZoom[3]).toMatchObject({ type: 'slider', yAxisIndex: 0, orient: 'vertical', filterMode: 'none' });
    expect(option.dataZoom.some((zoom) => zoom.yAxisIndex === 1)).toBe(false);
  });

  it('reserves grid space for the zoom sliders instead of letting them cover the axis labels', () => {
    const option = buildTrendOption(rows) as unknown as TrendOptionShape;
    expect(option.grid).toEqual(CHART_GRID);
  });

  it('paints the series with the shared chart palette', () => {
    const option = buildTrendOption(rows) as unknown as TrendOptionShape;
    expect(option.color).toEqual(chartSeriesColors());
  });

  it('pins each series to its palette color so reordering never moves the rose forecast line', () => {
    const option = buildTrendOption(rows) as unknown as TrendOptionShape;
    const palette = chartSeriesColors();
    for (const series of option.series) {
      expect(series.itemStyle?.color).toBe(series.lineStyle?.color);
    }
    const byName = Object.fromEntries(option.series.map((series) => [series.name, series.lineStyle?.color]));
    expect(byName).toEqual({ GMV: palette[0], 净利: palette[1], 预测净利: palette[4], 广告花费: palette[2], 订单数: palette[3] });
    expect(byName['预测净利']).toBe('#e11d48');
  });

  it('hides overlapping date labels when the range grows', () => {
    const option = buildTrendOption(rows) as unknown as TrendOptionShape;
    expect(option.xAxis.axisLabel.hideOverlap).toBe(true);
  });

  it('shows an empty state instead of an empty chart when there are no daily rows', () => {
    render(<CockpitTrend rows={[]} />);
    expect(screen.getByText('当前范围暂无每日数据')).toBeVisible();
    expect(probe.option).toBeUndefined();
  });

  it('virtualizes the equivalent data table and unmounts rows outside the viewport', () => {
    const many = Array.from({ length: 40 }, (_, index) => ({
      ...rows[0], date: '2026-11-' + String(index + 1).padStart(2, '0'),
    }));
    render(<CockpitTrend rows={many} />);
    const grid = screen.getByRole('grid', { name: '每日经营趋势数据' });
    expect(grid).toHaveAttribute('aria-rowcount', '41');
    const renderedRows = within(grid).getAllByRole('row');
    expect(renderedRows.length).toBeGreaterThan(1);
    expect(renderedRows.length).toBeLessThan(40);
    expect(within(grid).getByRole('rowheader', { name: '2026-11-01' })).toBeInTheDocument();
    expect(within(grid).queryByRole('rowheader', { name: '2026-11-40' })).toBeNull();
  });
});
